"""Outbound scholarly metadata client.

Only the standard library is used here. Hosts are hard-coded, redirects are
refused and every failure is reported as a structured result instead of an
exception, so a flaky third party can never fail an upload or a publication.
Privacy: callers send identifiers or bibliographic fields only. PDF bytes and
full text never reach this module.
"""

from __future__ import annotations

import hashlib
import http.client
import json
import re
import socket
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher

from apps.version import VERSION

# Hard-coded allowlist. No request parameter or database value can add a host.
HOSTS = ("api.crossref.org", "export.arxiv.org", "api.datacite.org")
CROSSREF_DOI = "https://api.crossref.org/works/"
CROSSREF_BIB = "https://api.crossref.org/works"
ARXIV_QUERY = "https://export.arxiv.org/api/query?id_list="

CONNECT_TIMEOUT = 3.0
READ_TIMEOUT = 5.0
TOTAL_TIMEOUT = CONNECT_TIMEOUT + READ_TIMEOUT
RATE_PER_SECOND = 1.0
MAX_CONCURRENCY = 4
BREAKER_WINDOW = 60.0
BREAKER_FAILURES = 5
BREAKER_COOLDOWN = 600.0
CACHE_POSITIVE = 30 * 24 * 3600
CACHE_NEGATIVE = 24 * 3600
DEFAULT_THRESHOLD = 0.92
MAX_ATTEMPTS = 5
DEFAULT_MAILTO = "noreply@dataloom.invalid"

DOI_RE = re.compile(r"""\b10\.[0-9]{4,}\/[^\s&"']*[^\s&"'.,]""")
ARXIV_DOI_RE = re.compile(r"^10\.48550/arxiv\.(.+)$", re.IGNORECASE)
ARXIV_ID_RE = re.compile(
    r"(?:arxiv[:\s/]*|arxiv\.org/abs/)([0-9]{4}\.[0-9]{4,5})(?:v[0-9]+)?",
    re.IGNORECASE,
)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _text(value) -> str:
    return str(value or "").strip()


def normalize_doi(value) -> str:
    raw = _text(value)
    if not raw:
        return ""
    raw = re.sub(
        r"^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)", "", raw, flags=re.IGNORECASE
    )
    found = DOI_RE.search(raw)
    doi = found.group(0) if found else raw
    return doi.strip().strip("\"'<>").rstrip(".,;:)]}").lower()


def find_doi(*values) -> str:
    for value in values:
        raw = _text(value)
        if not raw:
            continue
        raw = re.sub(
            r"^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)",
            "",
            raw,
            flags=re.IGNORECASE,
        )
        found = DOI_RE.search(raw)
        if found:
            return normalize_doi(found.group(0))
    return ""


def find_arxiv_id(*values) -> str:
    for value in values:
        raw = _text(value)
        if not raw:
            continue
        arxiv_doi = ARXIV_DOI_RE.match(normalize_doi(raw))
        if arxiv_doi:
            return arxiv_doi.group(1).lower()
        found = ARXIV_ID_RE.search(raw)
        if found:
            return found.group(1)
    return ""


def normalize_title(value) -> str:
    text = unicodedata.normalize("NFKC", _text(value)).lower()
    text = re.sub(r"[^\w\s]", " ", text, flags=re.UNICODE)
    return re.sub(r"\s+", " ", text).strip()


def title_similarity(left, right) -> float:
    a, b = normalize_title(left), normalize_title(right)
    if not a or not b:
        return 0.0
    return SequenceMatcher(None, a, b).ratio()


def surname(value) -> str:
    raw = _text(value)
    if not raw:
        return ""
    if "," in raw:
        return raw.split(",", 1)[0].strip().lower()
    parts = raw.split()
    return parts[-1].lower() if parts else ""


def first_author(authors) -> str:
    if isinstance(authors, list) and authors:
        item = authors[0]
        if isinstance(item, dict):
            return _text(item.get("family") or item.get("name") or item)
        return _text(item)
    if isinstance(authors, str):
        return _text(re.split(r"[;,，；]", authors)[0])
    return ""


def year_of(*values) -> int | None:
    for value in values:
        if isinstance(value, int) and 1000 <= value <= 3000:
            return value
        found = re.search(r"(?<!\d)(1[5-9]\d\d|20\d\d|21\d\d)(?!\d)", _text(value))
        if found:
            return int(found.group(1))
    return None


def parse_json(value, fallback=None):
    if isinstance(value, (dict, list)):
        return value
    if isinstance(value, (bytes, bytearray)):
        value = value.decode("utf-8", "replace")
    if isinstance(value, str) and value.strip():
        try:
            return json.loads(value)
        except ValueError:
            return {} if fallback is None else fallback
    return {} if fallback is None else fallback


def _headers(mailto: str) -> dict[str, str]:
    mail = re.sub(r"[\s<>\"']", "", _text(mailto))[:200] or DEFAULT_MAILTO
    agent = f"DataLoom/{VERSION} (mailto:{mail})"
    return {
        "User-Agent": agent,
        "Accept": "application/json, application/atom+xml;q=0.9, */*;q=0.1",
    }


class RedirectRefused(Exception):
    """Raised by the opener when a host answers with a redirect."""


class _RefuseRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401
        raise RedirectRefused(newurl)


class _HTTPSConnection(http.client.HTTPSConnection):
    """Connect within three seconds, then allow five seconds per read."""

    def __init__(self, host, timeout=None, **kwargs):
        super().__init__(host, timeout=READ_TIMEOUT, **kwargs)

    def connect(self):
        self.sock = socket.create_connection(
            (self.host, self.port), CONNECT_TIMEOUT
        )
        if self._tunnel_host:
            self._tunnel()
        self.sock = self._context.wrap_socket(
            self.sock, server_hostname=self._tunnel_host or self.host
        )


class _HTTPSHandler(urllib.request.HTTPSHandler):
    def https_open(self, req):
        return self.do_open(_HTTPSConnection, req, context=self._context)


class RawResponse:
    __slots__ = ("status", "body", "headers")

    def __init__(self, status: int, body: bytes = b"", headers=None):
        self.status = int(status)
        self.body = body or b""
        self.headers = headers or {}


def urllib_transport(url: str, headers: dict, timeout: float = TOTAL_TIMEOUT):
    """Perform one HTTPS request without following redirects."""
    opener = urllib.request.build_opener(_RefuseRedirect, _HTTPSHandler())
    request = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with opener.open(request, timeout=timeout) as response:
            return RawResponse(response.status, response.read())
    except urllib.error.HTTPError as exc:  # 4xx/5xx are data, not crashes
        return RawResponse(exc.code, exc.read())


class TokenBucket:
    """Process-local token bucket. One request per second by default."""

    def __init__(self, rate: float = RATE_PER_SECOND, capacity: float = 1.0):
        self.rate = max(0.01, float(rate))
        self.capacity = max(1.0, float(capacity))
        self.tokens = self.capacity
        self.stamp = time.monotonic()
        self.lock = threading.Lock()

    def take(self, timeout: float = 15.0) -> bool:
        deadline = time.monotonic() + timeout
        while True:
            with self.lock:
                now = time.monotonic()
                self.tokens = min(
                    self.capacity, self.tokens + (now - self.stamp) * self.rate
                )
                self.stamp = now
                if self.tokens >= 1.0:
                    self.tokens -= 1.0
                    return True
                wait = (1.0 - self.tokens) / self.rate
            if time.monotonic() + wait > deadline:
                return False
            time.sleep(min(wait, 0.25))


class CircuitBreaker:
    """Open after five failures in one minute; stay open for ten minutes."""

    def __init__(self, window=BREAKER_WINDOW, threshold=BREAKER_FAILURES,
                 cooldown=BREAKER_COOLDOWN, clock=time.monotonic):
        self.window = window
        self.threshold = threshold
        self.cooldown = cooldown
        self.clock = clock
        self.failures: list[float] = []
        self.opened_until = 0.0
        self.lock = threading.Lock()

    def allow(self) -> bool:
        with self.lock:
            now = self.clock()
            if self.opened_until:
                if now < self.opened_until:
                    return False
                self.opened_until = 0.0
                self.failures.clear()
            self.failures = [x for x in self.failures if now - x <= self.window]
            return True

    def record(self, ok: bool):
        with self.lock:
            now = self.clock()
            self.failures = [x for x in self.failures if now - x <= self.window]
            if ok:
                self.failures.clear()
                return
            self.failures.append(now)
            if len(self.failures) >= self.threshold:
                self.opened_until = now + self.cooldown
                self.failures.clear()

    @property
    def is_open(self) -> bool:
        return bool(self.opened_until) and self.clock() < self.opened_until


class NullCache:
    def get(self, key):
        return None

    def put(self, key, source, payload, hit, ttl):
        return None


class MemoryCache:
    """Small in-process cache used by tests and by callers without a database."""

    def __init__(self):
        self.rows = {}
        self.lock = threading.Lock()

    def get(self, key):
        with self.lock:
            row = self.rows.get(key)
            if not row:
                return None
            if row["expires"] <= time.time():
                self.rows.pop(key, None)
                return None
            return {"payload": row["payload"], "hit": row["hit"]}

    def put(self, key, source, payload, hit, ttl):
        with self.lock:
            self.rows[key] = dict(
                source=source,
                payload=payload,
                hit=bool(hit),
                expires=time.time() + ttl,
            )


class DbCache:
    """dl_meta_cache backed cache shared by the Worker and manual retries."""

    def __init__(self, db):
        self.db = db
        bind = getattr(db, "bind", None)
        self.postgres = bind is not None and bind.dialect.name == "postgresql"

    @staticmethod
    def _expired(value) -> bool:
        if value is None:
            return False
        if isinstance(value, str):
            try:
                value = datetime.fromisoformat(value.replace("Z", "+00:00"))
            except ValueError:
                return True
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value <= utcnow()

    def get(self, key):
        row = (
            self.db.execute(
                text_select_cache(),
                dict(key=key),
            )
            .mappings()
            .first()
        )
        if not row or self._expired(row["expires_at"]):
            return None
        return {"payload": parse_json(row["payload"]), "hit": bool(row["hit"])}

    def put(self, key, source, payload, hit, ttl):
        expires = utcnow() + timedelta(seconds=ttl)
        body = json.dumps(payload, ensure_ascii=False)
        args = dict(
            key=key, source=source, payload=body, hit=bool(hit), expires=expires
        )
        if self.postgres:
            self.db.execute(
                sql_insert_cache("cast(:payload as jsonb)", True), args
            )
        else:
            self.db.execute(sql_insert_cache(":payload", False), args)


def text_select_cache():
    from sqlalchemy import text

    return text(
        "select payload,hit,expires_at from dl_meta_cache where key=:key"
    )


def sql_insert_cache(payload_sql: str, postgres: bool):
    from sqlalchemy import text

    if postgres:
        return text(
            """insert into dl_meta_cache(key,source,payload,hit,fetched_at,expires_at)
            values(:key,:source,%s,:hit,CURRENT_TIMESTAMP,:expires)
            on conflict (key) do update set source=excluded.source,
            payload=excluded.payload,hit=excluded.hit,fetched_at=excluded.fetched_at,
            expires_at=excluded.expires_at"""
            % payload_sql
        )
    return text(
        """insert or replace into dl_meta_cache(key,source,payload,hit,fetched_at,expires_at)
        values(:key,:source,%s,:hit,CURRENT_TIMESTAMP,:expires)""" % payload_sql
    )


def _result(status, host, query_type, duration_ms=0, cache_hit=False,
            record=None, candidates=None, detail="", query_hash=""):
    return dict(
        status=status,
        host=host,
        query_type=query_type,
        duration_ms=int(duration_ms),
        cache_hit=bool(cache_hit),
        record=record,
        candidates=candidates or [],
        detail=detail,
        query_hash=query_hash,
        source={"doi": "crossref", "bibliographic": "crossref",
                "arxiv": "arxiv"}.get(query_type, ""),
    )


def _crossref_record(message) -> dict:
    if not isinstance(message, dict):
        return {}
    titles = message.get("title") or []
    title = _text(titles[0]) if titles else ""
    authors = []
    for item in message.get("author") or []:
        if not isinstance(item, dict):
            continue
        name = " ".join(
            part for part in (_text(item.get("given")), _text(item.get("family"))) if part
        )
        name = name or _text(item.get("name"))
        if name:
            authors.append(name)
    venue = ""
    venues = message.get("container-title") or []
    if venues:
        venue = _text(venues[0])
    year = None
    for key in ("issued", "published-print", "published-online", "created"):
        parts = (message.get(key) or {}).get("date-parts") or []
        if parts and parts[0]:
            year = year_of(parts[0][0])
            if year:
                break
    doi = normalize_doi(message.get("DOI"))
    record = dict(
        source="crossref",
        doi=doi,
        title=title,
        authors=authors,
        year=str(year) if year else "",
        venue=venue,
        confidence=0.99 if doi and title else 0.8,
    )
    if message.get("type"):
        record["type"] = _text(message["type"])
    if message.get("publisher"):
        record["publisher"] = _text(message["publisher"])
    return record


ATOM = {"a": "http://www.w3.org/2005/Atom", "arxiv": "http://arxiv.org/schemas/atom"}


def _arxiv_record(entry) -> dict:
    def text(tag, ns="a"):
        node = entry.find(f"{ns}:{tag}", ATOM)
        return _text(node.text) if node is not None else ""

    title = re.sub(r"\s+", " ", text("title"))
    authors = [
        _text(node.find("a:name", ATOM).text)
        for node in entry.findall("a:author", ATOM)
        if node.find("a:name", ATOM) is not None
    ]
    published = text("published") or text("updated")
    venue = text("journal_ref", "arxiv") or "arXiv"
    doi = normalize_doi(text("doi", "arxiv"))
    raw_id = text("id")
    arxiv_id = ""
    found = re.search(r"abs/([^/?#]+)", raw_id)
    if found:
        arxiv_id = found.group(1).lower()
    record = dict(
        source="arxiv",
        doi=doi,
        arxiv=arxiv_id,
        title=title,
        authors=authors,
        year=str(year_of(published) or ""),
        venue=venue,
        confidence=0.99 if title else 0.7,
    )
    if raw_id:
        record["url"] = raw_id
    return record


class Resolver:
    """Structured, rate-limited and cached queries against allowed hosts."""

    def __init__(self, transport=None, cache=None, clock=time.monotonic,
                 rate=RATE_PER_SECOND, concurrency=MAX_CONCURRENCY):
        self.transport = transport or urllib_transport
        self.cache = cache or NullCache()
        self.clock = clock
        self.limiter = TokenBucket(rate=rate)
        self.concurrency = threading.BoundedSemaphore(concurrency)
        self.breaker = CircuitBreaker(clock=clock)

    # -- transport -----------------------------------------------------------
    def _fetch(self, url: str, headers: dict):
        parsed = urllib.parse.urlsplit(url)
        if parsed.scheme != "https" or parsed.hostname not in HOSTS:
            return _result("invalid_host", parsed.hostname or "", "")
        if not self.breaker.allow():
            return _result("circuit_open", parsed.hostname, "")
        if not self.limiter.take():
            return _result("rate_limited", parsed.hostname, "")
        started = self.clock()
        with self.concurrency:
            try:
                response = self.transport(url, headers, TOTAL_TIMEOUT)
            except RedirectRefused:
                self.breaker.record(False)
                return _result(
                    "redirect_refused", parsed.hostname, "", self._ms(started),
                    detail="redirect refused",
                )
            except (socket.timeout, TimeoutError) as exc:
                self.breaker.record(False)
                return _result(
                    "timeout", parsed.hostname, "", self._ms(started),
                    detail=type(exc).__name__,
                )
            except urllib.error.URLError as exc:
                if isinstance(getattr(exc, "reason", None), (socket.timeout, TimeoutError)):
                    self.breaker.record(False)
                    return _result(
                        "timeout", parsed.hostname, "", self._ms(started),
                        detail="timeout",
                    )
                self.breaker.record(False)
                return _result(
                    "network_error", parsed.hostname, "", self._ms(started),
                    detail=type(exc.reason).__name__ if getattr(exc, "reason", None) else "URLError",
                )
            except OSError as exc:
                self.breaker.record(False)
                return _result(
                    "network_error", parsed.hostname, "", self._ms(started),
                    detail=type(exc).__name__,
                )
        duration = self._ms(started)
        response = response or RawResponse(0)
        if response.status >= 500 or response.status == 429:
            self.breaker.record(False)
            return _result(
                "http_error", parsed.hostname, "", duration,
                detail=f"HTTP {response.status}",
            )
        if response.status == 404:
            self.breaker.record(True)
            return _result("not_found", parsed.hostname, "", duration,
                           detail="HTTP 404")
        if response.status != 200:
            self.breaker.record(False)
            return _result(
                "http_error", parsed.hostname, "", duration,
                detail=f"HTTP {response.status}",
            )
        self.breaker.record(True)
        return RawResponse(200, response.body), duration

    def _ms(self, started):
        return max(0, int((self.clock() - started) * 1000))

    def _url_result(self, status, host, query_type, detail="", duration=0):
        return _result(status, host, query_type, duration, detail=detail)

    # -- DOI -----------------------------------------------------------------
    def resolve_doi(self, doi, mailto="") -> dict:
        normalized = normalize_doi(doi)
        if not normalized:
            return self._url_result("invalid_identifier", "api.crossref.org", "doi",
                                    "DOI 为空")
        digest = hashlib.sha256(normalized.encode()).hexdigest()
        key = "doi:" + digest
        cached = self.cache.get(key)
        if cached is not None:
            payload = cached.get("payload") or {}
            record = payload.get("record")
            return _result(
                "ok" if record else "not_found",
                "api.crossref.org",
                "doi",
                cache_hit=True,
                record=record,
                query_hash=digest,
            )
        url = CROSSREF_DOI + urllib.parse.quote(normalized, safe="/")
        fetched = self._fetch(url, _headers(mailto))
        if isinstance(fetched, dict):
            if fetched["status"] == "not_found":
                self.cache.put(key, "crossref", {"record": None}, False,
                               CACHE_NEGATIVE)
            fetched.update(query_type="doi", query_hash=digest)
            return fetched
        response, duration = fetched
        try:
            document = json.loads(response.body.decode("utf-8"))
            record = _crossref_record(document.get("message") or {})
        except (ValueError, UnicodeError):
            return self._url_result(
                "parse_error", "api.crossref.org", "doi",
                "Crossref 响应无法解析", duration,
            )
        if not record.get("doi"):
            record["doi"] = normalized
        self.cache.put(key, "crossref", {"record": record}, True, CACHE_POSITIVE)
        return _result("ok", "api.crossref.org", "doi", duration, False, record,
                       query_hash=digest)

    def _not_found(self, key, host, query_type, duration, digest, detail=""):
        self.cache.put(key, host, {"record": None}, False, CACHE_NEGATIVE)
        return _result("not_found", host, query_type, duration,
                       detail=detail, query_hash=digest)

    # -- arXiv ---------------------------------------------------------------
    def resolve_arxiv(self, arxiv_id, mailto="") -> dict:
        cleaned = _text(arxiv_id)
        cleaned = re.sub(r"^arxiv[:\s]*", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"v\d+$", "", cleaned).lower()
        if not re.fullmatch(r"[0-9]{4}\.[0-9]{4,5}", cleaned):
            return self._url_result(
                "invalid_identifier", "export.arxiv.org", "arxiv", "arXiv ID 无效"
            )
        key = "arxiv:" + cleaned
        cached = self.cache.get(key)
        if cached is not None:
            record = (cached.get("payload") or {}).get("record")
            return _result(
                "ok" if record else "not_found",
                "export.arxiv.org",
                "arxiv",
                cache_hit=True,
                record=record,
                query_hash="",
            )
        url = ARXIV_QUERY + urllib.parse.quote(cleaned, safe=".")
        fetched = self._fetch(url, _headers(mailto))
        if isinstance(fetched, dict):
            fetched.update(query_type="arxiv", query_hash="")
            return fetched
        response, duration = fetched
        try:
            root = ET.fromstring(response.body)
        except ET.ParseError:
            return self._url_result(
                "parse_error", "export.arxiv.org", "arxiv",
                "arXiv 响应无法解析", duration,
            )
        entries = root.findall("a:entry", ATOM)
        records = [_arxiv_record(item) for item in entries]
        records = [item for item in records if item.get("title")]
        if not records:
            return self._not_found(key, "export.arxiv.org", "arxiv", duration,
                                   "", "no entry")
        self.cache.put(key, "arxiv", {"record": records[0]}, True, CACHE_POSITIVE)
        return _result("ok", "export.arxiv.org", "arxiv", duration, False,
                       records[0])

    # -- bibliographic -------------------------------------------------------!
    def resolve_bibliographic(self, title, author, year, mailto="") -> dict:
        title = _text(title)
        if not title:
            return self._url_result(
                "invalid_identifier", "api.crossref.org", "bibliographic",
                "缺少题目",
            )
        query = " ".join(
            part for part in (title, surname(author), _text(year)) if part
        )
        digest = hashlib.sha256(normalize_title(query).encode()).hexdigest()
        key = "bib:" + digest
        cached = self.cache.get(key)
        if cached is not None:
            candidates = (cached.get("payload") or {}).get("candidates") or []
            return _result(
                "ok" if candidates else "not_found",
                "api.crossref.org",
                "bibliographic",
                cache_hit=True,
                candidates=candidates,
            )
        params = urllib.parse.urlencode(
            {
                "query.bibliographic": query,
                "rows": "5",
                "select": "DOI,title,author,issued,container-title",
            }
        )
        fetched = self._fetch(CROSSREF_BIB + "?" + params, _headers(mailto))
        if isinstance(fetched, dict):
            fetched.update(query_type="bibliographic", query_hash="")
            return fetched
        response, duration = fetched
        try:
            document = json.loads(response.body.decode("utf-8"))
            items = (document.get("message") or {}).get("items") or []
            candidates = [
                _crossref_record(item) for item in items if isinstance(item, dict)
            ]
        except (ValueError, UnicodeError):
            return self._url_result(
                "parse_error", "api.crossref.org", "bibliographic",
                "Crossref 响应无法解析", duration,
            )
        candidates = [item for item in candidates if item.get("title")]
        if not candidates:
            return self._not_found(
                key, "api.crossref.org", "bibliographic", duration, "", "no candidate"
            )
        self.cache.put(
            key, "crossref", {"candidates": candidates}, True, CACHE_POSITIVE
        )
        return _result("ok", "api.crossref.org", "bibliographic", duration, False,
                       candidates=candidates[:5])


def match_candidate(local: dict, candidate: dict, threshold=DEFAULT_THRESHOLD):
    """Return (accepted, similarity). All three rules must hold together."""
    similarity = title_similarity(local.get("title"), candidate.get("title"))
    if similarity < float(threshold):
        return False, similarity
    expected = surname(first_author(local.get("authors")))
    actual = surname(first_author(candidate.get("authors")))
    if not expected or expected != actual:
        return False, similarity
    left, right = year_of(local.get("year")), year_of(candidate.get("year"))
    if left is None or right is None or abs(left - right) > 1:
        return False, similarity
    return True, similarity


def audit(db, job, paper_id, host, query_type, status, duration_ms,
          doi="", detail=""):
    """Write one outbound record. Titles, authors and PDF text are never stored."""
    from sqlalchemy import text

    normalized = normalize_doi(doi)
    digest = hashlib.sha256(normalized.encode()).hexdigest() if normalized else ""
    db.execute(
        text(
            """insert into dl_meta_audit(job,paper_id,host,query_type,status,
            duration_ms,query_hash,detail,stamp) values(:job,:paper,:host,:query,
            :status,:duration,:hash,:detail,CURRENT_TIMESTAMP)"""
        ),
        dict(
            job=job or None,
            paper=paper_id or None,
            host=host,
            query=query_type,
            status=status,
            duration=duration_ms,
            hash=digest,
            detail=_text(detail)[:200],
        ),
    )


def enqueue(db, job: str, paper_id: str) -> bool:
    """Queue one enrichment job. Missing migration 015 must never fail publish."""
    from sqlalchemy import text

    try:
        with db.begin_nested():
            db.execute(
                text(
                    """insert into dl_meta_queue(job,paper_id,stage,attempts,next_at)
                    values(:job,:paper,'pending',0,CURRENT_TIMESTAMP)
                    on conflict (job) do nothing"""
                ),
                dict(job=job, paper=paper_id),
            )
        return True
    except Exception:
        # A publication must succeed even when the optional metadata tables
        # have not been created yet.
        return False

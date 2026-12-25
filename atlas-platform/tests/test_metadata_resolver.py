"""Branch C: online metadata enrichment.

Every test except the single ``network`` case is fully offline: Crossref and
arXiv replies are recorded fixtures under ``tests/fixtures/metadata`` and the
transport is injected. The database is a throw-away SQLite file attached as
``atlas_literature`` so worker SQL matches production table names.
"""

import json
import os
import secrets
import socket
from pathlib import Path

import pytest
from sqlalchemy import event, text

from apps.api.modules import publication
from apps.api.services import resolver
from apps.worker import enrich

FIXTURES = Path(__file__).parent / "fixtures" / "metadata"
DOI = "10.1038/nature12373"


def fixture(name):
    path = FIXTURES / name
    return path.read_bytes()


class FakeTransport:
    """Record requests and replay canned responses without opening a socket."""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []

    def __call__(self, url, headers, timeout):
        self.calls.append(dict(url=url, headers=dict(headers), timeout=timeout))
        item = self.responses.pop(0)
        if isinstance(item, BaseException):
            raise item
        if callable(item):
            return item(url)
        return item


def reply(body, status=200):
    if isinstance(body, str):
        body = body.encode("utf-8")
    return resolver.RawResponse(status, body)


def crossref_reply():
    return reply(fixture("crossref_doi.json"))


def arxiv_reply():
    return reply(fixture("arxiv_atom.xml"))


def bib_reply():
    return reply(fixture("crossref_bib.json"))


@pytest.fixture(autouse=True)
def block_sockets(request, monkeypatch):
    """Fail loudly if an offline test tries to reach a real host."""
    if request.node.get_closest_marker("network"):
        return
    monkeypatch.setattr(
        socket,
        "create_connection",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("离线测试不得联网")),
    )


@pytest.fixture()
def meta(client, tmp_path):
    c, api = client
    api.engine.dispose()
    literature = tmp_path / "literature.db"
    literature.touch()

    def attach(connection, _record):
        connection.execute(f"ATTACH DATABASE '{literature}' AS atlas_literature")

    event.listen(api.engine, "connect", attach)
    with api.engine.begin() as db:
        db.exec_driver_sql(
            """create table if not exists atlas_literature.papers(
            id text primary key, doi text, title text, authors text,
            source text, abstract text, metadata text, updated_at timestamp)"""
        )
        db.exec_driver_sql(
            """create table if not exists transfer_jobs(
            id text primary key, owner_id text, module text, kind text,
            state text, result text, updated_at timestamp)"""
        )
        db.exec_driver_sql(
            """create table if not exists dl_meta_queue(
            job text primary key, paper_id text not null,
            stage text not null default 'pending', attempts integer not null default 0,
            next_at timestamp default current_timestamp, last_error text default '',
            created_at timestamp default current_timestamp)"""
        )
        db.exec_driver_sql(
            """create table if not exists dl_meta_cache(
            key text primary key, source text not null, payload text not null,
            hit boolean not null default 0, fetched_at timestamp default current_timestamp,
            expires_at timestamp not null)"""
        )
        db.exec_driver_sql(
            """create table if not exists dl_meta_audit(
            id integer primary key autoincrement, job text, paper_id text,
            host text not null, query_type text not null, status text not null,
            duration_ms integer, query_hash text, detail text default '',
            stamp timestamp default current_timestamp)"""
        )
        db.exec_driver_sql(
            """create table if not exists dl_flags(
            key text primary key, value text not null,
            updated_by text, updated_at timestamp default current_timestamp)"""
        )
        for key, value in (
            (enrich.LEVEL_KEY, "0"),
            (enrich.MAILTO_KEY, ""),
            (enrich.THRESHOLD_KEY, "0.92"),
        ):
            db.exec_driver_sql(
                "insert or ignore into dl_flags(key,value) values(?,?)", (key, value)
            )
    yield c, api


def add_paper(api, paper_id="paper-1", **fields):
    row = dict(
        id=paper_id,
        doi=fields.get("doi", ""),
        title=fields.get("title", "Local placeholder title"),
        authors=json.dumps(fields.get("authors", ["Local Author"])),
        source=fields.get("source", "Atlas"),
        abstract="",
        metadata=json.dumps(fields.get("metadata", {"detected": {"source": "filename"}})),
    )
    with api.SessionLocal.begin() as db:
        db.execute(
            text(
                """insert into atlas_literature.papers
                (id,doi,title,authors,source,abstract,metadata,updated_at)
                values(:id,:doi,:title,:authors,:source,:abstract,:metadata,current_timestamp)"""
            ),
            row,
        )
    return row


def add_job(api, job="job-1", paper_id="paper-1", owner="admin-1"):
    with api.SessionLocal.begin() as db:
        db.execute(
            text(
                """insert into transfer_jobs(id,owner_id,module,kind,state,result,updated_at)
                values(:id,:owner,'literature','upload','published',:result,current_timestamp)"""
            ),
            dict(id=job, owner=owner, result=json.dumps({"resource_id": paper_id})),
        )


def queue_row(api, job="job-1", paper_id="paper-1", attempts=0):
    with api.SessionLocal.begin() as db:
        db.execute(
            text(
                """insert into dl_meta_queue(job,paper_id,stage,attempts,next_at)
                values(:job,:paper,'pending',:attempts,current_timestamp)"""
            ),
            dict(job=job, paper=paper_id, attempts=attempts),
        )


def set_level(api, level, mailto="metadata@example.invalid", threshold=0.92):
    with api.SessionLocal.begin() as db:
        enrich.set_flag(db, enrich.LEVEL_KEY, str(level))
        enrich.set_flag(db, enrich.MAILTO_KEY, mailto)
        enrich.set_flag(db, enrich.THRESHOLD_KEY, str(threshold))


def paper(api, paper_id="paper-1"):
    with api.SessionLocal() as db:
        return dict(
            db.execute(
                text("select * from atlas_literature.papers where id=:id"),
                dict(id=paper_id),
            ).mappings().one()
        )


def audit_rows(api):
    with api.SessionLocal() as db:
        return [
            dict(row)
            for row in db.execute(text("select * from dl_meta_audit order by id")).mappings()
        ]


def client_for(transport, rate=1000):
    return resolver.Resolver(
        transport=transport, cache=resolver.MemoryCache(), rate=rate
    )


# --- resolver normal paths -----------------------------------------------------


def test_doi_hit_overwrites_bibliographic_record(meta):
    _, api = meta
    set_level(api, 1)
    add_paper(api, doi="https://doi.org/10.1038/NATURE12373", title="Local draft")
    transport = FakeTransport(crossref_reply())
    with api.SessionLocal.begin() as db:
        result = enrich.resolve_paper(db, "paper-1", client=client_for(transport))
    assert result["status"] == "ok" and result["source"] == "crossref"
    stored = paper(api)
    assert stored["title"] == "Nanometre-scale thermometry in a living cell"
    assert stored["doi"] == DOI and stored["source"] == "crossref"
    data = json.loads(stored["metadata"])
    assert data["source"] == "crossref"
    assert data["detected"]["source"] == "crossref"
    assert data["local"]["title"] == "Local draft"
    assert float(data["confidence"]) > 0.9
    call = transport.calls[0]
    assert call["url"].startswith("https://api.crossref.org/works/" + DOI)
    assert call["headers"]["User-Agent"].startswith("DataLoom/")
    assert "metadata@example.invalid" in call["headers"]["User-Agent"]
    assert call["timeout"] == 8.0
    rows = audit_rows(api)
    assert len(rows) == 1
    assert rows[0]["host"] == "api.crossref.org"
    assert rows[0]["query_type"] == "doi"
    assert rows[0]["query_hash"] == __import__("hashlib").sha256(
        DOI.encode()
    ).hexdigest()


def test_arxiv_hit_uses_atom_record(meta):
    _, api = meta
    set_level(api, 1)
    add_paper(api, doi="10.48550/arXiv.1706.03762", title="Local draft")
    transport = FakeTransport(arxiv_reply())
    with api.SessionLocal.begin() as db:
        result = enrich.resolve_paper(db, "paper-1", client=client_for(transport))
    assert result["status"] == "ok" and result["source"] == "arxiv"
    stored = paper(api)
    assert stored["title"] == "Attention Is All You Need"
    assert stored["source"] == "arxiv"
    assert transport.calls[0]["url"].startswith(
        "https://export.arxiv.org/api/query?id_list=1706.03762"
    )
    rows = audit_rows(api)
    assert rows[0]["host"] == "export.arxiv.org"
    assert rows[0]["query_type"] == "arxiv"
    assert rows[0]["query_hash"] in (None, "")


def test_l2_bibliographic_match_passes_all_three_rules(meta):
    _, api = meta
    set_level(api, 2)
    add_paper(
        api,
        doi="",
        title="Attention Is All You Need",
        authors=["Ashish Vaswani"],
        metadata={"year": "2025", "detected": {}},
    )
    transport = FakeTransport(bib_reply())
    with api.SessionLocal.begin() as db:
        result = enrich.resolve_paper(db, "paper-1", client=client_for(transport))
    assert result["status"] == "ok"
    stored = paper(api)
    assert stored["doi"] == DOI
    assert json.loads(stored["metadata"])["source"] == "crossref"
    assert audit_rows(api)[0]["query_type"] == "bibliographic"


def test_l2_low_similarity_keeps_local_record(meta):
    _, api = meta
    set_level(api, 2)
    add_paper(
        api,
        doi="",
        title="A Completely Different Study of Marine Biology",
        authors=["Ashish Vaswani"],
        metadata={"year": "2025", "detected": {}},
    )
    transport = FakeTransport(bib_reply())
    with api.SessionLocal.begin() as db:
        result = enrich.resolve_paper(db, "paper-1", client=client_for(transport))
    assert result["status"] == "no_match"
    stored = paper(api)
    assert stored["title"] == "A Completely Different Study of Marine Biology"
    assert stored["doi"] in ("", None)
    rows = audit_rows(api)
    assert rows[0]["status"] == "no_match"
    assert "max_similarity" in rows[0]["detail"]


def test_l2_rejects_when_year_or_author_disagree(meta):
    _, api = meta
    threshold = 0.92
    assert resolver.match_candidate(
        dict(title="Attention Is All You Need", authors=["Vaswani"], year="2016"),
        dict(
            title="Attention is all you need",
            authors=["Ashish Vaswani"],
            year="2017",
        ),
        threshold,
    )[0]
    assert not resolver.match_candidate(
        dict(title="Attention Is All You Need", authors=["Vaswani"], year="2010"),
        dict(
            title="Attention is all you need",
            authors=["Ashish Vaswani"],
            year="2017",
        ),
        threshold,
    )[0]
    assert not resolver.match_candidate(
        dict(title="Attention Is All You Need", authors=["Smith"], year="2017"),
        dict(
            title="Attention is all you need",
            authors=["Ashish Vaswani"],
            year="2017",
        ),
        threshold,
    )[0]


# --- failures, breaker, cache ---------------------------------------------------


@pytest.mark.parametrize(
    "response,status",
    [
        (socket.timeout("read timed out"), "timeout"),
        (reply("upstream unavailable", 503), "http_error"),
        (reply("missing", 404), "not_found"),
    ],
)
def test_network_failures_are_structured(response, status):
    transport = FakeTransport(response)
    result = client_for(transport).resolve_doi(DOI)
    assert result["status"] == status
    assert result["record"] is None
    assert result["duration_ms"] >= 0


def test_404_negative_cache_avoids_second_request():
    transport = FakeTransport(reply("missing", 404))
    client = client_for(transport)
    first = client.resolve_doi(DOI)
    second = client.resolve_doi(DOI)
    assert first["status"] == second["status"] == "not_found"
    assert second["cache_hit"] is True
    assert len(transport.calls) == 1


def test_circuit_opens_after_five_failures_and_recovers():
    now = [0.0]
    transport = FakeTransport(*[reply("boom", 502) for _ in range(6)])
    client = resolver.Resolver(
        transport=transport,
        cache=resolver.MemoryCache(),
        rate=1000,
        clock=lambda: now[0],
    )
    client.breaker = resolver.CircuitBreaker(clock=lambda: now[0])
    for _ in range(5):
        assert client.resolve_doi(DOI)["status"] == "http_error"
    assert client.breaker.is_open
    skipped = client.resolve_doi(DOI)
    assert skipped["status"] == "circuit_open"
    assert len(transport.calls) == 5
    now[0] += resolver.BREAKER_COOLDOWN + 1
    assert client.resolve_doi(DOI)["status"] == "http_error"
    assert len(transport.calls) == 6


def test_token_bucket_paces_requests():
    bucket = resolver.TokenBucket(rate=40)
    assert bucket.take() is True
    started = __import__("time").monotonic()
    assert bucket.take() is True
    elapsed = __import__("time").monotonic() - started
    assert elapsed >= 0.02
    assert resolver.Resolver().limiter.rate == resolver.RATE_PER_SECOND


def test_cache_hit_does_not_repeat_request_and_worker_skips_audit(meta):
    _, api = meta
    set_level(api, 1)
    add_paper(api, doi=DOI)
    transport = FakeTransport(crossref_reply())
    client = client_for(transport)
    with api.SessionLocal.begin() as db:
        first = enrich.resolve_paper(db, "paper-1", client=client)
        second = enrich.resolve_paper(db, "paper-1", client=client)
    assert first["status"] == second["status"] == "ok"
    assert len(transport.calls) == 1
    assert len(audit_rows(api)) == 1


def test_database_cache_reuses_positive_record(meta):
    _, api = meta
    transport = FakeTransport(crossref_reply())
    with api.SessionLocal() as db:
        client = resolver.Resolver(transport=transport, cache=resolver.DbCache(db))
        first = client.resolve_doi(DOI)
        second = client.resolve_doi(DOI)
        db.commit()
        row = dict(
            db.execute(text("select * from dl_meta_cache")).mappings().one()
        )
    assert first["status"] == second["status"] == "ok"
    assert second["cache_hit"] is True
    assert len(transport.calls) == 1
    assert bool(row["hit"]) is True
    assert row["source"] == "crossref"


def test_redirect_is_refused_before_following():
    transport = FakeTransport(resolver.RedirectRefused("https://evil.example/"))
    result = client_for(transport).resolve_doi(DOI)
    assert result["status"] == "redirect_refused"
    assert len(transport.calls) == 1


def test_urllib_redirect_handler_refuses_to_follow():
    handler = resolver._RefuseRedirect()
    with pytest.raises(resolver.RedirectRefused):
        handler.redirect_request(
            None, None, 302, "Found", {}, "https://evil.example/works/1"
        )


def test_host_allowlist_rejects_unknown_targets():
    transport = FakeTransport(crossref_reply())
    client = client_for(transport)
    result = client._fetch("https://evil.example/works/1", {})
    assert isinstance(result, dict) and result["status"] == "invalid_host"
    assert transport.calls == []


# --- audit and conflict ---------------------------------------------------------


def test_audit_never_stores_title_authors_or_pdf(meta):
    _, api = meta
    set_level(api, 1)
    secret_title = "PRIVATE-SYNTHETIC-TITLE-9f3a"
    add_paper(api, doi=DOI, title=secret_title)
    transport = FakeTransport(crossref_reply())
    with api.SessionLocal.begin() as db:
        enrich.resolve_paper(db, "paper-1", client=client_for(transport))
    dump = json.dumps(audit_rows(api), ensure_ascii=False)
    assert secret_title not in dump
    assert "Kucsko" not in dump
    assert "pdf" not in dump.lower()
    assert set(audit_rows(api)[0]) >= {
        "host",
        "query_type",
        "status",
        "duration_ms",
        "query_hash",
    }


def test_doi_conflict_does_not_overwrite_other_paper(meta):
    _, api = meta
    set_level(api, 2)
    add_paper(api, paper_id="paper-owner", doi=DOI, title="Owner paper")
    add_paper(
        api,
        paper_id="paper-other",
        doi="",
        title="Attention Is All You Need",
        authors=["Ashish Vaswani"],
        metadata={"year": "2025", "detected": {}},
    )
    transport = FakeTransport(bib_reply())
    with api.SessionLocal.begin() as db:
        result = enrich.resolve_paper(db, "paper-other", client=client_for(transport))
    assert result["status"] == "doi_conflict"
    stored = paper(api, "paper-other")
    assert stored["title"] == "Attention Is All You Need"
    assert stored["doi"] in ("", None)
    rows = audit_rows(api)
    assert rows[0]["detail"] == "doi_conflict"


# --- Worker queue ---------------------------------------------------------------


def test_level_zero_skips_without_outbound_or_audit(meta):
    _, api = meta
    add_paper(api, doi=DOI)
    queue_row(api)
    assert enrich.once(api) == 1
    with api.SessionLocal() as db:
        row = dict(
            db.execute(text("select * from dl_meta_queue")).mappings().one()
        )
    assert row["stage"] == "skipped" and row["last_error"] == "level0"
    assert audit_rows(api) == []
    assert paper(api)["source"] == "Atlas"


def test_worker_is_idempotent_and_counts_attempts(meta):
    _, api = meta
    set_level(api, 1)
    add_paper(api, doi=DOI)
    queue_row(api)
    transport = FakeTransport(crossref_reply())
    client = client_for(transport)
    with api.SessionLocal() as db:
        due = enrich.due(db)
        assert len(due) == 1
    with api.SessionLocal.begin() as db:
        first = enrich.process(db, dict(due[0]), client=client)
        second = enrich.process(db, dict(due[0]), client=client)
    assert first["status"] == "ok"
    assert second["status"] == "duplicate"
    assert len(transport.calls) == 1
    with api.SessionLocal() as db:
        row = dict(
            db.execute(text("select * from dl_meta_queue")).mappings().one()
        )
    assert row["stage"] == "done" and row["attempts"] == 0


def test_worker_failure_increments_attempts_and_backs_off(meta):
    _, api = meta
    set_level(api, 1)
    add_paper(api, doi=DOI)
    queue_row(api)
    transport = FakeTransport(reply("boom", 503))
    with api.SessionLocal() as db:
        row = dict(enrich.due(db)[0])
    with api.SessionLocal.begin() as db:
        result = enrich.process(db, row, client=client_for(transport))
    assert result["status"] == "http_error"
    with api.SessionLocal() as db:
        stored = dict(
            db.execute(text("select * from dl_meta_queue")).mappings().one()
        )
    assert stored["stage"] == "failed" and stored["attempts"] == 1
    assert stored["last_error"].startswith("HTTP 503")
    assert paper(api)["source"] == "Atlas"


def test_worker_circuit_open_defers_without_attempt_penalty(meta):
    _, api = meta
    set_level(api, 1)
    add_paper(api, doi=DOI)
    queue_row(api)
    transport = FakeTransport(*[reply("boom", 502) for _ in range(5)])
    client = client_for(transport)
    for _ in range(5):
        client.resolve_doi(DOI)
    assert client.breaker.is_open
    with api.SessionLocal() as db:
        row = dict(enrich.due(db)[0])
    with api.SessionLocal.begin() as db:
        result = enrich.process(db, row, client=client)
    assert result["status"] == "circuit_open"
    with api.SessionLocal() as db:
        stored = dict(
            db.execute(text("select * from dl_meta_queue")).mappings().one()
        )
    assert stored["stage"] == "failed" and stored["attempts"] == 0
    assert stored["last_error"] == "circuit_open"
    assert audit_rows(api) == []


def test_worker_marks_attempts_exceeded_without_network(meta):
    _, api = meta
    set_level(api, 1)
    add_paper(api, doi=DOI)
    queue_row(api, attempts=5)
    with api.SessionLocal() as db:
        assert enrich.due(db) == []
        row = dict(
            db.execute(text("select * from dl_meta_queue")).mappings().one()
        )
        # The Worker never picks such a row again.
        assert row["attempts"] == 5


def test_worker_resumes_a_stale_running_row(meta):
    _, api = meta
    set_level(api, 1)
    add_paper(api, doi=DOI)
    queue_row(api)
    with api.engine.begin() as db:
        db.exec_driver_sql(
            "update dl_meta_queue set stage='running', next_at='2000-01-01 00:00:00'"
        )
    transport = FakeTransport(crossref_reply())
    with api.SessionLocal() as db:
        due = enrich.due(db)
        assert len(due) == 1 and due[0]["stage"] == "running"
    with api.SessionLocal.begin() as db:
        result = enrich.process(db, dict(due[0]), client=client_for(transport))
    assert result["status"] == "ok"
    assert paper(api)["source"] == "crossref"


def test_level_zero_after_enrichment_keeps_fields_without_new_outbound(meta):
    _, api = meta
    set_level(api, 1)
    add_paper(api, doi=DOI)
    queue_row(api, job="job-1")
    transport = FakeTransport(crossref_reply())
    with api.SessionLocal() as db:
        row = dict(enrich.due(db)[0])
    with api.SessionLocal.begin() as db:
        assert enrich.process(db, row, client=client_for(transport))["status"] == "ok"
    before = len(audit_rows(api))
    set_level(api, 0)
    queue_row(api, job="job-2")
    with api.SessionLocal() as db:
        stored = dict(enrich.due(db)[0])
    with api.SessionLocal.begin() as db:
        assert enrich.process(db, stored, client=client_for(FakeTransport()))[
            "status"
        ] == "skipped"
    assert len(audit_rows(api)) == before
    kept = json.loads(paper(api)["metadata"])
    assert kept["source"] == "crossref"
    assert kept["local"]["title"] == "Local placeholder title"


def test_enqueue_tolerates_missing_migration_and_inserts_when_present(meta):
    _, api = meta
    add_job(api)
    with api.SessionLocal.begin() as db:
        assert resolver.enqueue(db, "job-1", "paper-1") is True
    with api.SessionLocal() as db:
        row = dict(
            db.execute(text("select * from dl_meta_queue")).mappings().one()
        )
    assert row["stage"] == "pending" and row["attempts"] == 0
    with api.engine.begin() as db:
        db.exec_driver_sql("drop table dl_meta_queue")
    with api.SessionLocal.begin() as db:
        assert resolver.enqueue(db, "job-1", "paper-1") is False
    assert enrich.once(api) == 0


def test_autopublish_enqueues_after_success(meta, monkeypatch):
    _, api = meta
    add_job(api)
    monkeypatch.setattr(
        publication, "release", lambda api, db, j: {"resource_id": "paper-1"}
    )
    monkeypatch.setattr(publication, "review", lambda *a, **k: None)
    monkeypatch.setattr(
        publication,
        "record",
        lambda db, j, actor, action, state, reason: dict(
            id=j["id"], result=j.get("result") or {"resource_id": "paper-1"}
        ),
    )
    job = dict(
        id="job-1",
        module="literature",
        owner_id="admin-1",
        result={"resource_id": "paper-1"},
        spec={},
        revision=1,
    )
    with api.SessionLocal.begin() as db:
        published = publication.autopublish(api, db, job)
    assert published["id"] == "job-1"
    with api.SessionLocal() as db:
        row = dict(
            db.execute(text("select * from dl_meta_queue")).mappings().one()
        )
    assert row["job"] == "job-1" and row["paper_id"] == "paper-1"


# --- HTTP permissions and configuration ----------------------------------------


def account(c, name):
    body = dict(
        username=name,
        email=name + "@example.invalid",
        passphrase=secrets.token_urlsafe(24),
    )
    created = c.post("/api/v1/auth/register", json=body)
    assert created.status_code == 201, created.text
    logged = c.post("/api/v1/auth/login", json=body)
    assert logged.status_code == 200, logged.text
    return created.json()["id"], {
        "Authorization": "Bearer " + logged.json()["access_token"]
    }


def test_config_and_audit_are_platform_admin_only(meta):
    c, api = meta
    admin_id, admin = account(c, "metaadmin")
    _, user = account(c, "metareader")
    assert c.get("/api/v1/metadata/config", headers=user).status_code == 403
    assert (
        c.patch(
            "/api/v1/metadata/config", headers=user, json={"level": 1}
        ).status_code
        == 403
    )
    assert c.get("/api/v1/metadata/audit", headers=user).status_code == 403
    config = c.get("/api/v1/metadata/config", headers=admin)
    assert config.status_code == 200
    assert config.json()["level"] == 0
    assert config.json()["outbound_24h"] == 0
    changed = c.patch(
        "/api/v1/metadata/config",
        headers=admin,
        json={"level": 1, "mailto": "owner@example.invalid", "threshold": 0.9},
    )
    assert changed.status_code == 200, changed.text
    assert changed.json()["level"] == 1
    assert changed.json()["mailto"] == "owner@example.invalid"
    with api.SessionLocal() as db:
        assert enrich.flags(db)["level"] == 1
    assert (
        c.patch(
            "/api/v1/metadata/config", headers=admin, json={"mailto": "bad mail"}
        ).status_code
        == 422
    )
    audit = c.get("/api/v1/metadata/audit", headers=admin)
    assert audit.status_code == 200
    assert audit.json()["contains_content"] is False
    assert audit.json()["items"][0]["query_type"] == "config"


def test_manual_enrich_requires_author_or_admin(meta):
    c, api = meta
    admin_id, admin = account(c, "paperadmin")
    user_id, user = account(c, "paperreader")
    add_paper(api, paper_id="paper-admin")
    add_job(api, owner=admin_id, paper_id="paper-admin")
    assert (
        c.post("/api/v1/metadata/enrich/paper-admin", headers=user).status_code
        == 403
    )
    skipped = c.post("/api/v1/metadata/enrich/paper-admin", headers=admin)
    assert skipped.status_code == 200, skipped.text
    assert skipped.json()["status"] == "skipped"
    assert skipped.json()["reason"] == "level0"
    assert c.post("/api/v1/metadata/enrich/missing", headers=admin).status_code == 404


@pytest.mark.network
def test_live_crossref_is_reachable():
    """Manual only: DATALOOM_NETWORK_TEST=1 pytest -q -m network."""
    if os.getenv("DATALOOM_NETWORK_TEST") != "1":
        pytest.skip("真实网络测试需 DATALOOM_NETWORK_TEST=1")
    result = resolver.Resolver(rate=10).resolve_doi(DOI)
    assert result["status"] == "ok", result
    assert result["record"]["source"] == "crossref"
    assert result["record"]["title"]
    assert result["cache_hit"] is False

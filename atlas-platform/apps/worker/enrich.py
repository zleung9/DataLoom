"""Asynchronous bibliographic enrichment (Plan v1.1, branch C).

The Worker consumes ``dl_meta_queue`` after a publication succeeded. It never
touches the upload request path: a failed Crossref/arXiv query leaves the local
record intact and only marks the queue entry for a later retry.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from sqlalchemy import text

from apps.api.services import resolver

LEVEL_KEY = "metadata.resolve.level"
MAILTO_KEY = "metadata.resolve.mailto"
THRESHOLD_KEY = "metadata.match.threshold"
DEFAULT_LEVEL = 0
DEFAULT_THRESHOLD = 0.92


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _dialect(db) -> str:
    bind = getattr(db, "bind", None)
    return bind.dialect.name if bind is not None else "sqlite"


def _db_time(db, value: datetime | None = None) -> datetime:
    """PostgreSQL keeps time zones; SQLite compares naive text timestamps."""
    value = value or utcnow()
    return value if _dialect(db) == "postgresql" else value.replace(tzinfo=None)


def _json_cast(db, parameter: str) -> str:
    return f"cast({parameter} as jsonb)" if _dialect(db) == "postgresql" else parameter


def _flag(db, key, default):
    value = db.scalar(
        text("select value from dl_flags where key=:key"), dict(key=key)
    )
    return default if value is None or value == "" else str(value)


def flags(db) -> dict:
    try:
        level = int(_flag(db, LEVEL_KEY, DEFAULT_LEVEL))
    except (TypeError, ValueError):
        level = DEFAULT_LEVEL
    try:
        threshold = float(_flag(db, THRESHOLD_KEY, DEFAULT_THRESHOLD))
    except (TypeError, ValueError):
        threshold = DEFAULT_THRESHOLD
    return dict(
        level=max(0, min(2, level)),
        threshold=max(0.0, min(1.0, threshold)),
        mailto=_flag(db, MAILTO_KEY, ""),
    )


def set_flag(db, key: str, value: str, user: str | None = None):
    args = dict(key=key, value=str(value), user=user)
    if _dialect(db) == "postgresql":
        db.execute(
            text(
                """insert into dl_flags(key,value,updated_by,updated_at)
                values(:key,:value,:user,CURRENT_TIMESTAMP)
                on conflict (key) do update set value=excluded.value,
                updated_by=excluded.updated_by,updated_at=excluded.updated_at"""
            ),
            args,
        )
    else:
        db.execute(
            text(
                """insert or replace into dl_flags(key,value,updated_by,updated_at)
                values(:key,:value,:user,CURRENT_TIMESTAMP)"""
            ),
            args,
        )


def paper_row(db, paper_id: str) -> dict | None:
    row = (
        db.execute(
            text(
                """select id,doi,title,authors,source,metadata
                from atlas_literature.papers where id=:id"""
            ),
            dict(id=paper_id),
        )
        .mappings()
        .first()
    )
    return dict(row) if row else None


def _metadata(value) -> dict:
    data = resolver.parse_json(value)
    return data if isinstance(data, dict) else {}


def _authors(value) -> list[str]:
    data = resolver.parse_json(value, [])
    if isinstance(data, list):
        return [
            item if isinstance(item, str) else str(item.get("name") or item)
            for item in data
            if isinstance(item, (str, dict))
        ]
    return []


def _local(paper: dict, meta: dict) -> dict:
    return dict(
        title=paper.get("title") or "",
        authors=_authors(paper.get("authors")),
        doi=paper.get("doi") or "",
        year=meta.get("year") or "",
        venue=meta.get("venue") or "",
        source=paper.get("source") or "",
        confidence=meta.get("confidence") or "",
    )


def _conflict(db, paper_id: str, doi: str) -> str:
    target = resolver.normalize_doi(doi)
    if not target:
        return ""
    for row in db.execute(
        text("select id,doi from atlas_literature.papers where doi is not null and doi<>''")
    ).mappings():
        if row["id"] != paper_id and resolver.normalize_doi(row["doi"]) == target:
            return row["id"]
    return ""


def _apply(db, paper: dict, meta: dict, record: dict):
    authors = record.get("authors") or _authors(paper.get("authors"))
    updated = dict(meta)
    updated.setdefault("local", _local(paper, meta))
    updated["source"] = record.get("source") or "crossref"
    updated["detected"] = record
    updated["confidence"] = record.get("confidence", 0.9)
    updated["enriched_at"] = utcnow().isoformat()
    db.execute(
        text(
            f"""update atlas_literature.papers set doi=:doi,title=:title,
            authors={_json_cast(db, ':authors')},source=:source,
            metadata={_json_cast(db, ':metadata')},updated_at=CURRENT_TIMESTAMP
            where id=:id"""
        ),
        dict(
            id=paper["id"],
            doi=record.get("doi") or paper.get("doi") or None,
            title=record.get("title") or paper.get("title"),
            authors=json.dumps(authors, ensure_ascii=False),
            source=record.get("source") or paper.get("source"),
            metadata=json.dumps(updated, ensure_ascii=False),
        ),
    )


def _network_result(client, branch, **kwargs):
    if branch == "doi":
        return client.resolve_doi(kwargs["doi"], kwargs.get("mailto", ""))
    if branch == "arxiv":
        return client.resolve_arxiv(kwargs["arxiv"], kwargs.get("mailto", ""))
    return client.resolve_bibliographic(
        kwargs["title"], kwargs["author"], kwargs["year"], kwargs.get("mailto", "")
    )


def resolve_paper(db, paper_id: str, level: int | None = None,
                  threshold: float | None = None, mailto: str | None = None,
                  job: str = "", client=None) -> dict:
    """Resolve one paper and optionally apply the authoritative record.

    Returns a structured result; network errors never raise.
    """
    current = flags(db)
    level = current["level"] if level is None else max(0, min(2, int(level)))
    threshold = current["threshold"] if threshold is None else float(threshold)
    mailto = current["mailto"] if mailto is None else mailto
    if level <= 0:
        return dict(status="skipped", reason="level0", paper_id=paper_id)
    paper = paper_row(db, paper_id)
    if not paper:
        return dict(status="missing", reason="paper_missing", paper_id=paper_id)
    meta = _metadata(paper.get("metadata"))
    if meta.get("manual") is True:
        return dict(status="skipped", reason="manual", paper_id=paper_id)
    detected = meta.get("detected") if isinstance(meta.get("detected"), dict) else {}
    local = _local(paper, meta)
    doi = resolver.find_doi(
        paper.get("doi"), detected.get("doi"), meta.get("doi")
    )
    arxiv = resolver.find_arxiv_id(
        paper.get("doi"), detected.get("doi"), detected.get("arxiv"),
        meta.get("arxiv"),
    )
    client = client or resolver.Resolver(cache=resolver.DbCache(db))
    if arxiv and (not doi or doi.startswith("10.48550/arxiv.")):
        branch, identifier = "arxiv", arxiv
        result = _network_result(
            client, branch, arxiv=arxiv, mailto=mailto
        )
    elif doi:
        branch, identifier = "doi", doi
        result = _network_result(client, branch, doi=doi, mailto=mailto)
    elif level >= 2 and local["title"]:
        branch, identifier = "bibliographic", ""
        result = _network_result(
            client,
            branch,
            title=local["title"],
            author=resolver.first_author(local["authors"]),
            year=local["year"],
            mailto=mailto,
        )
    else:
        return dict(status="skipped", reason="no_identifier", paper_id=paper_id)

    record = result.get("record")
    match_detail = ""
    if branch == "bibliographic" and result.get("status") == "ok":
        best, best_similarity = None, 0.0
        for candidate in result.get("candidates") or []:
            accepted, similarity = resolver.match_candidate(
                local, candidate, threshold
            )
            if accepted and similarity > best_similarity:
                best, best_similarity = candidate, similarity
        if best is None:
            result = dict(
                result,
                status="no_match",
                record=None,
                detail=f"max_similarity={best_similarity:.3f}",
            )
        else:
            record = best
            match_detail = f"similarity={best_similarity:.3f}"

    if record:
        conflict = _conflict(db, paper_id, record.get("doi") or "")
    else:
        conflict = ""
    if (
        not result.get("cache_hit")
        and result.get("query_type")
        and result.get("status")
        not in ("circuit_open", "rate_limited", "invalid_host", "invalid_identifier")
    ):
        resolver.audit(
            db,
            job,
            paper_id,
            result.get("host") or "",
            result.get("query_type") or "",
            result.get("status") or "error",
            result.get("duration_ms") or 0,
            doi=identifier if branch == "doi" else "",
            detail="doi_conflict"
            if conflict
            else (match_detail or result.get("detail") or ""),
        )
    if conflict:
        return dict(
            status="doi_conflict",
            reason="doi_conflict",
            paper_id=paper_id,
            conflict=conflict,
            record=record,
            source=record.get("source"),
        )
    if record and result.get("status") == "ok":
        _apply(db, paper, meta, record)
        return dict(
            status="ok",
            paper_id=paper_id,
            source=record.get("source"),
            confidence=record.get("confidence"),
            record=record,
        )
    return dict(
        status=result.get("status") or "error",
        paper_id=paper_id,
        detail=result.get("detail") or "",
        source=result.get("source") or "",
    )


def due(db, limit=5):
    now = _db_time(db)
    sql = """select * from dl_meta_queue
    where stage in ('pending','failed','running') and attempts<:max_attempts
    and next_at<=:now order by next_at,job limit :limit"""
    if _dialect(db) == "postgresql":
        sql += " for update skip locked"
    return [
        dict(row)
        for row in db.execute(
            text(sql),
            dict(now=now, limit=max(1, min(50, int(limit))),
                 max_attempts=resolver.MAX_ATTEMPTS),
        ).mappings()
    ]


def _queue(db, job: str, stage: str | None = None, attempts: int | None = None,
           error: str | None = None, next_at: datetime | None = None):
    db.execute(
        text(
            """update dl_meta_queue set stage=coalesce(:stage,stage),
            attempts=coalesce(:attempts,attempts),
            last_error=coalesce(:error,last_error),
            next_at=coalesce(:next_at,next_at) where job=:job"""
        ),
        dict(
            job=job,
            stage=stage,
            attempts=attempts,
            error=error,
            next_at=_db_time(db, next_at) if next_at else None,
        ),
    )


def _backoff(attempts: int) -> datetime:
    return utcnow() + timedelta(seconds=(2, 8, 60, 300)[min(attempts - 1, 3)])


def process(db, queue_row: dict, client=None) -> dict:
    """Process one queue row exactly once per call."""
    job = queue_row["job"]
    current = (
        db.execute(
            text("select * from dl_meta_queue where job=:job"), dict(job=job)
        )
        .mappings()
        .first()
    )
    if current:
        queue_row = dict(current)
    stage = queue_row.get("stage")
    attempts = int(queue_row.get("attempts") or 0)
    if stage in ("done", "skipped"):
        return dict(status="duplicate", job=job)
    if attempts >= resolver.MAX_ATTEMPTS:
        _queue(db, job, stage="failed", error="attempts_exceeded")
        return dict(status="failed", job=job, reason="attempts_exceeded")
    settings = flags(db)
    if settings["level"] <= 0:
        _queue(db, job, stage="skipped", error="level0")
        return dict(status="skipped", job=job, reason="level0")
    _queue(db, job, stage="running", next_at=utcnow() + timedelta(minutes=15))
    result = resolve_paper(
        db,
        queue_row["paper_id"],
        level=settings["level"],
        threshold=settings["threshold"],
        mailto=settings["mailto"],
        job=job,
        client=client,
    )
    status = result.get("status")
    if status == "ok":
        _queue(db, job, stage="done", error="")
    elif status == "doi_conflict":
        _queue(db, job, stage="done", error="doi_conflict")
    elif status in ("no_match", "missing", "skipped", "invalid_identifier"):
        stage_out = "skipped" if status == "skipped" else "done"
        _queue(
            db,
            job,
            stage=stage_out,
            error=result.get("reason") or result.get("detail") or status,
        )
    elif status in ("not_found",):
        _queue(db, job, stage="done", error="no_match")
    elif status == "circuit_open":
        # Keep the job for the automatic retry after the breaker cools down,
        # but do not count this skipped attempt as a failure against attempts.
        _queue(
            db,
            job,
            stage="failed",
            error="circuit_open",
            next_at=utcnow()
            + timedelta(seconds=resolver.BREAKER_COOLDOWN),
        )
    else:
        attempts += 1
        error = result.get("detail") or status or "error"
        if attempts >= resolver.MAX_ATTEMPTS:
            _queue(db, job, stage="failed", attempts=attempts,
                   error="attempts_exceeded")
        else:
            _queue(
                db,
                job,
                stage="failed",
                attempts=attempts,
                error=error,
                next_at=_backoff(attempts),
            )
    return dict(status=status, job=job, paper_id=queue_row["paper_id"],
                detail=result.get("detail") or result.get("reason") or "")


def once(api, limit=5) -> int:
    """Consume due queue rows. Each nested savepoint isolates one job."""
    try:
        with api.SessionLocal.begin() as db:
            rows = due(db, limit)
            for row in rows:
                try:
                    with db.begin_nested():
                        process(db, dict(row))
                except Exception as exc:  # one bad row must not stop the queue
                    print("metadata", row.get("job"), type(exc).__name__, flush=True)
    except Exception as exc:
        # Migration 015 may not be applied yet; the rest of the Worker loop
        # (exports, cleanup, feedback) must keep running.
        print("metadata queue", type(exc).__name__, flush=True)
        return 0
    return len(rows)

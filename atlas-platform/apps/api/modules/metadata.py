"""Metadata enrichment configuration, audit and manual retry endpoints."""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text

from .common import page
from ..services import resolver
from apps.worker import enrich


class ConfigPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    level: int | None = Field(default=None, ge=0, le=2)
    mailto: str | None = Field(default=None, max_length=200)
    threshold: float | None = Field(default=None, ge=0.0, le=1.0)


LEVELS = [
    dict(level=0, name="关闭", outbound="无"),
    dict(level=1, name="标识符", outbound="DOI 或 arXiv ID"),
    dict(level=2, name="书目", outbound="标题、第一作者姓氏、年份"),
]


def _dialect(db) -> str:
    bind = getattr(db, "bind", None)
    return bind.dialect.name if bind is not None else "sqlite"


def _stamp(db, value: datetime) -> datetime:
    return value if _dialect(db) == "postgresql" else value.replace(tzinfo=None)


def _mailto(value: str) -> str:
    mail = value.strip()
    if not mail:
        return ""
    if "\x00" in mail or not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", mail):
        raise HTTPException(422, "联系邮箱格式无效")
    return mail


def _config(db) -> dict:
    values = enrich.flags(db)
    since = _stamp(db, datetime.now(timezone.utc) - timedelta(hours=24))
    outbound = db.scalar(
        text(
            """select count(*) from dl_meta_audit where stamp>=:since
            and query_type in ('doi','arxiv','bibliographic')"""
        ),
        dict(since=since),
    )
    return dict(
        level=values["level"],
        mailto=values["mailto"],
        threshold=values["threshold"],
        outbound_24h=int(outbound or 0),
        hosts=list(resolver.HOSTS),
        levels=LEVELS,
        cache=dict(positive_days=30, negative_days=1),
    )


def router(api):
    r = APIRouter(prefix="/api/v1")
    Db = Depends(api.db_session)

    def platform_admin(db, authorization):
        user = api.authenticate_session(db, authorization)
        if user.role != "admin":
            raise HTTPException(403, "需要平台管理员会话")
        return user

    def owner_or_admin(db, user, paper_id):
        owner = db.scalar(
            text(
                """select owner_id from transfer_jobs where module='literature'
                and kind='upload' and result->>'resource_id'=:paper
                order by updated_at desc limit 1"""
            ),
            dict(paper=paper_id),
        )
        if user.role == "admin" or "admin" in api.module_scopes(db, user, "literature"):
            return
        if owner is None or owner != user.id:
            raise HTTPException(403, "仅作者或平台管理员可重新识别")

    @r.get("/metadata/config")
    def get_config(db=Db, authorization: str | None = Header(None)):
        platform_admin(db, authorization)
        return _config(db)

    @r.patch("/metadata/config")
    def patch_config(
        body: ConfigPatch,
        db=Db,
        authorization: str | None = Header(None),
    ):
        user = platform_admin(db, authorization)
        changes = body.model_dump(exclude_none=True)
        if not changes:
            raise HTTPException(422, "需要至少一个修改字段")
        before = enrich.flags(db)
        keys = {
            "level": enrich.LEVEL_KEY,
            "mailto": enrich.MAILTO_KEY,
            "threshold": enrich.THRESHOLD_KEY,
        }
        if "mailto" in changes:
            changes["mailto"] = _mailto(changes["mailto"])
        written = {}
        for field, value in changes.items():
            if field == "threshold":
                value = format(float(value), ".4f").rstrip("0").rstrip(".")
            enrich.set_flag(db, keys[field], str(value), user.id)
            written[field] = str(value)
        resolver.audit(
            db,
            "",
            "",
            "metadata.config",
            "config",
            "updated",
            0,
            detail=",".join(f"{k}={v}" for k, v in sorted(written.items())),
        )
        db.commit()
        result = _config(db)
        result["changed"] = sorted(written)
        result["before"] = before
        return result

    @r.get("/metadata/audit")
    def audit_list(
        limit: int = 20,
        offset: int = 0,
        db=Db,
        authorization: str | None = Header(None),
    ):
        platform_admin(db, authorization)
        sql = """select id,job,paper_id,host,query_type,status,duration_ms,
        query_hash,detail,stamp from dl_meta_audit"""
        data = page(db, sql, "stamp desc,id desc", {}, limit, offset)
        data["contains_content"] = False
        return data

    @r.post("/metadata/enrich/{paper_id}")
    def enrich_now(
        paper_id: str,
        db=Db,
        authorization: str | None = Header(None),
    ):
        user = api.authenticate_session(db, authorization)
        if not enrich.paper_row(db, paper_id):
            raise HTTPException(404, "文献不存在")
        owner_or_admin(db, user, paper_id)
        settings = enrich.flags(db)
        result = enrich.resolve_paper(
            db,
            paper_id,
            level=settings["level"],
            threshold=settings["threshold"],
            mailto=settings["mailto"],
        )
        db.commit()
        http_status = 200
        if result.get("status") == "missing":
            http_status = 404
        return dict(
            status=result.get("status"),
            reason=result.get("reason") or "",
            detail=result.get("detail") or "",
            source=result.get("source") or "",
            confidence=result.get("confidence"),
            level=settings["level"],
            paper_id=paper_id,
            http_status=http_status,
        )

    return r

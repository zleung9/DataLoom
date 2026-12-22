"""Audit authorization failures, validation, persistence and actual ASGI sends."""

import hashlib
from contextlib import contextmanager
from fastapi import HTTPException
from fastapi.responses import FileResponse, Response
from sqlalchemy import select, func
from datetime import timedelta
from . import storage


def finish(api, ident, state, error=""):
    with api.SessionLocal() as db:
        event = db.get(api.TransferEvent, ident)
        event.status, event.completed_at, event.error = state, api.utcnow(), error
        db.commit()


@contextmanager
def transfer(api, db, request, module, operation, kind, resource, external=None):
    auth = request.headers.get("Authorization")
    event = api.TransferEvent(
        module=module[:32],
        operation=operation,
        resource_type=kind[:80],
        resource_id=resource[:200],
        external_id=external,
        request_id=request.state.rid,
        client_ip=request.client.host if request.client else "",
        user_agent=request.headers.get("User-Agent", "")[:512],
        status="started",
    )
    raw = api.bearer(auth)
    if raw and not raw.startswith("ak_"):
        try:
            event.user_id = api.authenticate_session(db, auth).id
        except HTTPException:
            pass
    if raw and raw.startswith("ak_"):
        candidate = db.scalar(
            select(api.ApiKey).where(api.ApiKey.secret_hash == api.hash_secret(raw))
        )
        if candidate:
            event.user_id, event.api_key_id = candidate.user_id, candidate.id
    db.add(event)
    db.commit()
    ident = event.id
    try:
        user, key = api.authenticate_api_key(db, auth)
        api.require_scope(key, module, operation)
        if operation not in api.module_scopes(db, user, module):
            raise HTTPException(403, "当前模块角色无此权限")
        count = db.scalar(
            select(func.count())
            .select_from(api.TransferEvent)
            .where(
                api.TransferEvent.user_id == user.id,
                (api.TransferEvent.resource_type == "chunk")
                if kind == "chunk"
                else (api.TransferEvent.resource_type != "chunk"),
                api.TransferEvent.started_at > api.utcnow() - timedelta(minutes=1),
            )
        )
        if count > (3000 if kind == "chunk" else 120):
            raise HTTPException(429, "传输请求过多，请稍后重试")
        yield event
        if event.resource_type == "job-export":
            event.status = "queued"
        if operation == "upload":
            event.status, event.completed_at = "completed", api.utcnow()
        db.commit()
    except BaseException as exc:
        db.rollback()
        finish(
            api, ident, "failed", str(getattr(exc, "status_code", type(exc).__name__))
        )
        raise


class Audited:
    async def __call__(self, scope, receive, send):
        sent = 0
        success = False

        async def track(msg):
            nonlocal sent, success
            await send(msg)
            if msg["type"] == "http.response.start":
                success = msg["status"] in (200, 206)
                if msg["status"] == 206:
                    self.partial_length = int(
                        dict(msg["headers"]).get(b"content-length", b"-1")
                    )
            if msg["type"] == "http.response.body":
                sent += len(msg.get("body", b""))

        try:
            await super().__call__(scope, receive, track)
        finally:
            with self.api.SessionLocal() as db:
                e = db.get(self.api.TransferEvent, self.ident)
                done = success and sent == getattr(self, "partial_length", e.bytes)
                e.status, e.completed_at, e.bytes = (
                    ("completed" if done else "failed"),
                    self.api.utcnow(),
                    sent,
                )
                if not done:
                    e.error = "incomplete"
                db.commit()


class Download(Audited, FileResponse):
    pass


class Binary(Audited, Response):
    pass


def deliver(api, event, path, name, mime, sha=None, size=None, content=None):
    if content is None:
        event.bytes, event.sha256 = storage.inspect(path, sha, size)
        resp = Download(path, filename=name, media_type=mime)
    else:
        event.bytes, event.sha256 = len(content), hashlib.sha256(content).hexdigest()
        resp = Binary(
            content, media_type=mime, headers={"Content-Disposition": "attachment"}
        )
    resp.api, resp.ident = api, event.id
    resp.headers.update(
        {
            "X-Atlas-Transfer-ID": event.id,
            "X-Atlas-SHA256": event.sha256,
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        }
    )
    return resp

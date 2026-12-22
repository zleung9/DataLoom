"""Persistent manifests. Each chunk commits only after durable file writes."""

import hashlib, json, os, shutil, uuid
from typing import Literal
from fastapi import Depends, HTTPException, Request, Header
from pydantic import BaseModel, Field, ConfigDict
from sqlalchemy import text
from starlette.concurrency import run_in_threadpool
from . import ingest, batches
from .ingest import require
from ..services import storage
from ..services.transfers import transfer, deliver

CHUNK = 8 * 1024**2


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Part(Strict):
    path: str = Field(min_length=1, max_length=800)
    size: int = Field(gt=0, le=32 * 1024**3)
    sha256: str = Field(pattern="^[a-f0-9]{64}$")


class Spec(Strict):
    module: Literal["bench", "literature", "polymer"]
    target: str = Field(default="", max_length=128, pattern=r"^[\w-]*$")
    base_version: str = Field(default="", max_length=60)
    metadata: dict = Field(default_factory=dict)
    files: list[Part] = Field(min_length=1, max_length=1000)


class Selection(Strict):
    id: str = Field(pattern=r"^[\w-]{1,160}$")
    version: str = Field(default="", max_length=80)


class Export(Strict):
    module: Literal["bench", "literature", "polymer"]
    resources: list[Selection] = Field(min_length=1, max_length=100)
    include_pdf: bool = True
    include_results: bool = False


def fetch(db, jid, lock=False):
    row = (
        db.execute(
            text(
                "select * from transfer_jobs where id=:id"
                + (" for update" if lock else "")
            ),
            dict(id=jid),
        )
        .mappings()
        .first()
    )
    return dict(row) if row else None


def save(db, j, state, error=""):
    j.update(state=state, error=error)
    db.execute(
        text("""update transfer_jobs set state=:state,error=:error,updated_at=now(),
      spec=cast(:s as jsonb),result=cast(:r as jsonb) where id=:id"""),
        dict(
            id=j["id"],
            s=json.dumps(j["spec"]),
            r=json.dumps(j["result"]),
            state=state,
            error=error,
        ),
    )


def public(j):
    return {k: v for k, v in j.items() if k not in ("idem", "fingerprint", "actor")}


def admin(api, db, uid, module):
    return "admin" in api.module_scopes(db, db.get(api.User, uid), module)


def access(api, db, j, event, review=False):
    require(j is not None, "任务不存在", 404)
    if review:
        require(
            admin(api, db, event.user_id, j["module"]), "仅模块管理员可以审核发布", 403
        )
    else:
        require(event.user_id == j["owner_id"], "仅任务所有人可操作", 403)
    event.external_id = j["id"]
    event.resource_id = (
        j["result"].get("resource_id") or j["spec"].get("target") or j["id"]
    )
    event.version = j["result"].get("version") or j["spec"].get("base_version")


def module_of(db, jid, kind):
    return (
        db.scalar(
            text("select module from transfer_jobs where id=:id and kind=:k"),
            dict(id=jid, k=kind),
        )
        or "unknown"
    )


def create(api, db, request, body, kind):
    m = body.module
    op = "upload" if kind == "upload" else "download"
    jid = uuid.uuid4().hex
    with transfer(api, db, request, m, op, "job-" + kind, jid, jid) as event:
        spec = body.model_dump()
        try:
            raw = json.dumps(spec, sort_keys=True, allow_nan=False).encode()
        except ValueError:
            raise HTTPException(422, "元数据包含无效数值") from None
        require(
            len(raw) <= 2 * 1024**2 and b"\\u0000" not in raw, "清单过大或包含非法字符"
        )
        fp = hashlib.sha256(raw).hexdigest()
        idem = request.headers.get("Idempotency-Key") or jid
        require(len(idem) <= 200, "幂等键过长")
        uid = event.user_id
        ingest.lock(db, "jobs-" + uid)
        previous = db.scalar(
            text(
                "select id from transfer_jobs where owner_id=:u and kind=:k and idem=:i"
            ),
            dict(u=uid, k=kind, i=idem),
        )
        if previous:
            j = fetch(db, previous)
            require(j["fingerprint"] == fp, "幂等键已用于不同的任务", 409)
            access(api, db, j, event)
            if kind == "export":
                event.resource_type = "job-replay"
                event.status = "completed"
                event.completed_at = api.utcnow()
            return public(j)
        count = db.scalar(
            text(
                "select count(*) from transfer_jobs where owner_id=:u and state not in ('published','cancelled','expired','rejected')"
            ),
            dict(u=uid),
        )
        require(count < 100, "未清理任务已达上限", 429)
        if kind == "upload":
            state = "uploading"
            paths = set()
            for f in spec["files"]:
                name = batches.clean_path(f["path"])
                require(name not in paths, "路径重复 · " + name, 409)
                paths.add(name)
                f.update(
                    path=name, received=0, file_id=uuid.uuid4().hex, verified=False
                )
            from pathlib import PurePosixPath

            require(
                not any(
                    str(parent) in paths
                    for path in paths
                    for parent in PurePosixPath(path).parents
                ),
                "目录与文件重名",
                409,
            )
            require(
                sum(f.size for f in body.files) <= 32 * 1024**3, "单次任务上限 32 GiB"
            )
            event.resource_id = body.target or jid
            event.version = body.base_version
        else:
            state = "queued"
            require(
                len({(x.id, x.version) for x in body.resources}) == len(body.resources),
                "导出条目重复",
            )
            event.resource_id = body.resources[0].id
            event.version = body.resources[0].version
        db.execute(
            text("""insert into transfer_jobs(id,owner_id,module,kind,state,spec,idem,fingerprint)
          values(:id,:u,:m,:k,:state,cast(:spec as jsonb),:i,:fp)"""),
            dict(
                id=jid,
                u=uid,
                m=m,
                k=kind,
                state=state,
                spec=json.dumps(spec),
                i=idem,
                fp=fp,
            ),
        )
        return public(fetch(db, jid))


def store_chunk(api, db, event, jid, fid, offset, data, digest):
    j = fetch(db, jid, True)
    access(api, db, j, event)
    files = j["spec"]["files"]
    f = next((f for f in files if f["file_id"] == fid), None)
    require(f, "文件不在清单中", 404)
    require(j["state"] in ("uploading", "uploaded"), "任务状态不允许写入", 409)
    event.sha256 = hashlib.sha256(data).hexdigest()
    event.bytes = len(data)
    require(
        data and (not digest or digest == event.sha256),
        f["path"] + " 分片为空或摘要不符",
    )
    p = ingest.obj(api, f)
    p.parent.mkdir(exist_ok=True)
    n = f["received"]
    if offset < n and offset >= 0 and offset + len(data) <= n:
        with p.open("rb") as fp:
            fp.seek(offset)
            require(fp.read(len(data)) == data, "重传内容与已接收字节不符", 409)
    else:
        require(
            offset == n and n + len(data) <= f["size"],
            f"分片偏移或大小错误，应从 {n} 开始",
            409,
        )
        require(
            shutil.disk_usage(p.parent).free > 2 * 1024**3 + len(data),
            "存储余量不足",
            507,
        )
        with p.open("a+b") as fp:
            require(fp.tell() >= n, "暂存文件不完整，请取消后重建", 409)
            fp.truncate(n)
            fp.seek(n)
            fp.write(data)
            fp.flush()
            os.fsync(fp.fileno())
        f["received"] += len(data)
        save(
            db,
            j,
            "uploaded"
            if all(x["received"] == x["size"] for x in files)
            else "uploading",
        )
    return dict(file_id=fid, received=f["received"], state=j["state"])


def attach(r, api):
    Db = Depends(api.db_session)

    @r.post("/uploads", status_code=201)
    def start(body: Spec, request: Request, db=Db):
        return create(api, db, request, body, "upload")

    @r.post("/exports", status_code=202)
    def export(body: Export, request: Request, db=Db):
        return create(api, db, request, body, "export")

    @r.get("/jobs")
    def jobs(request: Request, offset: int = 0, db=Db):
        u = api.authenticate_session(db, request.headers.get("Authorization"))
        allowed = [m for m in api.MODULES if api.module_scopes(db, u, m)]
        admins = [m for m in allowed if admin(api, db, u.id, m)]
        rows = (
            db.execute(
                text("""select * from transfer_jobs where module=any(:allowed) and
          (owner_id=:u or (kind='upload' and module=any(:admins) and state in ('review','publishing','failed','published')))
          order by updated_at desc,id limit 21 offset :off"""),
                dict(allowed=allowed, u=u.id, admins=admins, off=max(0, offset)),
            )
            .mappings()
            .all()
        )
        return dict(items=[public(j) for j in rows[:20]], more=len(rows) > 20)

    def status(request, db, jid, kind):
        j = fetch(db, jid)
        require(j and j["kind"] == kind, "任务不存在", 404)
        auth = request.headers.get("Authorization")
        m = j["module"]
        if (api.bearer(auth) or "").startswith("ak_"):
            user, key = api.authenticate_api_key(db, auth)
            op = "upload" if kind == "upload" else "download"
            api.require_scope(key, m, op)
            require(op in api.module_scopes(db, user, m), "当前模块无权访问", 403)
        else:
            user = api.authorize_module_read(db, auth, m)
        require(
            user.id == j["owner_id"]
            or (kind == "upload" and admin(api, db, user.id, m)),
            "无权查看任务",
            403,
        )
        return public(j)

    @r.get("/uploads/{jid}")
    def upload_status(jid: str, request: Request, db=Db):
        return status(request, db, jid, "upload")

    @r.get("/exports/{jid}")
    def export_status(jid: str, request: Request, db=Db):
        return status(request, db, jid, "export")

    @r.patch(
        "/uploads/{jid}/files/{fid}",
        openapi_extra={
            "requestBody": {
                "required": True,
                "content": {
                    "application/octet-stream": {
                        "schema": {"type": "string", "format": "binary"}
                    }
                },
            }
        },
    )
    async def patch(
        jid: str,
        fid: str,
        request: Request,
        upload_offset: int = Header(...),
        x_chunk_sha256: str = Header(""),
        db=Db,
    ):
        m = module_of(db, jid, "upload")
        with transfer(api, db, request, m, "upload", "chunk", fid, jid) as event:
            event.chunk_file = fid
            event.chunk_offset = upload_offset
            data = bytearray()
            async for chunk in request.stream():
                require(len(data) + len(chunk) <= CHUNK, "分片上限 8 MiB", 413)
                data.extend(chunk)
            return await run_in_threadpool(
                store_chunk,
                api,
                db,
                event,
                jid,
                fid,
                upload_offset,
                data,
                x_chunk_sha256,
            )

    @r.get("/uploads/{jid}/files/{fid}")
    def review_file(jid: str, fid: str, request: Request, db=Db):
        """Only a module administrator may retrieve a submitted file for review."""
        m = module_of(db, jid, "upload")
        with transfer(api, db, request, m, "download", "job-review", fid, jid) as event:
            event.chunk_file = fid
            j = fetch(db, jid)
            access(api, db, j, event, True)
            require(j["state"] == "review", "只可核对已通过校验的待审文件", 409)
            item = next((f for f in j["spec"]["files"] if f["file_id"] == fid), None)
            require(item, "任务中没有此文件", 404)
            return deliver(
                api,
                event,
                ingest.obj(api, item),
                item["path"].split("/")[-1],
                "application/octet-stream",
                item["sha256"],
                item["size"],
            )

    @r.post("/uploads/{jid}/{action}")
    def change(
        jid: str,
        action: Literal["validate", "publish", "reject", "cancel"],
        request: Request,
        db=Db,
    ):
        m = module_of(db, jid, "upload")
        with transfer(
            api, db, request, m, "upload", "job-" + action, jid, jid
        ) as event:
            j = fetch(db, jid, True)
            access(api, db, j, event, action in ("publish", "reject"))
            state = j["state"]
            if action == "publish" and state == "published":
                return public(j)
            if (
                m == "polymer"
                and state in ("failed", "publishing")
                and action in ("publish", "reject")
            ):
                with api.PolymerEngine.connect() as c:
                    prior = c.execute(
                        text(
                            "select dataset_id,published_version from portal_batches where id=:id and published_version is not null"
                        ),
                        dict(id=jid),
                    ).first()
                if prior:
                    d, v = prior
                    j["result"] = dict(
                        resource_id=d,
                        version=v,
                        url="#/polymer/datasets/" + d + "?version=" + v,
                    )
                    event.resource_id, event.version = d, v
                    save(db, j, "published")
                    return public(j)
            if action == "cancel":
                require(
                    state in ("uploading", "uploaded", "invalid", "review"),
                    "当前不能取消",
                    409,
                )
                save(db, j, "cancelled")
            elif action == "reject":
                require(state in ("review", "failed"), "当前不能驳回", 409)
                save(db, j, "rejected")
            else:
                write = action == "publish"
                require(
                    state
                    in (
                        ("review", "publishing", "failed")
                        if write
                        else ("uploaded", "invalid", "review")
                    ),
                    "请先完成上传及校验",
                    409,
                )
                if write:
                    owner = db.get(api.User, j["owner_id"])
                    require(
                        owner
                        and owner.is_active
                        and not owner.must_change_passphrase
                        and "upload" in api.module_scopes(db, owner, m),
                        "提交人已失去上传权限，请驳回并重新提交",
                        403,
                    )
                    save(db, j, "publishing")
                    db.commit()
                    j = fetch(db, jid, True)
                    if j["state"] == "published":
                        return public(j)
                    require(j["state"] == "publishing", "发布状态已变更", 409)
                j["actor"] = event.user_id
                try:
                    with db.begin_nested():
                        result = ingest.run(api, db, j, write)
                except Exception as exc:
                    error = (
                        exc.detail
                        if isinstance(exc, HTTPException)
                        else "处理失败，请核对清单并重试"
                    )
                    save(db, j, "failed" if write else "invalid", error)
                    db.commit()
                    if isinstance(exc, HTTPException):
                        raise
                    print("job", jid, type(exc).__name__, flush=True)
                    raise HTTPException(500, error) from None
                for item in j["spec"]["files"]:
                    item["verified"] = True
                if write:
                    j["result"] = result
                event.version = result["version"]
                event.resource_id = result["resource_id"]
                event.bytes = sum(f["size"] for f in j["spec"]["files"])
                save(db, j, "published" if write else "review")
            return public(j)

    @r.get("/downloads/{jid}")
    def download(jid: str, request: Request, db=Db):
        m = module_of(db, jid, "export")
        with transfer(api, db, request, m, "download", "archive", jid, jid) as event:
            j = fetch(db, jid)
            access(api, db, j, event)
            require(j["state"] == "ready", "导出尚未完成或已过期", 409)
            out = j["result"]
            return deliver(
                api,
                event,
                storage.safe(api.STORAGE_ROOT, "incoming/" + jid + ".zip"),
                m + "-" + jid + ".zip",
                "application/zip",
                out["sha256"],
                out["size"],
            )

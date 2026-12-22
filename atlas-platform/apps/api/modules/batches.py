"""Append-only Polymer releases. Managed objects stay outside legacy mounts."""

import json
from types import SimpleNamespace
from .batch_validation import inspect_file, Invalid, Rule
import re
import uuid
import unicodedata
from pathlib import PurePosixPath
from fastapi import HTTPException, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import text, select
from .common import one, page
from ..services import storage
from ..services.transfers import transfer


class Entry(BaseModel):
    file_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    path: str = Field(min_length=1, max_length=800)


class Batch(BaseModel):
    dataset_id: str = Field(min_length=1, max_length=64)
    base_version: str = Field(min_length=1, max_length=50)
    subset: str = Field(default="default", min_length=1, max_length=80)
    kind: str = Field(
        default="auto", pattern="^(auto|table|trajectory|structure|attachment)$"
    )
    files: list[Entry] = Field(min_length=1, max_length=1000)


def clean_path(value):
    value = unicodedata.normalize("NFC", value)
    if any(
        p in ("", ".", "..") or p.strip() != p or len(p.encode()) > 255
        for p in value.split("/")
    ) or re.search(r"[\\:\x00-\x1f\x7f]", value):
        raise HTTPException(422, "请使用有效的相对路径，不能包含空目录、盘符或上级目录")
    return value


def check_target(conn, dataset, version, paths):
    row = one(conn, "select version from datasets where id=:d for update", d=dataset)
    if row["version"] != version:
        raise HTTPException(409, "基础版本已变更，请根据最新版重新校验")
    if len(paths) != len(set(paths)):
        raise HTTPException(409, "同一批次含重复路径")
    existing = set(
        conn.execute(
            text("select path from files where dataset_id=:d"), dict(d=dataset)
        ).scalars()
    )
    if existing.intersection(paths):
        raise HTTPException(409, "已有同名文件，请更换目标目录")
    combined = existing.union(paths)
    if any(
        str(parent) in combined
        for name in combined
        for parent in PurePosixPath(name).parents
    ):
        raise HTTPException(409, "目录名与文件路径冲突")


def inspect_content(path, name, kind):
    item = SimpleNamespace(
        path=name, requested_kind="dft" if kind == "structure" else kind
    )
    try:
        return inspect_file(item, path, Rule(), None)
    except Invalid as error:
        row = error.report.get("row")
        position = f" · 第 {row} 条" if row else ""
        raise HTTPException(
            422, f"{name}{position} · 校验失败 · {error.report['message']}"
        ) from None
    except Exception:
        raise HTTPException(422, f"{name} · 无法解析，请检查格式和编码") from None


def verify(api, db, owner, dataset, entries, kind):
    files = {}
    for f in db.scalars(
        select(api.StoredFile).where(
            api.StoredFile.id.in_([item.file_id for item in entries]),
            api.StoredFile.created_by == owner,
            api.StoredFile.module == "polymer",
            api.StoredFile.resource_type == "dataset",
            api.StoredFile.resource_id == dataset,
        )
    ):
        files[f.id] = f
    if len(files) != len(entries):
        raise HTTPException(409, "暂存文件不属于本次提交或存在重复")
    result = []
    for entry in entries:
        path = clean_path(entry.path)
        f = files[entry.file_id]
        if (
            PurePosixPath(path).name != unicodedata.normalize("NFC", f.original_name)
            or f.object_key != "incoming/" + f.id
        ):
            raise HTTPException(422, "文件名称与暂存记录不匹配")
        obj = storage.safe(api.STORAGE_ROOT, f.object_key)
        storage.inspect(obj, f.sha256, f.size)
        detected, rows = inspect_content(obj, path, kind)
        result.append(
            dict(
                file_id=f.id,
                path=path,
                size=f.size,
                sha256=f.sha256,
                kind=detected,
                rows=rows,
            )
        )
    return result


def release(c, batch, actor, stamp):
    dataset = batch["dataset_id"]
    base = batch["base_version"]
    if not re.fullmatch(r"[0-9]{1,30}", base):
        raise HTTPException(409, "该数据集不使用数字版本，无法自动发布")
    version = str(int(base) + 1)
    vid = uuid.uuid4().hex
    data = dict(
        d=dataset,
        v=version,
        base=base,
        vid=vid,
        ts=stamp,
        actor=actor,
        bid=batch["id"],
        message="追加 "
        + str(len(batch["manifest"]))
        + " 个文件 · "
        + batch["subset"]
        + " · "
        + batch["kind"],
    )
    c.execute(
        text("""insert into versions(id,dataset_id,version,created_at,file_count,total_bytes,message,snapshot)
        values(:vid,:d,:v,:ts,0,0,:message,'{}')"""),
        data,
    )
    c.execute(
        text("""insert into version_files(version_id,file_id)
        select :vid,vf.file_id from version_files vf join versions v on v.id=vf.version_id
        where v.dataset_id=:d and v.version=:base"""),
        data,
    )
    for f in batch["manifest"]:
        row = dict(data, **f, ident=uuid.uuid4().hex)
        c.execute(
            text("""insert into files(id,dataset_id,path,storage_path,size,sha256,media_type,modified_at)
            values(:ident,:d,:path,'incoming/'||:file_id,:size,:sha256,'application/octet-stream',:ts)"""),
            row,
        )
        c.execute(
            text("insert into version_files(version_id,file_id) values(:vid,:ident)"),
            row,
        )
    c.execute(
        text("""update datasets set version=:v,updated_at=:ts,
        (file_count,total_bytes)=(select count(*),sum(f.size) from version_files vf
         join files f on f.id=vf.file_id where vf.version_id=:vid) where id=:d"""),
        data,
    )
    c.execute(
        text("""update versions v set snapshot=row_to_json(d), file_count=d.file_count,
        total_bytes=d.total_bytes from datasets d where d.id=:d and v.id=:vid"""),
        data,
    )
    c.execute(
        text("""update portal_batches set published_version=:v,published_by=:actor,
        published_at=now() where id=:bid"""),
        data,
    )
    return version


def attach(r, api):
    Db = Depends(api.db_session)

    def engine():
        if api.PolymerEngine is None:
            raise HTTPException(503, "高分子数据库未配置")
        return api.PolymerEngine

    @r.get("/polymer/batches")
    def batches(
        request: Request, dataset_id: str, limit: int = 20, offset: int = 0, db=Db
    ):
        auth = request.headers.get("Authorization")
        user = api.authorize_module_read(db, auth, "polymer")
        admin = "admin" in api.module_scopes(db, user, "polymer") and not api.bearer(
            auth
        ).startswith("ak_")
        sql = """select id,base_version,subset,kind,manifest,created_at,published_version,published_at
            from portal_batches where dataset_id=:d"""
        if not admin:
            sql += " and owner_id=:uid"
        with engine().connect() as c:
            return page(
                c,
                sql,
                "created_at desc,id",
                dict(d=dataset_id, uid=user.id),
                limit,
                offset,
            )

    @r.post("/polymer/batches", status_code=201)
    def create(body: Batch, request: Request, db=Db):
        with transfer(
            api, db, request, "polymer", "upload", "batch", body.dataset_id
        ) as event:
            event.version = body.base_version
            manifest = verify(
                api, db, event.user_id, body.dataset_id, body.files, body.kind
            )
            bid = uuid.uuid4().hex
            with engine().begin() as c:
                check_target(
                    c, body.dataset_id, body.base_version, [x["path"] for x in manifest]
                )
                c.execute(
                    text("""insert into portal_batches(id,dataset_id,base_version,owner_id,subset,kind,manifest)
                    values(:id,:d,:v,:u,:s,:k,cast(:m as jsonb))"""),
                    dict(
                        id=bid,
                        d=body.dataset_id,
                        v=body.base_version,
                        u=event.user_id,
                        s=body.subset,
                        k=body.kind,
                        m=json.dumps(manifest),
                    ),
                )
            event.external_id = bid
            return dict(id=bid, status="validated")

    @r.post("/polymer/batches/{bid}/publish")
    def publish(bid: str, request: Request, db=Db):
        with transfer(
            api, db, request, "polymer", "upload", "publish", bid, bid
        ) as event:
            user = db.get(api.User, event.user_id)
            if "admin" not in api.module_scopes(db, user, "polymer"):
                raise HTTPException(403, "只有模块管理员可以发布")
            with engine().begin() as c:
                b = one(
                    c, "select * from portal_batches where id=:id for update", id=bid
                )
                event.resource_id = b["dataset_id"]
                if b["published_version"]:
                    event.version = b["published_version"]
                    return dict(version=event.version)
                manifest = verify(
                    api,
                    db,
                    b["owner_id"],
                    b["dataset_id"],
                    [Entry(**item) for item in b["manifest"]],
                    b["kind"],
                )
                if manifest != b["manifest"]:
                    raise HTTPException(409, "批次校验值发生变化")
                check_target(
                    c, b["dataset_id"], b["base_version"], [x["path"] for x in manifest]
                )
                event.version = release(c, b, user.id, api.utcnow().isoformat())
                return dict(version=event.version)

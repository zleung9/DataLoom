"""Literature category tags. Reads are open to module readers, writes are platform-admin only."""

import uuid

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import text

from .literature import LiteratureService


class TagBody(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    sort: int | None = Field(default=None, ge=0, le=100000)


class TagPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=60)
    enabled: bool | None = None
    sort: int | None = Field(default=None, ge=0, le=100000)


def _name(value: str) -> str:
    name = value.strip()
    if not name or "\x00" in name or len(name) > 60:
        raise HTTPException(422, "标签名需要有效文本，最多 60 字符")
    return name


def _tag(row) -> dict:
    item = dict(row)
    item["enabled"] = bool(item.get("enabled"))
    return item


def router(api):
    r = APIRouter(prefix="/api/v1")
    Db = Depends(api.db_session)

    def platform_admin(db, authorization):
        user = api.authenticate_session(db, authorization)
        if user.role != "admin":
            raise HTTPException(403, "需要平台管理员会话")
        return user

    def duplicate(db, name, exclude=""):
        return db.scalar(
            text("select id from dl_resource_tags where name=:name and id<>:id limit 1"),
            dict(name=name, id=exclude),
        )

    @r.get("/literature/tags")
    def list_tags(db=Db, authorization: str | None = Header(None)):
        api.authorize_module_read(db, authorization, "literature")
        return LiteratureService(db).tags()

    @r.post("/literature/tags", status_code=201)
    def create_tag(
        body: TagBody, db=Db, authorization: str | None = Header(None)
    ):
        user = platform_admin(db, authorization)
        name = _name(body.name)
        if duplicate(db, name):
            raise HTTPException(409, "标签已存在")
        sort = body.sort
        if sort is None:
            sort = db.scalar(
                text("select coalesce(max(sort),0)+1 from dl_resource_tags")
            )
        tag_id = "tag-" + uuid.uuid4().hex[:12]
        db.execute(
            text(
                """insert into dl_resource_tags(id,name,module,enabled,created_by,sort)
                values(:id,:name,'literature',true,:created_by,:sort)"""
            ),
            dict(id=tag_id, name=name, created_by=user.id, sort=sort),
        )
        db.commit()
        return dict(id=tag_id, name=name, module="literature", enabled=True, sort=sort)

    @r.patch("/literature/tags/{tag_id}")
    def update_tag(
        tag_id: str,
        body: TagPatch,
        db=Db,
        authorization: str | None = Header(None),
    ):
        platform_admin(db, authorization)
        row = db.execute(
            text("select id,name,module,enabled,sort from dl_resource_tags where id=:id"),
            dict(id=tag_id),
        ).mappings().first()
        if not row:
            raise HTTPException(404, "标签不存在")
        changes = body.model_dump(exclude_none=True)
        if not changes:
            raise HTTPException(422, "需要至少一个修改字段")
        if "name" in changes:
            changes["name"] = _name(changes["name"])
            if duplicate(db, changes["name"], tag_id):
                raise HTTPException(409, "标签已存在")
        assignments = ",".join(f"{key}=:{key}" for key in changes)
        db.execute(
            text(
                f"update dl_resource_tags set {assignments} where id=:id"
            ),
            dict(changes, id=tag_id),
        )
        db.commit()
        updated = db.execute(
            text("select id,name,module,enabled,sort from dl_resource_tags where id=:id"),
            dict(id=tag_id),
        ).mappings().first()
        return _tag(updated)

    return r

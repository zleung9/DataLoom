"""One immutable review snapshot per submission. Upload bytes remain in incoming."""

import json, uuid
from datetime import date, datetime, timezone
from fastapi import Depends, HTTPException, Request
from pydantic import BaseModel, Field, ConfigDict
from sqlalchemy import text
from . import jobs, ingest
from .common import page, pattern
from .ingest import require
from ..services import resolver


class Item(BaseModel):
    id: str = Field(max_length=128)
    revision: int


class Command(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: str
    reason: str = Field(default="", max_length=2000)
    metadata: dict | None = None
    modules: dict[str, str] = Field(default_factory=dict)
    active: bool | None = None
    items: list[Item] = Field(min_length=1, max_length=10000)


def available(api, db, m, rid):
    if m == "polymer":
        with api.PolymerEngine.connect() as c:
            ok = c.scalar(
                text("select 1 from live_datasets where id=:r or slug=:r"), dict(r=rid)
            )
    else:
        table = (
            "atlas_bench.live_datasets"
            if m == "bench"
            else "atlas_literature.live_papers"
        )
        ok = db.scalar(text("select 1 from " + table + " where id=:r"), dict(r=rid))
    require(ok, "资源不存在或已下架", 404)


def exportable(api, db, j):
    for x in j["spec"]["resources"]:
        available(api, db, j["module"], x["id"])


def transition(api, db, user, j, action, rev, reason="", metadata=None):
    require(j and j["kind"] == "upload", "资源不存在", 404)
    m, s, jid, owner = j["module"], j["state"], j["id"], j["owner_id"]
    scopes = api.module_scopes(db, user, m)
    admin = "admin" in scopes
    require("upload" in scopes and (admin or user.id == owner), "无操作权限", 403)
    if action in (
        "publish",
        "reject",
        "hide",
        "restore",
        "classify",
        "postapprove",
        "postreject",
    ):
        require(admin, "仅管理员可审核", 403)
    if action in ("submit", "withdraw", "validate"):
        require(user.id == owner, "仅作者可操作", 403)
    if (
        action == "publish"
        and s == "published"
        and rev == j["revision"] - 1
        and db.scalar(
            text("select action from dl_events where job=:id and revision=:r"),
            dict(id=jid, r=j["revision"]),
        )
        == "publish"
    ):
        return jobs.public(j)
    require(rev == j["revision"], "版本已变更，请刷新", 409)
    rules = {
        "validate": ["uploaded", "invalid", "failed"],
        "submit": ["draft", "rejected"],
        "withdraw": ["review"],
        "reject": ["review", "failed"],
        "publish": ["review", "failed", "publishing"],
        "postapprove": ["published"],
        "postreject": ["published"],
        "cancel": ["uploading", "uploaded", "invalid", "draft", "rejected"],
        "edit": ["draft", "rejected"],
        "classify": ["draft", "review", "rejected"],
        "hide": ["published"],
        "restore": ["hidden"],
    }
    require(s in rules.get(action, []), "当前状态不允许此操作，请刷新", 409)
    reason = reason.strip()
    if action in ("reject", "hide", "postreject"):
        require(len(reason) >= 2, "请填写具体原因")
    state = {
        "withdraw": "draft",
        "reject": "rejected",
        "cancel": "cancelled",
        "hide": "hidden",
        "restore": "published",
        "submit": "review",
        "publish": "published",
        "postapprove": "published",
        "postreject": "draft",
    }.get(action, "draft")
    spec = j["spec"]
    target = spec.get("target")
    rid = j["result"].get("resource_id") or target or jid
    if m == "polymer":
        with api.PolymerEngine.connect() as c:
            pending = c.scalar(
                text("select 1 from dl_receipts where job=:j and revision=:v"),
                dict(j=jid, v=rev),
            )
            require(not pending, "版本正在同步，请刷新", 409)
    if action in ("postapprove", "postreject"):
        ingest.lock(db, "visibility-" + m + rid)
        if action == "postreject":
            if m == "polymer":
                with api.PolymerEngine.begin() as c:
                    c.execute(
                        text(
                            "insert into dl_hidden values(:r,:j) on conflict do nothing"
                        ),
                        dict(r=rid, j=jid),
                    )
                    receipt(c, j, action, user.id, reason, j["result"])
            db.execute(
                text(
                    "insert into dl_hidden values(:m,:r,:j) on conflict do nothing"
                ),
                dict(m=m, r=rid, j=jid),
            )
        review(db, jid, m, "rejected" if action == "postreject" else "approved",
               user.id, reason)
        return record(db, j, user.id, action, state, reason)
    if action in ("hide", "restore"):
        ingest.lock(db, "visibility-" + m + rid)
        require(not target, "请在资源首版上管理整项可见性", 409)
        if m == "polymer":
            with api.PolymerEngine.begin() as c:
                c.execute(
                    text(
                        "insert into dl_hidden values(:r,:j) on conflict do nothing"
                        if action == "hide"
                        else "delete from dl_hidden where rid=:r and job=:j"
                    ),
                    dict(r=rid, j=jid),
                )
                receipt(c, j, action, user.id, reason, j["result"])
        db.execute(
            text(
                "insert into dl_hidden values(:m,:r,:j) on conflict do nothing"
                if action == "hide"
                else "delete from dl_hidden where module=:m and rid=:r and job=:j"
            ),
            dict(m=m, r=rid, j=jid),
        )
    elif action in ("validate", "submit", "edit", "classify", "publish"):
        if action in ("edit", "classify"):
            require(
                metadata is not None and len(json.dumps(metadata)) < 2000000,
                "元数据无效",
            )
            if action == "classify":
                if "tags" in metadata:
                    ingest.strings(metadata, "tags")
                if "category" in metadata:
                    ingest.field(metadata, "category")
                require(set(metadata) <= {"tags", "category"}, "仅可修改分类与标签")
                spec["metadata"].update(metadata)
                if s == "review":
                    state = "review"
            else:
                spec["metadata"] = metadata
        if action == "submit" and target and m == "literature":
            spec["parent_files"] = list(
                db.scalars(
                    text(
                        "select id from atlas_literature.live_files where paper_id=:r order by id"
                    ),
                    dict(r=target),
                )
            )
        if target:
            ingest.lock(db, "visibility-" + m + target)
            available(api, db, m, target)
            if action == "publish" and m == "literature" and "parent_files" in spec:
                require(
                    spec["parent_files"]
                    == list(
                        db.scalars(
                            text(
                                "select id from atlas_literature.live_files where paper_id=:r order by id"
                            ),
                            dict(r=target),
                        )
                    ),
                    "原文版本已变化，需重新申请",
                    409,
                )
        if action == "publish":
            if m == "polymer":
                ingest.lock(db, "visibility-" + m + rid)
            require(
                "upload" in api.module_scopes(db, db.get(api.User, owner), m),
                "作者已失去上传权限",
                403,
            )
            frozen = db.scalar(
                text("select snapshot from dl_events where job=:j and revision=:v"),
                dict(j=jid, v=rev),
            )
            require(
                (frozen is None and rev == 1) or (frozen and frozen["spec"] == spec),
                "审核快照不一致",
                409,
            )
        j["actor"] = user.id
        result = ingest.run(api, db, j, action == "publish")
        for f in spec["files"]:
            f["verified"] = True
        j["result"] = (
            result
            if action == "publish"
            else dict(resource_id=result["resource_id"], version=result["version"])
        )
    if action == "validate" and spec.get("replaces"):
        old = jobs.fetch(db, spec["replaces"], True)
        require(
            old and old["state"] in ("draft", "rejected") and old["module"] == m,
            "原草稿已变更",
            409,
        )
        transition(
            api, db, user, old, "cancel", spec["prior_revision"], "文件替换为 " + jid
        )
    if action == "validate":
        record(db, j, user.id, "validate", "draft", reason)
        return autopublish(api, db, j)
    return record(db, j, user.id, action, state, reason)


def autopublish(api, db, j):
    """Publish a validated upload as its author through the full release path."""
    try:
        with db.begin_nested():
            release(api, db, j)
    except HTTPException as exc:
        detail = str(exc.detail)
        return record(db, j, j["owner_id"], "autopublish", "failed", detail, detail)
    review(db, j["id"], j["module"], "pending")
    published = record(db, j, j["owner_id"], "autopublish", "published", "direct")
    if j["module"] == "literature":
        paper_id = (j.get("result") or {}).get("resource_id")
        if paper_id:
            # Missing migration 015 must never turn a successful publish into
            # a failure; enqueue() absorbs that case.
            resolver.enqueue(db, j["id"], paper_id)
    return published


def release(api, db, j):
    owner, m, jid = j["owner_id"], j["module"], j["id"]
    require(
        "upload" in api.module_scopes(db, db.get(api.User, owner), m),
        "作者已失去上传权限，请联系管理员",
        403,
    )
    spec = j["spec"]
    target = spec.get("target")
    rid = j["result"].get("resource_id") or target or jid
    if m == "polymer":
        with api.PolymerEngine.connect() as c:
            pending = c.scalar(
                text("select 1 from dl_receipts where job=:j and revision=:v"),
                dict(j=jid, v=j["revision"]),
            )
        require(not pending, "版本正在同步，请刷新", 409)
        ingest.lock(db, "visibility-" + m + rid)
    if target:
        ingest.lock(db, "visibility-" + m + target)
        available(api, db, m, target)
        if m == "literature" and "parent_files" in spec:
            require(
                spec["parent_files"]
                == list(
                    db.scalars(
                        text(
                            "select id from atlas_literature.live_files where paper_id=:r order by id"
                        ),
                        dict(r=target),
                    )
                ),
                "原文版本已变化，需重新申请",
                409,
            )
    j["actor"] = owner
    result = ingest.run(api, db, j, True)
    if m == "polymer":
        with api.PolymerEngine.begin() as c:
            # reconcile() compares dl_receipts.action with the recorded event.
            c.execute(
                text(
                    "update dl_receipts set action='autopublish' where job=:j and revision=:v"
                ),
                dict(j=jid, v=j["revision"]),
            )
    j["result"] = result
    return result


def review(db, jid, module, status, actor=None, reason=""):
    row = db.scalar(
        text("select 1 from dl_postreview where job=:j"), dict(j=jid)
    )
    if row:
        db.execute(
            text(
                """update dl_postreview set module=:m,status=:s,actor=:a,reason=:r,
                stamp=now() where job=:j"""
            ),
            dict(j=jid, m=module, s=status, a=actor, r=reason),
        )
    else:
        db.execute(
            text(
                """insert into dl_postreview(job,module,status,actor,reason,stamp)
                values(:j,:m,:s,:a,:r,now())"""
            ),
            dict(j=jid, m=module, s=status, a=actor, r=reason),
        )


def postreview(db, jid):
    row = (
        db.execute(
            text(
                "select job,module,status,actor,reason,stamp from dl_postreview where job=:j"
            ),
            dict(j=jid),
        )
        .mappings()
        .first()
    )
    return dict(row) if row else None


def record(db, j, actor, action, state, reason, error=""):
    spec = j["spec"]
    jid = j["id"]
    if action == "submit":
        j["submitted_at"] = datetime.now(timezone.utc)
    j["revision"] += 1
    jobs.save(
        db,
        j,
        state,
        error or (reason if action in ("reject", "hide", "postreject") else ""),
    )
    db.execute(
        text(
            "update transfer_jobs set revision=:revision,submitted_at=:submitted_at where id=:id"
        ),
        j,
    )
    db.execute(
        text(
            """insert into dl_events(job,actor,action,revision,reason,snapshot) values(:j,:u,:a,:v,:r,cast(:x as jsonb))"""
        ),
        dict(
            j=jid,
            u=actor,
            a=action,
            v=j["revision"],
            r=reason,
            x=json.dumps(dict(spec=spec, result=j["result"], state=state)),
        ),
    )
    return jobs.public(j)


def receipt(c, j, action, actor, reason, result):
    # Persist the decision in the same transaction as the Polymer catalog switch.
    c.execute(
        text(
            "insert into dl_receipts(job,revision,action,actor,reason,result) values(:j,:v,:a,:u,:r,cast(:out as jsonb))"
        ),
        dict(
            j=j["id"],
            v=j["revision"],
            a=action,
            u=actor,
            r=reason,
            out=json.dumps(result),
        ),
    )


def reconcile(api):
    if api.PolymerEngine is None:
        return
    with api.PolymerEngine.connect() as c:
        receipts = (
            c.execute(
                text(
                    "select * from dl_receipts where not synced order by created_at limit 50"
                )
            )
            .mappings()
            .all()
        )
    for row in receipts:
        jid = row["job"]
        rev = row["revision"]
        action = row["action"]
        with api.SessionLocal.begin() as db:
            job = jobs.fetch(db, jid, True)
            if not job or job["revision"] < rev:
                continue
            if job["revision"] == rev:
                job["result"] = row["result"]
                if action in ("hide", "restore"):
                    db.execute(
                        text(
                            "insert into dl_hidden values('polymer',:r,:j) on conflict do nothing"
                            if action == "hide"
                            else "delete from dl_hidden where module='polymer' and rid=:r and job=:j"
                        ),
                        dict(r=job["result"]["resource_id"], j=jid),
                    )
                record(
                    db,
                    job,
                    row["actor"],
                    action,
                    "hidden" if action == "hide" else "published",
                    row["reason"],
                )
            require(
                db.scalar(
                    text("select action from dl_events where job=:j and revision=:v"),
                    dict(j=jid, v=rev + 1),
                )
                == action,
                "跨库状态不一致",
                409,
            )
        with api.PolymerEngine.begin() as c:
            c.execute(
                text("update dl_receipts set synced=true where job=:j and revision=:v"),
                dict(j=jid, v=rev),
            )


def process(api, db, bid):
    row = (
        db.execute(text("select * from dl_batches where id=:b for update"), dict(b=bid))
        .mappings()
        .one()
    )
    cmd = Command(**row["payload"])
    results = row["results"]
    start = len(results)
    for item in cmd.items[start : start + 20]:
        result = dict(id=item.id, revision=item.revision)
        try:
            with db.begin_nested():
                user = db.get(api.User, row["actor"], populate_existing=True)
                require(
                    user and user.is_active and not user.must_change_passphrase,
                    "账户已停用",
                    403,
                )
                if cmd.action == "grant":
                    out = api.update_grant(
                        db,
                        user,
                        item.id,
                        api.Grant(
                            revision=item.revision,
                            modules=cmd.modules,
                            active=cmd.active,
                        ),
                    )
                else:
                    out = transition(
                        api,
                        db,
                        user,
                        jobs.fetch(db, item.id, True),
                        cmd.action,
                        item.revision,
                        cmd.reason,
                        cmd.metadata,
                    )
                result.update(status="success", current=out["revision"])
        except HTTPException as e:
            result.update(
                status="skipped" if e.status_code == 409 else "failed", reason=e.detail
            )
        except Exception as e:
            print("batch", bid, type(e).__name__, flush=True)
            result.update(status="failed", reason="处理失败，请重试")
        results.append(result)
    done = len(results) == len(cmd.items)
    db.execute(
        text("update dl_batches set results=cast(:r as jsonb),done=:done where id=:b"),
        dict(b=bid, r=json.dumps(results), done=done),
    )
    return dict(id=bid, results=results, done=done)


def once(api, db):
    bid = db.scalar(
        text(
            "select id from dl_batches where not done order by created_at limit 1 for update skip locked"
        )
    )
    if bid:
        process(api, db, bid)
    return bool(bid)


def attach(r, api):
    Db = Depends(api.db_session)

    def actor(request, db):
        return api.authenticate_session(db, request.headers.get("Authorization"))

    @r.get("/publications")
    def listing(
        request: Request,
        review: bool = False,
        module: str = "",
        q: str = "",
        author: str = "",
        state: str = "",
        since: date | None = None,
        until: date | None = None,
        job: str = "",
        applications: bool = False,
        post_review: str = "",
        offset: int = 0,
        limit: int = 20,
        targets: bool = False,
        db=Db,
    ):
        u = actor(request, db)
        require(
            not post_review or post_review in ("pending", "approved", "rejected"),
            "事后审核状态无效",
        )
        if review and not post_review and not state:
            post_review = "pending"
        allowed = [
            m
            for m in api.MODULES
            if ("admin" if review else "read") in api.module_scopes(db, u, m)
        ]
        require(not review or allowed, "需要审核权限", 403)
        sql = """select j.*,u.username from transfer_jobs j join users u on u.id=j.owner_id where j.kind='upload' and j.module=any(:allowed) and j.state in ('draft','review','published','hidden','rejected','publishing','failed') and (:review or j.owner_id=:uid)
        and concat_ws(' ',j.id,j.spec->'metadata',j.spec->>'target',j.result->>'resource_id') ilike :q and u.username ilike :author"""
        args = dict(
            allowed=allowed,
            review=review,
            uid=u.id,
            q=pattern(q),
            author=pattern(author),
        )
        for k, v in [("state", state), ("module", module), ("id", job)]:
            if v:
                sql += " and j." + k + "=:" + k
                args[k] = v
        if applications:
            sql += " and (submitted_at is not null or state in ('review','published','hidden','rejected'))"
        if post_review:
            sql += " and exists(select 1 from dl_postreview pr where pr.job=j.id and pr.status=:post_review)"
            args["post_review"] = post_review
        if since:
            sql += " and coalesce(submitted_at,j.updated_at)>=:since"
            args["since"] = since
        if until:
            sql += " and coalesce(submitted_at,j.updated_at)<:until + interval '1 day'"
            args["until"] = until
        if targets:
            return [
                dict(x)
                for x in db.execute(
                    text("select id,revision from (" + sql + ") t order by id"), args
                ).mappings()
            ]
        data = page(db, sql, "j.updated_at desc,j.id", args, limit, offset)
        data["items"] = [jobs.public(j) for j in data["items"]]
        for j in data["items"]:
            j["post_review"] = postreview(db, j["id"])
            j["changes"] = [
                dict(x)
                for x in db.execute(
                    text(
                        "select action,revision,stamp,reason from dl_events where job=:id order by revision desc limit 12"
                    ),
                    dict(id=j["id"]),
                ).mappings()
            ]
            if j["spec"].get("target"):
                prior = db.scalar(
                    text(
                        "select spec from transfer_jobs where kind='upload' and module=:m and state='published' and result->>'resource_id'=:r and id<>:j order by updated_at desc limit 1"
                    ),
                    dict(m=j["module"], r=j["spec"]["target"], j=j["id"]),
                )
                if prior:
                    before = {f["path"]: f["sha256"] for f in prior["files"]}
                    j["diff"] = {
                        f["path"]: (
                            "新增"
                            if f["path"] not in before
                            else "未变更"
                            if f["sha256"] == before[f["path"]]
                            else "修改"
                        )
                        for f in j["spec"]["files"]
                    }
                    if j["spec"].get("edition"):
                        for old in before.keys() - j["diff"].keys():
                            j["diff"][old] = "移除"

        return data

    @r.post("/actions")
    def apply(body: Command, request: Request, db=Db):
        u = actor(request, db)
        bid = uuid.uuid4().hex
        require(
            body.action
            in (
                "submit",
                "withdraw",
                "publish",
                "reject",
                "cancel",
                "edit",
                "classify",
                "hide",
                "restore",
                "grant",
                "postapprove",
                "postreject",
            ),
            "无效操作",
        )
        require(len({i.id for i in body.items}) == len(body.items), "重复选择")
        db.execute(
            text(
                "insert into dl_batches(id,actor,payload) values(:b,:u,cast(:x as jsonb))"
            ),
            dict(b=bid, u=u.id, x=body.model_dump_json()),
        )
        result = (
            process(api, db, bid)
            if len(body.items) <= 20
            else dict(id=bid, results=[], done=False)
        )
        db.commit()
        return result

    @r.get("/actions/{bid}")
    def status(bid: str, request: Request, db=Db):
        u = actor(request, db)
        row = (
            db.execute(
                text("select id,results,done from dl_batches where id=:b and actor=:u"),
                dict(b=bid, u=u.id),
            )
            .mappings()
            .first()
        )
        require(row, "批次不存在", 404)
        return dict(row)

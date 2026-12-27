import json
import hmac
import os
import re
import time
import unicodedata
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import text

REPO = 1506950902
NAME = "zleung9/DataLoom"


def enabled():
    return os.getenv("FEEDBACK_GITHUB") == "1"


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Submission(Model):
    nonce: UUID
    title: str = Field(min_length=1, max_length=150)
    description: str = Field(min_length=1, max_length=8000)
    category: Literal["Bug", "功能建议", "体验优化", "数据纠错", "账户问题", "其他"]
    module: Literal[
        "文献库", "数据集", "评测集", "传输中心", "账户", "全站", "Data Studio"
    ]
    page_type: Literal["列表", "详情", "阅读", "编辑", "管理", "总览"] = "总览"
    steps: str = Field("", max_length=3000)
    expected: str = Field("", max_length=3000)


class Reply(Model):
    nonce: UUID
    message: str = Field(min_length=1, max_length=5000)


class Draft(Model):
    title: str = Field(min_length=1, max_length=120)
    summary: str = Field(min_length=1, max_length=2000)
    steps: str = Field("", max_length=1500)
    expected: str = Field("", max_length=1500)
    criteria: str = Field(min_length=1, max_length=1500)


class Action(Model):
    version: int = Field(ge=1)
    kind: Literal[
        "回复",
        "备注",
        "受理",
        "要求补充",
        "优先级",
        "解决",
        "不采纳",
        "合并",
        "保存",
        "批准",
        "关联",
        "核对",
        "撤销",
    ]
    message: str = Field("", max_length=5000)
    target: int = Field(0, ge=0, lt=10**12)
    draft: Draft | None = None


class Cursor(Model):
    cursor: int = Field(ge=1, lt=2**63)


STAGES = {
    "discussion",
    "proposal_confirmed",
    "approved_for_implementation",
    "implementing",
    "testing",
    "released",
    "completed",
    "blocked",
    "rejected",
}
RESOLUTIONS = {
    "fixed",
    "released",
    "planned",
    "duplicate",
    "not_reproducible",
    "declined",
    "unknown",
}
STAGE_TRANSITIONS = {
    "discussion": {"discussion", "proposal_confirmed", "blocked", "rejected"},
    "proposal_confirmed": {"proposal_confirmed", "approved_for_implementation", "blocked", "rejected"},
    "approved_for_implementation": {"approved_for_implementation", "implementing", "blocked", "rejected"},
    "implementing": {"implementing", "testing", "blocked", "rejected"},
    "testing": {"testing", "released", "implementing", "blocked", "rejected"},
    "released": {"released", "completed", "testing", "blocked"},
    "completed": {"completed"},
    "blocked": STAGES,
    "rejected": {"rejected"},
}


class IssueBinding(Model):
    github_repo: str = Field(min_length=1, max_length=120)
    github_issue_number: int = Field(gt=0, lt=2**63)
    github_issue_url: str = Field(min_length=1, max_length=300)
    github_state: Literal["open", "closed"] = "open"


class AgentState(Model):
    github_state: Literal["open", "closed"] | None = None
    stage: str | None = None
    resolution: str | None = None
    resolution_summary: str | None = Field(default=None, max_length=4000)


def issue_url(number: int) -> str:
    return f"https://github.com/{NAME}/issues/{number}"


def validate_issue_binding(body: IssueBinding):
    check(body.github_repo == NAME, "GitHub 仓库不在允许名单内", 422)
    check(body.github_issue_url == issue_url(body.github_issue_number), "Issue URL 格式不正确", 422)


def agent_stage_change(current: str, target: str):
    check(target in STAGES, "处理阶段无效", 422)
    check(target in STAGE_TRANSITIONS.get(current, {current}), "不允许的处理阶段变化", 409)


def check(ok, msg="状态已变化，请刷新后复核", code=409):
    if not ok:
        raise HTTPException(code, msg)


def sql(db, statement, **kw):
    return db.execute(text(statement), kw)


INTERNAL_ONLY = re.compile(
    r"[账帐帳][户戶号號]|安全|保密|机密|漏洞|泄露|泄漏|泄密|隐私|密码|凭据|私钥|密钥|令牌|"
    r"security|confidential|vulnerabilit|privacy|password|passphrase|credential|account",
    re.IGNORECASE,
)


def sensitive(value):
    normalized = unicodedata.normalize("NFKC", value)
    return INTERNAL_ONLY.search("".join(
        c for c in normalized if not c.isspace() and unicodedata.category(c) != "Cf"
    ))


def private(f):
    return (
        f["category"] == "账户问题"
        or f["module"] == "账户"
        or any(sensitive(f[k]) for k in ("title", "description", "expected", "steps"))
    )


def public(d, marker):
    d = Draft.model_validate(d).model_dump()
    raw = unicodedata.normalize("NFKC", "\n".join(d.values()))
    check(
        not sensitive(raw)
        and not re.search(
            r"手机号|身份证|电话号|住址|员工号|学号|邮箱|反馈编号|javascript:|data:|mailto:|file:|ftp:|"
            r"[@<>/\\#\[\]{}\x00-\x09\x0b-\x1f]|https?:|[a-zA-Z0-9][.。][a-zA-Z0-9]|::|localhost|\d{7}|[a-zA-Z0-9_=-]{24}|gh[pousr]_|ak_|sk-|github_pat|bearer|token|secret|api[ _-]?key|pass(word|phrase)|private key|username|internal|confidential|\bF-\d+|日志|内网|密钥|令牌|密码|账户|账号|邮箱|用户[名号]|姓名|机密|保密|未公开|研究数据|附件|样本编号|实验数据|漏洞|安全|隐私",
            raw,
            re.IGNORECASE,
        )
        and not any(unicodedata.category(c) == "Cf" for c in raw)
        and "\n" not in d["title"],
        "疑似敏感内容、路径、链接或提及，请脱敏后重新保存",
        422,
    )
    body = "\n\n".join(
        "## " + label + "\n" + d[k]
        for k, label in [
            ("summary", "问题摘要"),
            ("steps", "复现步骤"),
            ("expected", "期望行为"),
            ("criteria", "验收标准"),
        ]
        if d[k]
    )
    return {"title": d["title"], "body": body + f"\n\n<!-- dataloom:{marker} -->"}


def event(db, f, actor, kind, message="", status=None, internal=False, nonce=None):
    status = status or f["status"]
    sql(
        db,
        "update feedback set status=:s,version=version+1,updated_at=case when :internal then updated_at else now() end where id=:id",
        s=status,
        id=f["id"],
        internal=internal,
    )
    return sql(
        db,
        """insert into feedback_events(fid,actor,kind,message,before_status,after_status,internal,nonce)
 values(:id,:a,:k,:m,:b,:s,:internal,:nonce) returning id""",
        id=f["id"],
        a=actor,
        k=kind,
        m=message,
        b=f["status"],
        s=status,
        internal=internal,
        nonce=nonce,
    ).scalar()


JOIN = """ from feedback f left join feedback_github_jobs j on j.id=f.job_id
 left join feedback_reads r on r.fid=f.id and r.reader=:uid """
SYNC = """case when f.github_issue_url is not null then '已关联' when j.id is null then '未提交' when j.phase='check' or (j.phase='sending' and j.lease_until<now()) then '需核对' when j.error is not null then '同步失败' when j.issue_id is null then '待同步' else '已关联' end"""
UNREAD = """exists(select from feedback_events e where e.fid=f.id and e.id>coalesce(r.cursor_id,0) and e.actor is distinct from :uid and (:admin or not e.internal))"""
FIELDS = (
    "f.id,f.title,f.category,f.module,f.status,f.updated_at,f.review,"
    "coalesce(f.github_issue_url,case when j.issue_id is not null then j.url end) as url,"
    "coalesce(f.github_state,j.remote) as remote,j.reason,coalesce(f.last_synced_at,j.synced_at) as synced_at,"
    "f.github_repo,f.github_issue_number,f.github_issue_url,f.github_state,f.stage,f.resolution,f.resolution_summary,"
    + SYNC
    + " as sync,"
    + UNREAD
    + " as unread"
)
TODO = "(f.status in ('待处理','处理中') or f.review or j.error is not null or j.phase='check')"


def router(api):
    r = APIRouter(prefix="/api/v1", tags=["反馈中心"])

    def auth(db=Depends(api.db_session), authorization: str | None = Header(None)):
        u = api.authenticate_session(db, authorization)
        return db, u.id, u.role == "admin"

    def manager(ctx=Depends(auth)):
        check(ctx[2], "仅平台管理员可操作", 403)
        return ctx

    def fetch(ctx, id, lock=False):
        db, uid, admin = ctx
        f = (
            sql(
                db,
                "select * from feedback where id=:id and (:admin or owner_id=:uid)"
                + (" for update" if lock else ""),
                uid=uid,
                admin=admin,
                id=id,
            )
            .mappings()
            .first()
        )
        check(f, "反馈不存在", 404)
        return f

    @r.post("/feedback")
    def create(body: Submission, ctx=Depends(auth)):
        db, uid, _ = ctx

        i = sql(
            db,
            """insert into feedback(owner_id,nonce,title,description,category,module,page_type,steps,expected)
 values(:uid,:nonce,:title,:description,:category,:module,:page_type,:steps,:expected) on conflict do nothing returning id""",
            uid=uid,
            **body.model_dump(),
        ).scalar()
        if i:
            event(db, fetch(ctx, i), uid, "提交")
        else:
            i = sql(
                db,
                "select id from feedback where owner_id=:uid and nonce=:n",
                uid=uid,
                n=body.nonce,
            ).scalar()
        db.commit()
        return {"id": i}

    @r.get("/feedback/count")
    def count(ctx=Depends(auth)):
        db, uid, admin = ctx
        return (
            sql(
                db,
                "select count(*) filter(where "
                + UNREAD
                + ") unread,count(*) filter(where "
                + TODO
                + " and :admin) pending"
                + JOIN
                + "where (:admin or f.owner_id=:uid)",
                uid=uid,
                admin=admin,
            )
            .mappings()
            .one()
        )

    @r.get("/feedback")
    def listing(
        all: bool = False,
        pending: bool = False,
        status: str = Query("", max_length=12),
        category: str = Query("", max_length=12),
        module: str = Query("", max_length=20),
        priority: str = Query("", max_length=8),
        hours: int = Query(0, ge=0, le=87600),
        failed: bool = False,
        oldest: bool = False,
        offset: int = Query(0, ge=0, le=1000000),
        limit: int = Query(15, ge=1, le=50),
        keyword: str = Header("", alias="X-Feedback-Search", max_length=1200),
        ctx=Depends(auth),
    ):
        from urllib.parse import unquote

        db, uid, admin = ctx
        check(admin or not (all or pending or failed or priority), "无管理权限", 403)
        args = {
            "uid": uid,
            "admin": admin,
            "q": unquote(keyword).strip()[:120],
            "hours": hours,
        }
        w = [
            "true" if all or pending else "f.owner_id=:uid",
            "strpos(lower(f.title||' '||f.description||' '||f.id),lower(:q))>0",
            "f.updated_at<=now()-:hours*interval '1 hour'",
        ]
        if pending:
            w.append(TODO)
        if failed:
            w.append("(j.error is not null or j.phase='check')")
        for k, v in {
            "status": status,
            "module": module,
            "category": category,
            "priority": priority,
        }.items():
            if v:
                w.append(f"f.{k}=:{k}")
                args[k] = v
        base = JOIN + " where " + " and ".join(w)
        order = " asc" if oldest else " desc"
        return {
            "total": sql(db, "select count(*)" + base, **args).scalar(),
            "items": sql(
                db,
                "select "
                + FIELDS
                + (",f.priority" if admin else "")
                + base
                + " order by f.updated_at"
                + order
                + ",f.id"
                + order
                + " limit :limit offset :offset",
                **args,
                limit=limit,
                offset=offset,
            )
            .mappings()
            .all(),
        }

    @r.get("/feedback/{id}")
    def detail(id: int, ctx=Depends(auth)):
        db, uid, admin = ctx
        fetch(ctx, id)
        fields = (
            FIELDS + ",f.description,f.steps,f.expected,f.page_type,"
            "(j.issue_id is null and j.due is not null) as watch"
        )
        if admin:
            fields += ",f.priority,f.version,f.draft,f.marker,f.merged_into,j.phase,j.error,j.number,j.marker as code,j.due"
        f = dict(
            sql(
                db,
                "select " + fields + JOIN + "where f.id=:id",
                id=id,
                uid=uid,
                admin=admin,
            )
            .mappings()
            .one()
        )
        if admin:
            f.update(
                enabled=enabled(),
                restricted=bool(private(f)),
                repo=NAME,
                preview=None,
            )
            if f["draft"] and not f["restricted"]:
                try:
                    f["preview"] = public(f["draft"], f["marker"])
                except (HTTPException, ValidationError):
                    # Historical drafts may no longer pass the current checks.
                    f["preview_invalid"] = True
        f["events"] = (
            sql(
                db,
                "select id,kind,message,before_status,after_status,created_at,internal from feedback_events where fid=:id and (:admin or not internal) order by id",
                id=id,
                admin=admin,
            )
            .mappings()
            .all()
        )
        return f

    def agent_auth(
        db=Depends(api.db_session),
        authorization: str | None = Header(None),
        agent_key: str | None = Header(None, alias="X-Feedback-Agent-Key"),
    ):
        configured = os.getenv("FEEDBACK_AGENT_KEY", "")
        if configured and agent_key and hmac.compare_digest(agent_key, configured):
            return db
        if hasattr(api, "authenticate_api_key"):
            try:
                _, key = api.authenticate_api_key(db, authorization)
            except HTTPException:
                key = None
            if key and (key.purpose in {"feedback-agent", "service"} or "feedback:agent" in key.scopes):
                return db
        raise HTTPException(403, "仅受控智能体可更新反馈 Issue 状态")

    def agent_fetch(db, id: int, lock: bool = False):
        f = sql(
            db,
            "select * from feedback where id=:id" + (" for update" if lock else ""),
            id=id,
        ).mappings().first()
        check(f, "反馈不存在", 404)
        return f

    @r.post("/feedback/{id}/github")
    def bind_issue(id: int, body: IssueBinding, db=Depends(agent_auth)):
        validate_issue_binding(body)
        f = agent_fetch(db, id, True)
        current_number = f.get("github_issue_number")
        if current_number is None and f.get("job_id"):
            current_number = sql(
                db, "select number from feedback_github_jobs where id=:id", id=f["job_id"]
            ).scalar()
        if current_number is not None:
            check(current_number == body.github_issue_number, "反馈已绑定其他 GitHub Issue", 409)
        sql(
            db,
            """update feedback set github_repo=:repo,github_issue_number=:number,
               github_issue_url=:url,github_state=:state,last_synced_at=now(),updated_at=now()
               where id=:id""",
            repo=body.github_repo,
            number=body.github_issue_number,
            url=body.github_issue_url,
            state=body.github_state,
            id=id,
        )
        db.commit()
        return {
            "id": id,
            "github_repo": body.github_repo,
            "github_issue_number": body.github_issue_number,
            "github_issue_url": body.github_issue_url,
            "github_state": body.github_state,
        }

    @r.patch("/feedback/{id}/agent-state")
    def update_agent_state(id: int, body: AgentState, db=Depends(agent_auth)):
        changes = body.model_dump(exclude_unset=True)
        check(changes, "至少提供一个状态字段", 422)
        f = agent_fetch(db, id, True)
        if "github_state" in changes:
            check(f.get("github_issue_number") is not None, "反馈尚未绑定 GitHub Issue", 409)
        if "stage" in changes:
            agent_stage_change(f.get("stage") or "discussion", changes["stage"])
        if "resolution" in changes:
            check(changes["resolution"] in RESOLUTIONS, "解决状态无效", 422)
        assignments = []
        params = {"id": id}
        for key, value in changes.items():
            assignments.append(f"{key}=:{key}")
            params[key] = value
        assignments.extend(["last_synced_at=now()", "updated_at=now()"])
        sql(db, "update feedback set " + ",".join(assignments) + " where id=:id", **params)
        db.commit()
        return dict(sql(db, "select id,github_state,stage,resolution,resolution_summary,last_synced_at from feedback where id=:id", id=id).mappings().one())

    @r.post("/feedback/{id}/read")
    def read(id: int, body: Cursor, ctx=Depends(auth)):
        db, uid, admin = ctx
        fetch(ctx, id)
        sql(
            db,
            """insert into feedback_reads select :id,:uid,id from feedback_events where fid=:id and id=:cur and (:admin or not internal)
 on conflict(fid,reader) do update set cursor_id=greatest(feedback_reads.cursor_id,excluded.cursor_id)""",
            id=id,
            uid=uid,
            admin=admin,
            cur=body.cursor,
        )
        db.commit()

    @r.post("/feedback/{id}/replies")
    def reply(id: int, body: Reply, ctx=Depends(auth)):
        db, uid, _ = ctx
        f = fetch(ctx, id, True)
        check(f["owner_id"] == uid, "请使用管理员回复", 403)
        if (
            not sql(
                db,
                "select id from feedback_events where fid=:id and actor=:uid and nonce=:nonce",
                id=id,
                uid=uid,
                nonce=body.nonce,
            )
            .mappings()
            .first()
        ):
            event(
                db,
                f,
                uid,
                "用户补充",
                body.message,
                "待处理" if f["status"] == "待补充" else None,
                nonce=body.nonce,
            )
            sql(
                db,
                "update feedback set review=true where id=:id and status!='已合并'",
                id=id,
            )
            db.commit()

    @r.post("/admin/feedback/{id}/actions")
    def act(id: int, b: Action, ctx=Depends(manager)):
        db, uid, _ = ctx
        k = b.kind
        m = b.message
        t = b.target
        if k == "合并":
            sql(db, "select pg_advisory_xact_lock(1506950902)")
        f = fetch(ctx, id, True)
        check(f["version"] == b.version)
        s = f["status"]
        job = f["job_id"]
        active = s in ("待处理", "处理中", "待补充", "已采纳")
        if k in ("备注", "回复", "要求补充", "解决", "不采纳"):
            check(m, "请填写说明", 422)
        if k in ("保存", "批准", "关联"):
            check(
                sql(db, "select id from users where id=:uid and role='admin' "
                    "and is_active and not must_change_passphrase for share", uid=uid).scalar(),
                "仅启用的平台管理员可操作", 403,
            )
            check(
                not private(f) and active and not job and s != "待补充",
                "此反馈仅可站内处理或已有任务",
            )
        if k == "保存":
            check(b.draft, "请填写公开稿", 422)
            public(b.draft, f["marker"])
            sql(
                db,
                "update feedback set draft=cast(:d as jsonb) where id=:id",
                id=id,
                d=b.draft.model_dump_json(),
            )
            event(db, f, uid, k, "公开稿已保存", internal=True)
        elif k in ("批准", "关联"):
            check(enabled(), "GitHub 外发已暂停", 503)
            if k == "批准":
                check(not t and not m, "批准时只能提交当前公开预览", 422)
                check(f["draft"] and b.draft and b.draft.model_dump() == f["draft"],
                      "公开稿已变化，请刷新并重新预览")
                snapshot = public(f["draft"], f["marker"])
                a = event(db, f, uid, "批准", "已批准，正在创建 Issue", "已采纳")
                j = sql(
                    db,
                    """insert into feedback_github_jobs(repo,source,approval,approver,snapshot,draft_version,marker,phase)
 values(:repo,:id,:a,:uid,cast(:snap as jsonb),:v,:marker,'create') returning id""",
                    repo=REPO,
                    id=id,
                    a=a,
                    uid=uid,
                    snap=json.dumps(snapshot),
                    v=b.version,
                    marker=f["marker"],
                ).scalar()
            else:
                check(t, "请填写 Issue 编号", 422)
                j = sql(
                    db,
                    """insert into feedback_github_jobs(repo,approver,number,phase) values(:repo,:uid,:n,'poll') on conflict(repo,number) do update set due=coalesce(feedback_github_jobs.due,now()) returning id""",
                    repo=REPO,
                    uid=uid,
                    n=t,
                ).scalar()
                event(db, f, uid, k, "关联 GitHub Issue，等待核验", "已采纳")
                event(db, f, uid, "关联编号", str(t), "已采纳", internal=True)
            sql(
                db,
                "update feedback set job_id=:j,review=merged_into is null and coalesce((select remote='closed' from feedback_github_jobs where id=:j),false) where id=:id or merged_into=:id",
                j=j,
                id=id,
            )
            # Delivered only on commit. The durable job remains authoritative.
            sql(db, "select pg_notify('feedback_jobs', cast(:j as text))", j=j)
        elif k in ("核对", "撤销"):
            check(job and not f["merged_into"])
            row = (
                sql(
                    db,
                    "select * from feedback_github_jobs where id=:j for update",
                    j=job,
                )
                .mappings()
                .one()
            )
            check(not row["lease"], "任务执行中，请稍后刷新")
            if k == "撤销":
                check(not row["issue_id"] and row["phase"] in ("create", "poll"))
                sql(
                    db,
                    "update feedback set job_id=null where job_id=:j and (id=:id or merged_into=:id)",
                    j=job,
                    id=id,
                )
                sql(
                    db,
                    "delete from feedback_github_jobs where id=:j and not exists(select from feedback where job_id=:j)",
                    j=job,
                )
            else:
                check(enabled(), "同步已暂停", 503)
                sql(
                    db,
                    "update feedback_github_jobs set due=case when error is null then now() else coalesce(due,now()) end,attempts=0 where id=:j",
                    j=job,
                )
                sql(db, "select pg_notify('feedback_jobs', cast(:j as text))", j=job)
            event(db, f, uid, k, "任务" + k, internal=k != "撤销")
        elif k == "优先级":
            check(m in ("低", "普通", "高", "紧急"), "优先级无效", 422)
            sql(db, "update feedback set priority=:m where id=:id", id=id, m=m)
            event(db, f, uid, k, f["priority"] + " → " + m, internal=True)
        elif k in ("备注", "回复"):
            event(
                db,
                f,
                uid,
                "内部备注" if k == "备注" else "管理员回复",
                m,
                internal=k == "备注",
            )
        else:
            check((active or f["review"]) and s != "已合并")
            new = {
                "受理": "处理中",
                "要求补充": "待补充",
                "解决": "已解决",
                "不采纳": "不采纳",
                "合并": "已合并",
            }[k]
            if job:
                check(
                    sql(
                        db,
                        "select issue_id from feedback_github_jobs where id=:j",
                        j=job,
                    ).scalar(),
                    "请先核对或撤销未完成的任务",
                )
            if k == "合并":
                main = fetch(ctx, t, True)
                check(bool(private(main)) == bool(private(f)), "仅限站内的反馈不能与可公开反馈合并")
                check(
                    t != id
                    and not main["merged_into"]
                    and (not job or job == main["job_id"])
                    and not sql(
                        db, "select id from feedback where merged_into=:id", id=id
                    )
                    .mappings()
                    .first(),
                    "请选择独立主反馈，已关联时须为同一 Issue",
                )
                sql(
                    db,
                    "update feedback set merged_into=:t,job_id=:j where id=:id",
                    id=id,
                    t=t,
                    j=main["job_id"],
                )
                event(db, f, uid, "合并目标", str(t), internal=True)
            if k in ("解决", "不采纳"):
                for child in sql(
                    db, "select * from feedback where merged_into=:id for update", id=id
                ).mappings():
                    event(
                        db,
                        child,
                        uid,
                        "合并处理结果",
                        "相关需求已解决"
                        if k == "解决"
                        else "相关需求未采纳，请联系管理员了解详情",
                    )
            event(db, f, uid, k, m, new)
            sql(db, "update feedback set review=false where id=:id", id=id)
        db.commit()
        if k == "批准":
            print("feedback", j, "create", "approved", time.time_ns(), flush=True)
        return {"id": id}

    return r

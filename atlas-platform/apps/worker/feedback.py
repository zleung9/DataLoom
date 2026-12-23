"""Single repository GitHub App. Never replay an ambiguous POST."""

import base64
import json
import os
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding

from apps.api.modules.feedback import NAME, REPO, enabled, event, public, sql


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


class Failure(Exception):
    def __init__(self, msg, delay=0, rejected=False):
        self.msg, self.delay, self.rejected = msg, delay, rejected


def encode(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=")


def jwt():
    now = int(time.time())
    claims = {"iat": now - 60, "exp": now + 480, "iss": os.environ["GITHUB_APP_ID"]}
    key = serialization.load_pem_private_key(
        Path(os.environ["GITHUB_APP_KEY"]).read_bytes(), None
    )
    data = (
        encode(b'{"alg":"RS256","typ":"JWT"}')
        + b"."
        + encode(json.dumps(claims).encode())
    )
    return (
        data + b"." + encode(key.sign(data, padding.PKCS1v15(), hashes.SHA256()))
    ).decode()


class GitHub:
    until = 0
    root = "/repos/" + NAME

    def call(self, path, data=None, etag=None):
        headers = {
            "Authorization": "Bearer " + self.token,
            "Content-Type": "application/json",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2026-03-10",
            "User-Agent": "DataLoom-feedback",
        }
        if etag:
            headers["If-None-Match"] = etag
        req = Request(
            "https://api.github.com" + path,
            None if data is None else json.dumps(data).encode(),
            headers,
        )
        try:
            with build_opener(NoRedirect).open(req, timeout=15) as res:
                return json.load(res), res.headers.get("ETag")
        except HTTPError as e:
            if e.code == 304 and etag:
                return None, etag
            if e.code == 401:
                self.until = 0
            if (
                e.code == 429
                or e.code == 403
                and (
                    e.headers.get("Retry-After")
                    or e.headers.get("X-RateLimit-Remaining") == "0"
                )
            ):
                delay = max(
                    60,
                    int(e.headers.get("Retry-After", 0)),
                    int(e.headers.get("X-RateLimit-Reset", 0)) - int(time.time()) + 2,
                )
                raise Failure("达到 GitHub 限流，请等待恢复", delay, True)
            msg = {
                401: "检查 App 私钥与安装授权",
                403: "检查 Issues 读写权限或限流",
                404: "检查仓库安装范围或 Issue 编号",
                410: "请启用 Issues",
                422: "检查公开稿或创建频率",
            }.get(e.code, "检查仓库地址或 GitHub 服务")
            raise Failure(
                msg, 60 if e.code >= 500 else 0, e.code in (401, 403, 404, 410, 422)
            )

    def prepare(self):
        if os.getenv("GITHUB_REPOSITORY") != NAME:
            raise Failure("目标仓库配置不符")
        if self.until < time.time():
            self.token = jwt()
            install = int(os.environ["GITHUB_INSTALLATION_ID"])
            info = self.call(self.root + "/installation")[0]
            if (
                info["id"] != install
                or info["repository_selection"] != "selected"
                or info["permissions"]["issues"] != "write"
            ):
                raise Failure("请检查 App 安装与权限")
            self.token = self.call(
                f"/app/installations/{install}/access_tokens",
                {"repository_ids": [REPO], "permissions": {"issues": "write"}},
            )[0]["token"]
            self.until = time.time() + 3000
        repo = self.call(self.root)[0]
        if (
            repo["id"] != REPO
            or repo["full_name"] != NAME
            or repo["private"]
            or not repo["has_issues"]
            or repo["archived"]
        ):
            raise Failure("请核对公开仓库及 Issues 设置")

    def run(self, j):
        path = self.root + "/issues"
        if j["phase"] == "create":
            return self.call(path, j["snapshot"])
        if j["phase"] == "poll":
            return self.call(path + "/" + str(j["number"]), etag=j["etag"])
        found = {}
        for page in range(1, 31):
            rows = self.call(
                path
                + f"?state=all&sort=created&direction=desc&per_page=100&page={page}"
            )[0]
            for row in rows:
                if "pull_request" not in row and f"<!-- dataloom:{j['marker']} -->" in (
                    row.get("body") or ""
                ):
                    found[row["id"]] = row
            if len(rows) < 100:
                if len(found) == 1:
                    return next(iter(found.values())), None
                break
            time.sleep(1)
        raise Failure("未找到唯一关联码，请人工核对后重新检查，禁止重发")


def once(session, gh):
    if not enabled():
        return 10
    with session.begin() as db:
        row = (
            sql(
                db,
                """with pick as (select id from feedback_github_jobs where due<=now() and (lease_until is null or lease_until<now()) order by due limit 1 for update skip locked)
 update feedback_github_jobs set lease=gen_random_uuid(),lease_until=now()+interval '3 minutes',phase=case when phase='sending' then 'check' else phase end where id in (select id from pick) returning *""",
            )
            .mappings()
            .first()
        )
        if not row:
            return 5
        j = dict(row)
        args = {"j": j["id"], "lease": j["lease"]}
        phase = j["phase"]
    sending = False
    try:
        if j["repo"] != REPO:
            raise Failure("仓库 ID 不符")
        gh.prepare()
        if phase == "create":
            with session.begin() as db:
                f = (
                    sql(
                        db,
                        """select f.* from feedback f join feedback_github_jobs j on j.id=f.job_id join feedback_events e on e.id=j.approval and e.fid=f.id
    where j.id=:j and j.lease=:lease and j.lease_until>now() and f.id=j.source and f.status='已采纳' and j.marker=f.marker and exists(select 1 from users u where u.id=j.approver and u.is_active and not u.must_change_passphrase and u.role='admin') and e.actor=j.approver and e.kind='批准' and j.phase='create' for update of j""",
                        **args,
                    )
                    .mappings()
                    .first()
                )
                if (
                    not enabled()
                    or not f
                    or public(f["draft"], j["marker"]) != j["snapshot"]
                ):
                    raise Failure("审批记录已变化，请复核")
                sql(
                    db,
                    "update feedback_github_jobs set phase='sending' where id=:j",
                    **args,
                )
            sending = True
        result, etag = gh.run(j)
        if result is not None:
            n = result["number"]
            url = f"https://github.com/{NAME}/issues/{n}"
            if (
                "pull_request" in result
                or result["html_url"] != url
                or result["state"] not in ("open", "closed")
                or j["number"] not in (None, n)
                or j["issue_id"] not in (None, result["id"])
            ):
                raise Failure("请核对 Issue 编号、类型及仓库")
    except Exception as exc:
        err = exc if isinstance(exc, Failure) else Failure("请检查网络与 App 配置", 60)
        if sending and not err.rejected:
            phase = "check"
            err = Failure("发送结果未知，将按关联码核对", 60)
        delay = (
            max(err.delay, 60 * 2 ** min(j["attempts"], 5))
            if err.delay and j["attempts"] < 4
            else None
        )
        with session.begin() as db:
            sql(
                db,
                """update feedback_github_jobs set phase=:p,lease=null,lease_until=null,error=:msg,attempts=attempts+1,due=now()+cast(:delay as integer)*interval '1 second' where id=:j and lease=:lease""",
                **args,
                p=phase,
                msg=err.msg,
                delay=delay,
            )
        return max(2, err.delay if "限流" in err.msg else 2)
    with session.begin() as db:
        if not sql(
            db,
            "select id from feedback_github_jobs where id=:j and lease=:lease for update",
            **args,
        ).first():
            return 2
        if result is not None:
            state = result["state"]
            reason = result.get("state_reason")
            if reason not in ("completed", "not_planned", "reopened", "duplicate"):
                reason = None
            # A manual link can race with a successful POST. Consolidate into one poller.
            other = sql(
                db,
                "select id from feedback_github_jobs where repo=:r and number=:n and id<>:j for update",
                r=REPO,
                n=n,
                **args,
            ).scalar()
            if other:
                sql(
                    db,
                    "update feedback set job_id=:j where job_id=:old",
                    old=other,
                    **args,
                )
                sql(db, "delete from feedback_github_jobs where id=:old", old=other)
            sql(
                db,
                "update feedback_github_jobs set number=:n,issue_id=:i,url=:url,remote=:s,reason=:r,etag=:etag where id=:j",
                **args,
                n=n,
                i=result["id"],
                url=url,
                s=state,
                r=reason,
                etag=etag,
            )
            if (state, reason) != (j["remote"], j["reason"]):
                msg = (
                    "GitHub 已关闭，待管理员确认"
                    if state == "closed"
                    else (
                        "GitHub 已重新打开，请复核"
                        if j["remote"]
                        else "已关联 GitHub Issue"
                    )
                )
                for f in (
                    sql(
                        db,
                        "select * from feedback where job_id=:j order by id for update",
                        **args,
                    )
                    .mappings()
                    .all()
                ):
                    event(db, f, None, "GitHub", msg)
                    if (state == "closed" or j["remote"]) and not f["merged_into"]:
                        sql(
                            db,
                            "update feedback set review=true where id=:id",
                            id=f["id"],
                        )
        sql(
            db,
            """update feedback_github_jobs set phase='poll',synced_at=now(),due=now()+interval '7 minutes',attempts=0,error=null,lease=null,lease_until=null where id=:j""",
            **args,
        )
    return 2


def loop(session):
    gh = GitHub()
    while True:
        try:
            time.sleep(once(session, gh))
        except Exception as e:
            print("feedback", type(e).__name__, flush=True)
            time.sleep(15)

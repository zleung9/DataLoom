"""Single repository GitHub App. Never replay an ambiguous POST."""

import base64
import json
import os
import re
import threading
import time
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding

from apps.api.modules.feedback import NAME, REPO, enabled, event, private, public, sql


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


def rate_delay(headers):
    now = time.time()
    after = headers.get("Retry-After", "0")
    try:
        delay = int(after)
    except ValueError:
        try:
            delay = int(parsedate_to_datetime(after).timestamp() - now) + 1
        except (TypeError, ValueError, OverflowError):
            delay = 60
    reset = headers.get("X-RateLimit-Reset", "0")
    return max(60, delay, int(reset) - int(now) + 2 if reset.isdigit() else 0)


class Throttle:
    """One shared limit for the worker's request lanes, including token requests."""

    def __init__(self):
        self.lock = threading.Lock()
        self.resume = 0
        self.next_write = 0

    def defer(self, delay):
        with self.lock:
            self.resume = max(self.resume, time.monotonic() + delay)

    def check(self, write=False):
        with self.lock:
            now = time.monotonic()
            if self.resume > now:
                raise Failure(
                    "达到 GitHub 限流，请等待恢复", int(self.resume - now) + 1, True
                )
            if write:
                # GitHub recommends spacing mutating requests by at least a second.
                wait = max(0, self.next_write - now)
                self.next_write = now + wait + 1
        if write and wait:
            time.sleep(wait)
            self.check()


class GitHub:
    until = 0
    root = "/repos/" + NAME

    def __init__(self, throttle=None, stop=None):
        self.throttle = throttle or Throttle()
        self.stop = stop
        self.slug = self.bot_id = None

    def call(self, path, data=None, etag=None):
        self.throttle.check()
        if self.stop and (self.stop.is_set() or not enabled()):
            raise Failure("同步已暂停", 60, True)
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
                if res.headers.get("X-RateLimit-Remaining") == "0":
                    self.throttle.defer(rate_delay(res.headers))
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
                delay = rate_delay(e.headers)
                self.throttle.defer(delay)
                raise Failure("达到 GitHub 限流，请等待恢复", delay, True)
            if e.code == 403:
                # Secondary limits may omit both Retry-After and the reset header.
                self.throttle.defer(60)
            msg = {
                401: "检查 App 私钥与安装授权",
                403: "检查 Issues 读写权限或限流",
                404: "检查仓库安装范围或 Issue 编号",
                410: "请启用 Issues",
                422: "检查公开稿或创建频率",
            }.get(e.code, "检查仓库地址或 GitHub 服务")
            raise Failure(
                msg,
                60 if e.code >= 500 or e.code in (401, 403, 422) else 0,
                e.code in (401, 403, 404, 410, 422),
            )

    def prepare(self):
        if os.getenv("GITHUB_REPOSITORY") != NAME:
            raise Failure("目标仓库配置不符")
        if self.until < time.time():
            self.token = jwt()
            app_jwt = self.token
            self.app_id = int(os.environ["GITHUB_APP_ID"])
            install = int(os.environ["GITHUB_INSTALLATION_ID"])
            app = self.call("/app")[0]
            info = self.call(self.root + "/installation")[0]
            installations = self.call("/app/installations?per_page=2")[0]
            if (
                min(install, self.app_id) <= 0
                or app.get("id") != self.app_id
                or not re.fullmatch(r"[a-zA-Z0-9-]+", app.get("slug") or "")
                or info.get("app_slug") != app["slug"]
                or len(installations) != 1
                or installations[0].get("id") != install
                or installations[0].get("app_id") != self.app_id
                or info.get("app_id") != self.app_id
                or info.get("id") != install
                or info.get("suspended_at") is not None
                or info.get("repository_selection") != "selected"
                or info.get("permissions") != {"issues": "write", "metadata": "read"}
            ):
                raise Failure("请检查 App 安装与权限")
            self.slug, self.bot_id = app["slug"], None
            # Restrict the probe to read access, but don't filter out extra repositories.
            endpoint = f"/app/installations/{install}/access_tokens"
            self.token = self.call(endpoint, {"permissions": {"issues": "read"}})[0][
                "token"
            ]
            scope = self.call("/installation/repositories?per_page=2")[0]
            repos = scope.get("repositories", [])
            if (
                scope.get("total_count") != 1
                or len(repos) != 1
                or repos[0].get("id") != REPO
                or repos[0].get("full_name") != NAME
            ):
                raise Failure("请将反馈 App 仅安装到目标仓库")
            self.token = app_jwt
            grant = self.call(
                endpoint,
                {"repository_ids": [REPO], "permissions": {"issues": "write"}},
            )[0]
            # Metadata is implicit on an installation token. No other grants are valid.
            if grant.get("permissions") not in (
                info["permissions"],
                {"issues": "write"},
            ):
                raise Failure("安装令牌权限不符")
            self.token = grant["token"]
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

    def trusted_source(self, row):
        app = row.get("performed_via_github_app")
        if app is not None:
            return (
                isinstance(app, dict)
                and type(app.get("id")) is int
                and app["id"] == self.app_id
            )
        # Only resolve the slug authenticated by the App JWT, never a login supplied
        # by issue content. An explicit app mismatch above cannot use this fallback.
        author = row.get("user") or {}
        if (
            not self.slug
            or author.get("type") != "Bot"
            or type(author.get("id")) is not int
        ):
            return False
        if self.bot_id is None:
            try:
                bot = self.call(f"/users/{self.slug}%5Bbot%5D")[0]
            except Failure as exc:
                # A rejected verification GET is NOT a rejected issue POST.
                raise Failure(
                    "暂无法核验机器人身份，请核对，禁止重发", exc.delay
                ) from None
            if (
                bot.get("type") != "Bot"
                or bot.get("login") != f"{self.slug}[bot]"
                or type(bot.get("id")) is not int
                or bot["id"] <= 0
            ):
                return False
            self.bot_id = bot["id"]
        return author["id"] == self.bot_id

    def verify_match(self, j, row):
        if (
            row.get("html_url")
            != f"https://github.com/{NAME}/issues/{row.get('number')}"
            or row.get("title") != j["snapshot"]["title"]
            or row.get("body") != j["snapshot"]["body"]
            or not self.trusted_source(row)
        ):
            raise Failure("关联码匹配但来源、仓库或公开稿不符，请人工核对，禁止重发")

    def run(self, j):
        path = self.root + "/issues"
        if j["phase"] == "create":
            result, etag = self.call(path, j["snapshot"])
            self.verify_match(j, result)
            return result, etag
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
                    self.verify_match(j, row)
                    found[row["id"]] = row
            if len(rows) < 100:
                if len(found) == 1:
                    return next(iter(found.values())), None
                break
            if page == 30:
                raise Failure("已达到核对上限，请人工核对，禁止重发")
            if getattr(self, "stop", None):
                if self.stop.wait(1):
                    raise Failure("核对已暂停", 60)
            else:
                time.sleep(1)
        raise Failure("未找到唯一关联码，请人工核对后重新检查，禁止重发")


def timing(j, stage):
    print("feedback", j["id"], j["phase"], stage, time.time_ns(), flush=True)


def once(session, gh, create_only=None):
    stop = getattr(gh, "stop", None)
    if not enabled() or (stop and stop.is_set()):
        return 10
    with session.begin() as db:
        row = (
            sql(
                db,
                """with pick as (
                    select id from feedback_github_jobs where due<=now()
                    and (lease_until is null or lease_until<now())
                    and (:all_jobs or (phase='create')=:create_only)
                    order by (phase='create') desc,due,id limit 1 for update skip locked)
                update feedback_github_jobs set lease=gen_random_uuid(),
                    lease_until=now()+interval '3 minutes',
                    phase=case when phase='sending' then 'check' else phase end
                where id in (select id from pick) returning *""",
                all_jobs=create_only is None,
                create_only=bool(create_only),
            )
            .mappings()
            .first()
        )
        if not row:
            return 5
        j = dict(row)
        args = {"j": j["id"], "lease": j["lease"]}
        phase = j["phase"]
    timing(j, "claimed")
    sending = False
    try:
        if j["repo"] != REPO:
            raise Failure("仓库 ID 不符")
        if phase == "check" and (not j["marker"] or not j["snapshot"]):
            raise Failure("缺少冻结稿或关联码，请人工核对，禁止重发")
        gh.prepare()
        if phase == "create":
            if getattr(gh, "throttle", None):
                # Do any pacing before the final approval check and durable transition.
                gh.throttle.check(write=True)
            with session.begin() as db:
                f = (
                    sql(
                        db,
                        """select f.*,j.snapshot as frozen from feedback f
                        join feedback_github_jobs j on j.id=f.job_id
                        join feedback_events e on e.id=j.approval and e.fid=f.id
                        join users u on u.id=j.approver
                        where j.id=:j and j.lease=:lease and j.lease_until>clock_timestamp()
                        and j.repo=:repo and j.phase='create' and j.marker=f.marker
                        and j.number is null and j.issue_id is null
                        and f.id=j.source and f.status='已采纳' and f.merged_into is null
                        and u.is_active and not u.must_change_passphrase and u.role='admin'
                        and e.actor=j.approver and e.kind='批准' and e.after_status='已采纳'
                        and j.draft_version < f.version and j.draft_version = (
                            select 1+count(*) from feedback_events where fid=f.id and id<e.id)
                        for update of j,f for share of u,e""",
                        repo=REPO,
                        **args,
                    )
                    .mappings()
                    .first()
                )
                if (
                    not enabled()
                    or (stop and stop.is_set())
                    or not f
                    or private(f)
                    or f["frozen"] != j["snapshot"]
                    or public(f["draft"], j["marker"]) != j["snapshot"]
                ):
                    raise Failure("审批记录已变化，请复核")
                if not sql(
                    db,
                    """update feedback_github_jobs set phase='sending',lease_until=now()+interval '3 minutes'
                       where id=:j and lease=:lease and lease_until>clock_timestamp() returning id""",
                    **args,
                ).first():
                    raise Failure("租约已失效，请复核")
            sending = True
        try:
            result, etag = gh.run(j)
        finally:
            timing(j, "request_finished")
        if result is None and (phase != "poll" or not j["etag"] or not j["issue_id"]):
            raise Failure("缺少有效的 Issue 响应")
        if result is not None:
            n = result["number"]
            url = f"https://github.com/{NAME}/issues/{n}"
            if (
                "pull_request" in result
                or type(n) is not int
                or n <= 0
                or type(result["id"]) is not int
                or result["id"] <= 0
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
        if sending and phase == "check":
            delay = (
                60  # Always reconcile even if the last allowed attempt was ambiguous.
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
        timing(j, "failure_saved")
        return 0
    with session.begin() as db:
        if not sql(
            db,
            "select id from feedback_github_jobs where id=:j and lease=:lease and lease_until>clock_timestamp() for update",
            **args,
        ).first():
            return 0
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
            if state != j["remote"]:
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
    timing(j, "saved")
    return 0


def listen(engine, stop, wake):
    # Detached psycopg connection: never return a LISTEN session to the SQL pool.
    while not stop.is_set():
        try:
            raw = engine.raw_connection()
            try:
                conn = raw.driver_connection
                raw.detach()
                conn.autocommit = True
                conn.execute("LISTEN feedback_jobs")
                wake()  # The registration is committed. Cover startup and reconnect gaps.
                while not stop.is_set():
                    for _ in conn.notifies(timeout=0.5, stop_after=1):
                        wake()  # Payload is never used to authorize or select a job.
            finally:
                raw.close()
        except Exception as exc:
            print("feedback listen", type(exc).__name__, flush=True)
            stop.wait(2)


def loop(session, stop=None):
    stop = stop or threading.Event()
    if not enabled():
        return
    throttle = Throttle()
    signals = [threading.Event(), threading.Event()]

    def wake():
        for signal in signals:
            signal.set()

    def drain(create_only, signal):
        gh = GitHub(throttle, stop)
        while not stop.is_set():
            signal.clear()
            try:
                throttle.check()
                if once(session, gh, create_only):
                    signal.wait(0.6 if create_only else 5)
            except Failure as exc:
                stop.wait(max(1, exc.delay))
            except Exception as exc:
                print("feedback queue", type(exc).__name__, flush=True)
                stop.wait(2)

    # A slow scan or conditional GET can't occupy the create lane or the ZIP worker.
    lanes = [
        threading.Thread(target=drain, args=(flag, signal))
        for flag, signal in zip((True, False), signals)
    ]
    for lane in lanes:
        lane.start()
    try:
        listen(session.kw["bind"], stop, wake)
    finally:
        stop.set()
        wake()
        for lane in lanes:
            lane.join()


def preflight():
    from sqlalchemy import create_engine

    if enabled():
        raise Failure("请先暂停反馈同步")
    engine = create_engine(os.environ["DATABASE_URL"])
    try:
        with engine.connect() as db:
            counts = dict(
                sql(
                    db, "select phase,count(*) from feedback_github_jobs group by phase"
                ).all()
            )
    finally:
        engine.dispose()
    print("feedback queue", counts, flush=True)
    GitHub().prepare()
    print("已核验反馈 App、安装范围、仓库和权限，未发送 Issue")
    if set(counts) - {"poll"}:
        print("启用前须人工复核存量任务")
        return 2
    return 0


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("--preflight", action="store_true", required=True)
    parser.parse_args()
    try:
        raise SystemExit(preflight())
    except Exception as exc:
        print(
            exc.msg if isinstance(exc, Failure) else "请检查反馈数据库、网络及 App 配置"
        )
        raise SystemExit(1) from None

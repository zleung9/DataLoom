"""Local disposable PostgreSQL + real Chromium + in-memory GitHub transport.

Run from atlas-platform with project dependencies and playwright installed:
python scripts/check_feedback060.py --port <isolated PG port> --out <new directory>
Use --baseline from the archived platform directory for one pre-change sample.
Use --miss-notify on a candidate to route approval notifications to an unused
channel. Worker scheduling and database polling are left untouched.
The output directory and fresh perf_* database are retained for inspection.
"""

import argparse
import json
import math
import os
import secrets
import socket
import sys
import threading
import time
import uuid
from pathlib import Path

import httpx
import psycopg
import uvicorn
from playwright.sync_api import TimeoutError as BrowserTimeout
from playwright.sync_api import sync_playwright
from sqlalchemy import event


def setup(args):
    if not 1024 <= args.port <= 65535 or args.port == 5432 or args.samples < 1:
        raise ValueError(
            "Use a dedicated local PostgreSQL port and positive sample count"
        )
    args.out.mkdir(parents=True)
    for key in list(os.environ):
        if key.startswith(("GITHUB_", "PG", "POLYMER_", "FEEDBACK_")):
            del os.environ[key]
    name = "perf_" + secrets.token_hex(6)
    server = f"postgres@127.0.0.1:{args.port}"
    with psycopg.connect(f"postgresql://{server}/postgres", autocommit=True) as pg:
        pg.execute("create database " + name)
        print("Disposable database:", name, flush=True)
    os.environ.update(
        DATABASE_URL=f"postgresql+psycopg://{server}/{name}",
        ATLAS_STORAGE_ROOT=str(args.out / "storage"),
        FEEDBACK_GITHUB="1",
    )
    sys.path.insert(0, str(Path.cwd()))
    import apps.api.main as app
    import apps.worker.feedback as worker

    with app.engine.begin() as db:
        db.exec_driver_sql(Path("migrations/010_feedback.sql").read_text())
        db.exec_driver_sql(Path("migrations/017_feedback_issue_snapshot.sql").read_text())
    return app, worker


class Remote:
    """No external transport. Exercise the actual Worker loop and GitHub.run."""

    def __init__(self):
        self.rows = []
        self.clock = {}
        self.delay = 0.2
        self.mode = "ok"
        self.gets = 0

    def install(self, worker):
        def prepare(gh):
            gh.app_id = 10

        worker.GitHub.prepare = prepare
        worker.GitHub.call = self.call
        worker.build_opener = None

    def call(self, path, data=None, etag=None):
        if data is None:
            self.gets += 1
            if "?" in path:
                start = (int(path.rsplit("=", 1)[1]) - 1) * 100
                return self.rows[::-1][start : start + 100], None
            return self.rows[int(path.split("/")[-1]) - 1], None
        assert path == "/repos/zleung9/DataLoom/issues" and set(data) == {
            "title",
            "body",
        }
        assert "PRIVATE" not in str(data)
        n = len(self.rows) + 1
        row = dict(
            id=n,
            number=n,
            html_url=f"https://github.com/zleung9/DataLoom/issues/{n}",
            state="open",
            performed_via_github_app={"id": 10},
            **data,
        )
        self.rows.append(row)
        time.sleep(self.delay)
        self.clock["response"] = time.monotonic()
        if self.mode == "lost":
            raise TimeoutError()
        return row, None

    def instrument(self, app):
        # One approval at a time. Bracket COMMIT in the same process using
        # monotonic time. The pre-commit edge gives a conservative upper bound.
        local = threading.local()

        @event.listens_for(app.engine, "after_cursor_execute")
        def observe(conn, cursor, statement, params, context, many):
            text = " ".join(statement.lower().split())
            if "feedback_github_jobs" not in text or cursor.rowcount != 1:
                return
            if "insert into feedback_github_jobs" in text and "snapshot" in text:
                local.action = "approve"
            elif "update feedback_github_jobs" in text and "gen_random_uuid()" in text:
                local.action = "claim"
            elif "update feedback_github_jobs" in text and "synced_at" in text:
                local.action = "persist"

        @event.listens_for(app.engine, "commit")
        def commit(conn):
            if getattr(local, "action", None) == "approve":
                self.clock["start"] = time.monotonic()

        @event.listens_for(app.SessionLocal, "after_commit")
        def committed(session):
            if getattr(local, "action", None):
                self.clock[local.action] = time.monotonic()
                local.action = None


class Scenario:
    def __init__(self, args, app, worker, client, browser, base):
        self.args, self.app, self.worker = args, app, worker
        self.remote = Remote()
        self.remote.install(worker)
        self.remote.instrument(app)
        self.missed = 0
        if args.miss_notify:

            @event.listens_for(app.engine, "before_cursor_execute", retval=True)
            def miss(conn, cursor, statement, params, context, many):
                if "pg_notify('feedback_jobs'" in statement and "cast(" in statement:
                    self.missed += 1
                    statement = statement.replace(
                        "pg_notify('feedback_jobs'",
                        "pg_notify('unused_feedback_channel'",
                    )
                return statement, params

        self.client, self.tokens, self.pages = client, {}, {}
        self.requests = []
        for role in ("admin1", "alice", "bobby"):
            user = {
                "username": role,
                "email": role + "@example.invalid",
                "passphrase": secrets.token_urlsafe(24),
            }
            self.api(role, "auth/register", user, 201)
            self.tokens[role] = self.api(role, "auth/login", user)["access_token"]
        with app.engine.begin() as db:
            db.exec_driver_sql("update account_access set approved=true")
        for role, width in [("admin1", 1440), ("alice", 390)]:
            page = browser.new_page(
                viewport={"width": width, "height": 900}, service_workers="block"
            )
            page.route(
                "**/*",
                lambda route: (
                    route.continue_()
                    if route.request.url.startswith(base + "/")
                    else route.abort()
                ),
            )
            page.on(
                "request",
                lambda r: self.requests.append(r.url) if r.method == "GET" else None,
            )
            page.on("dialog", lambda d: d.accept())
            page.set_default_timeout(5000)
            page.add_init_script(
                'sessionStorage.setItem("atlas_token",'
                + json.dumps(self.tokens[role])
                + ")"
            )
            page.goto(base + "/#/feedback")
            self.pages[role] = page
        self.stop = threading.Event()
        params = (app.SessionLocal,) if args.baseline else (app.SessionLocal, self.stop)
        self.thread = threading.Thread(target=worker.loop, args=params, daemon=True)
        self.thread.start()
        time.sleep(0.5)

    def api(self, role, path, body=None, expected=200):
        r = self.client.request(
            "GET" if body is None else "POST",
            path,
            json=body,
            headers={"Authorization": "Bearer " + self.tokens.get(role, "invalid")},
        )
        assert r.status_code == expected, (path, r.status_code, r.text[:120])
        return r.json()

    def get(self, i, role="admin1"):
        return self.api(role, f"feedback/{i}")

    def action(self, i, kind, **kwargs):
        self.api(
            "admin1",
            f"admin/feedback/{i}/actions",
            dict(kind=kind, version=self.get(i)["version"], **kwargs),
        )

    def new(self, role="alice"):
        return self.api(
            role,
            "feedback",
            {
                "title": "PRIVATE " + role,
                "description": "PRIVATE description",
                "nonce": str(uuid.uuid4()),
                "module": "全站",
                "category": "Bug",
            },
        )["id"]

    def preview(self):
        i = self.new()
        self.action(
            i,
            "保存",
            draft={
                "title": "筛选按钮不可见",
                "summary": "窄屏页面按钮换行",
                "criteria": "按钮应可点击",
                "steps": "",
                "expected": "",
            },
        )
        page = self.pages["admin1"]
        page.evaluate('id => location.hash="/feedback/"+id', i)
        page.locator(f'[data-id="{i}"] #fbpreview').wait_for()
        return i

    def screenshot(self, role, label):
        self.pages[role].screenshot(
            path=self.args.out / f"{role}-{label}.png", full_page=True
        )

    def approve(self, i):
        page = self.pages["admin1"]
        with page.expect_response(
            lambda r: r.url.endswith(f"/admin/feedback/{i}/actions")
        ) as res:
            page.locator('#fbpreview button[value="批准"]').click()
        assert res.value.status == 200
        page.locator("#fbpreview").wait_for(state="detached")

    def sample(self, n):
        i = self.preview()
        clock = self.remote.clock = {}
        self.remote.delay = 1.5 if n == 1 else 0.2
        self.approve(i)
        admin, user = self.pages.values()
        if n == 1:
            user.evaluate('id => location.hash="/feedback/"+id', i)
            user.locator(f'[data-id="{i}"]').wait_for()
            for role, page in self.pages.items():
                page.locator('textarea[name="message"]').first.fill("未提交的留言")
                self.screenshot(role, "pending")
        selector = (
            f'[data-id="{i}"] a[href="https://github.com/zleung9/DataLoom/issues/{n}"]'
        )
        if self.args.baseline:
            try:
                admin.locator(selector).first.wait_for(timeout=11000)
            except BrowserTimeout:
                assert self.get(i)["number"] == n
                for role in self.pages:
                    self.screenshot(role, "stale")
                admin.reload()
                admin.locator(selector).first.click(trial=True)
                self.screenshot("admin1", "manual-refresh")
                clock["manual"] = time.monotonic()
                return
        for role, page in self.pages.items():
            if role != "admin1" and n != 1:
                continue
            if n == 1:
                page.locator(selector).first.wait_for(timeout=12000)
                assert page.evaluate("document.activeElement.value") == "未提交的留言"
                self.screenshot(role, "linked")
            page.locator(selector).first.click(trial=True, timeout=12000)
            clock[role] = time.monotonic()
        assert self.get(i)["number"] == n == len(self.remote.rows)
        assert self.get(i)["preview"] == {
            k: self.remote.rows[-1][k] for k in ("title", "body")
        }
        if n == 1:
            self.first = i
            self.first_unread = self.api("alice", "feedback/count")["unread"]
            assert self.first_unread == 1
            for page in self.pages.values():
                assert (
                    page.locator("[data-fb-events]")
                    .get_by_text("已关联 GitHub Issue", exact=True)
                    .count()
                    == 1
                )
                assert page.evaluate(
                    "document.documentElement.scrollWidth <= innerWidth"
                )
            assert not user.locator("[data-fb-job]").count()
            user.evaluate('location.hash="/feedback"')
        assert {
            "start",
            "approve",
            "claim",
            "response",
            "persist",
            "admin1",
        } <= clock.keys(), clock

    def force_due(self, i):
        with self.app.engine.begin() as db:
            job = db.exec_driver_sql(
                "update feedback_github_jobs set due=now() where source=%s and lease is null returning id",
                (int(i),),
            ).scalar_one()
            db.exec_driver_sql("select pg_notify('feedback_jobs', %s)", (str(job),))
        end = time.monotonic() + 8
        while time.monotonic() < end:
            with self.app.engine.connect() as db:
                if db.exec_driver_sql(
                    "select lease is null and due>now() from feedback_github_jobs where id=%s",
                    (job,),
                ).scalar_one():
                    return
            time.sleep(0.05)
        raise TimeoutError("job not processed")

    def shared(self):
        i = self.first
        shared, merged = self.new("bobby"), self.new("bobby")
        self.action(shared, "关联", target=1)
        self.action(merged, "合并", target=int(i))
        self.api("bobby", f"feedback/{i}", expected=404)
        for fid in (shared, merged):
            self.api("alice", f"feedback/{fid}", expected=404)
            detail = self.get(fid, "bobby")
            assert "PRIVATE alice" not in str(detail) and "merged_into" not in detail
            assert detail["url"] == self.get(i, "alice")["url"]
        with self.app.engine.connect() as db:
            assert (
                db.exec_driver_sql(
                    "select count(*) from feedback_github_jobs where number=1"
                ).scalar_one()
                == 1
            )
        report = []
        for state, reason in [("closed", "completed"), ("open", "reopened")]:
            self.remote.rows[0].update(state=state, state_reason=reason)
            before = self.remote.gets
            self.force_due(i)
            counts = []
            for fid in (i, shared, merged):
                detail = self.get(fid)
                assert detail["remote"] == state and detail["review"] == (fid != merged)
                assert detail["status"] == ("已合并" if fid == merged else "已采纳")
                counts.append(len(detail["events"]))
            self.force_due(i)
            assert counts == [
                len(self.get(fid)["events"]) for fid in (i, shared, merged)
            ]
            assert self.remote.gets == before + 2
            report.append(
                {"remote": state, "events": counts, "gets": 2, "shared_jobs": 1}
            )
        (self.args.out / "shared.json").write_text(json.dumps(report, indent=2))

    def lost_response(self):
        page = self.pages["admin1"]
        i = self.preview()
        self.remote.mode = "lost"
        self.remote.delay = 0.3
        before = len(self.remote.rows)
        self.approve(i)
        page.locator("[data-feedback-sync]").filter(has_text="需核对").wait_for(
            timeout=6000
        )
        self.screenshot("admin1", "lost")
        detail = self.get(i)
        assert (
            detail["status"] == "已采纳"
            and detail["phase"] == "check"
            and not detail["url"]
        )
        page.evaluate('location.hash="/feedback/all"')
        page.locator("[data-cursor]").wait_for(state="detached")
        marker = len(self.requests)
        page.wait_for_timeout(3200)
        assert not any(r.endswith(f"/feedback/{i}") for r in self.requests[marker:])
        self.remote.mode = "ok"
        self.force_due(i)
        assert len(self.remote.rows) == before + 1 == self.get(i)["number"]
        page.evaluate('id=>location.hash="/feedback/"+id', i)
        page.locator("[data-feedback-sync] a").click(trial=True)
        self.screenshot("admin1", "recovered")
        (self.args.out / "lost.json").write_text(
            json.dumps(
                {
                    "posts": 1,
                    "after_navigation_requests": 0,
                    "observation_ms": 3200,
                    "status": detail["status"],
                    "phase": detail["phase"],
                    "recovered": True,
                },
                ensure_ascii=False,
            )
        )

    def expired_session(self):
        # Revoke a real session while a submitter is watching an unapproved detail.
        page = self.pages["alice"]
        i = self.new()
        page.evaluate('id=>location.hash="/feedback/"+id', i)
        page.locator(f'[data-id="{i}"]').wait_for()
        before = len(self.remote.rows)
        result = self.client.post(
            "auth/logout", headers={"Authorization": "Bearer " + self.tokens["alice"]}
        )
        assert result.status_code == 204
        page.wait_for_function('!sessionStorage.getItem("atlas_token")', timeout=6500)
        assert not page.locator("[data-cursor]").count()
        marker = len(self.requests)
        page.wait_for_timeout(3300)
        assert not any(r.endswith(f"/feedback/{i}") for r in self.requests[marker:])
        assert len(self.remote.rows) == before
        self.screenshot("alice", "expired")
        (self.args.out / "expired.json").write_text(
            json.dumps(
                {
                    "session_cleared": True,
                    "observation_ms": 3300,
                    "requests_after_logout": 0,
                    "posts": 0,
                }
            )
        )

    def run(self):
        rows = []
        for n in range(1, 2 if self.args.baseline else self.args.samples + 1):
            row = {"sample": n}
            try:
                self.sample(n)
            except Exception as exc:
                row["error"] = type(exc).__name__
                failures = rows + [row]
                (self.args.out / "summary.json").write_text(
                    json.dumps(
                        {
                            "samples": len(failures),
                            "errors": 1,
                            "timeouts": int(isinstance(exc, BrowserTimeout)),
                            "aborted": True,
                            "reason": row["error"],
                        },
                        indent=2,
                    )
                )
                raise
            finally:
                clock = self.remote.clock
                row.update(
                    {
                        k: round((v - clock["start"]) * 1000, 3)
                        for k, v in clock.items()
                        if "start" in clock
                    }
                )
                rows.append(row)
                with (self.args.out / "samples.jsonl").open("a") as f:
                    print(json.dumps(row), file=f)
                if n == 1 or n % 10 == 0:
                    print(row, flush=True)
        if self.args.baseline:
            return
        if self.args.miss_notify:
            assert self.missed == len(rows)
        summary = {
            "suppressed_notifications": self.missed,
            "units": "ms from COMMIT start, nearest-rank percentiles",
            "transport": "in-memory GitHub, 1500 ms first response then 200 ms",
            "samples": len(rows),
            "errors": sum("error" in row for row in rows),
            "timeouts": sum("admin1" not in row for row in rows),
            "first_unread": self.first_unread,
        }
        for field in ("approve", "claim", "response", "persist", "admin1"):
            values = sorted(row[field] for row in rows)
            summary[field] = {
                str(p): values[math.ceil(p * len(rows) / 100) - 1]
                for p in (50, 95, 99, 100)
            }
        print(summary, flush=True)
        (self.args.out / "summary.json").write_text(json.dumps(summary, indent=2))
        assert summary["claim"]["95"] <= 1000 and summary["admin1"]["95"] <= 10000
        self.lost_response()
        self.shared()
        self.expired_session()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--chromium")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--baseline", action="store_true")
    mode.add_argument("--miss-notify", action="store_true")
    parser.add_argument("--samples", type=int, default=100)
    args = parser.parse_args()
    app, worker = setup(args)
    with socket.socket() as sock, sync_playwright() as driver:
        sock.bind(("127.0.0.1", 0))
        base = f"http://127.0.0.1:{sock.getsockname()[1]}"
        server = uvicorn.Server(uvicorn.Config(app.app, log_level="warning"))
        thread = threading.Thread(
            target=server.run, kwargs={"sockets": [sock]}, daemon=True
        )
        thread.start()
        browser = driver.chromium.launch(executable_path=args.chromium)
        print("Chromium:", browser.version, flush=True)
        try:
            with httpx.Client(base_url=base + "/api/v1/", trust_env=False) as client:
                test = Scenario(args, app, worker, client, browser, base)
                try:
                    test.run()
                finally:
                    test.stop.set()
                    if not args.baseline:
                        test.thread.join(5)
        finally:
            browser.close()
            server.should_exit = True
            thread.join(5)


if __name__ == "__main__":
    main()

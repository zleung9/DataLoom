"""Use an empty local PG database. No live GitHub or production fixtures."""

import importlib
import os
import secrets
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from apps.api.modules.feedback import public, sql
from apps.worker.feedback import Failure, GitHub, once


@pytest.mark.parametrize(
    "bad",
    [
        "@user",
        "https://example.org",
        "10.0.0.1",
        "/home/file",
        "ghp_abc",
        "研究数据",
        "私密@example.org",
        "API Key",
        "\\server\\data",
        "<img>",
    ],
)
def test_block(bad):
    with pytest.raises(HTTPException):
        public({"title": "问题", "summary": bad, "criteria": "复核"}, uuid.uuid4())


class Fake(GitHub):
    def __init__(self):
        self.rows = []
        self.mode = "ok"
        self.posts = 0

    def prepare(self):
        self.app_id = 10
        if self.mode == "limit":
            raise Failure("限流", 90, True)
        if self.mode == "denied":
            raise Failure("检查授权", 0, True)

    def call(self, path, data=None, etag=None):
        if data:
            self.posts += 1
            n = len(self.rows) + 1
            assert set(data) == {"title", "body"} and "private" not in str(data)
            self.rows.append(
                dict(
                    id=n,
                    number=n,
                    html_url="https://github.com/zleung9/DataLoom/issues/" + str(n),
                    state="open",
                    performed_via_github_app={"id": self.app_id},
                    **data,
                )
            )
            if self.mode == "lost":
                raise TimeoutError()
            if self.mode == "crash":
                raise SystemExit()
            return self.rows[-1], None
        if "?" in path:
            return (
                []
                if self.mode == "empty"
                else self.rows + [dict(self.rows[-1], pull_request={}, id=999)]
            ), None
        return self.rows[int(path.split("/")[-1]) - 1], None


@pytest.mark.skipif(
    not os.getenv("FEEDBACK_TEST_URL"), reason="requires disposable local PostgreSQL"
)
def test_workflow(monkeypatch, tmp_path):
    from sqlalchemy.engine import make_url

    url = os.environ["FEEDBACK_TEST_URL"]
    u = make_url(url)
    assert (
        u.database.startswith("fbcheck")
        and not u.host
        and u.query["host"].startswith("/tmp/")
    )
    monkeypatch.setenv("DATABASE_URL", url)
    monkeypatch.setenv("ATLAS_STORAGE_ROOT", str(tmp_path))
    monkeypatch.setenv("FEEDBACK_GITHUB", "1")
    monkeypatch.delenv("POLYMER_DATABASE_URL", raising=False)
    import apps.api.main as app

    importlib.reload(app)
    session = app.SessionLocal
    with app.engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        for name in ["", "rollback/", ""]:
            conn.exec_driver_sql(
                Path("migrations/" + name + "010_feedback.sql").read_text()
            )
        conn.exec_driver_sql(Path("migrations/017_feedback_issue_snapshot.sql").read_text())
    c = TestClient(app.app)
    tokens = {}
    ids = {}

    def req(name, path, body=None, status=200):
        r = c.request(
            "POST" if body else "GET",
            "/api/v1/" + path,
            json=body,
            headers={"Authorization": "Bearer " + tokens.get(name, "invalid")},
        )
        assert r.status_code == status, (path, r.text[:120])
        return r.json()

    for name in ["admin1", "admin2", "alice", "bobby", "module", "pending"]:
        b = {
            "username": name,
            "email": name + "@example.invalid",
            "passphrase": secrets.token_urlsafe(24),
        }
        ids[name] = req(name, "auth/register", b, 201)["id"]
        tokens[name] = req(name, "auth/login", b)["access_token"]
    with session.begin() as db:
        sql(
            db,
            "update account_access set approved=true where user_id!=:id",
            id=ids["pending"],
        )
        sql(db, "update users set role='admin' where username='admin2'")
        sql(
            db,
            "update user_module_roles set role='admin' where user_id=:id",
            id=ids["module"],
        )

    def new(name="alice", cat="Bug"):
        d = {
            "title": "private",
            "description": "private",
            "nonce": str(uuid.uuid4()),
            "module": "全站",
            "category": cat,
        }
        r = req(name, "feedback", d)
        assert req(name, "feedback", d) == r
        return str(r["id"])

    def get(i, name="admin1"):
        return req(name, "feedback/" + i)

    def act(i, k, code=200, name="admin1", v=None, **kwargs):
        return req(
            name,
            "admin/feedback/" + i + "/actions",
            dict(version=v or get(i)["version"], kind=k, **kwargs),
            code,
        )

    draft = {
        "title": "公开标题",
        "summary": "换行",
        "steps": "",
        "expected": "",
        "criteria": "可点击",
    }
    i = new()
    p = "feedback/" + i
    req("expired", p, status=401)
    req("bobby", p, status=404)
    req("bobby", p + "/read", {"cursor": 1}, 404)
    req("bobby", p + "/replies", {"nonce": str(uuid.uuid4()), "message": "x"}, 404)
    assert (
        req("bobby", "feedback")["total"]
        == req("bobby", "feedback/count")["unread"]
        == 0
    )
    req("module", "feedback?all=true", status=403)
    act(i, "批准", 403, "module", draft=draft)
    act(new("pending", "账户问题"), "保存", 409, draft=draft)
    act(i, "备注", message="private-note")
    assert "private-note" not in str(get(i, "alice"))
    assert req("alice", "feedback/count")["unread"] == 0
    act(i, "要求补充", message="请补充")
    assert req("alice", "feedback/count")["unread"] == 1
    req("alice", p + "/read", {"cursor": get(i, "alice")["events"][-1]["id"]})
    assert req("alice", "feedback/count")["unread"] == 0
    b = {"message": "private", "nonce": str(uuid.uuid4())}
    req("alice", p + "/replies", b)
    req("alice", p + "/replies", b)
    assert (
        get(i)["status"] == "待处理"
        and len([x for x in get(i)["events"] if x["kind"] == "用户补充"]) == 1
    )
    for k in ["解决", "不采纳"]:
        f = new()
        act(f, k, message="说明")
        act(f, "批准", 409, draft=draft)
    act(i, "保存", 422, draft=dict(draft, title="@user"))
    act(i, "受理")
    act(i, "保存", draft=draft)
    v = get(i)["version"]
    act(i, "批准", 409, v=v - 1, draft=draft)
    monkeypatch.setenv("FEEDBACK_GITHUB", "0")
    act(i, "批准", 503, draft=draft)
    monkeypatch.setenv("FEEDBACK_GITHUB", "1")

    def approve(name):
        return c.post(
            "/api/v1/admin/feedback/" + i + "/actions",
            json={"kind": "批准", "version": v, "draft": draft},
            headers={"Authorization": "Bearer " + tokens[name]},
        ).status_code

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(approve, ["admin1", "admin2"])) == [200, 409]
    gh = Fake()

    def run(mode="ok"):
        gh.mode = mode
        with session.begin() as db:
            sql(
                db,
                "update feedback_github_jobs set due=now(),lease_until=null where source=:id",
                id=int(i),
            )
        once(session, gh)

    run("limit")
    assert get(i)["sync"] == "同步失败"
    run("denied")
    assert gh.posts == 0
    run("lost")
    assert get(i)["sync"] == "需核对"
    run("empty")
    assert not get(i)["url"]
    run()
    assert (
        get(i)["remote"] == "open"
        and gh.posts == 1
        and get(i)["preview"]["body"] == gh.rows[0]["body"]
    )
    other = new("bobby")
    act(other, "关联", target=1)
    assert get(other, "bobby")["url"] == get(i)["url"]
    merged = new("bobby")
    act(merged, "合并", target=int(i))
    assert "merged_into" not in get(merged, "bobby")
    req("bobby", p, status=404)
    gh.rows[0].update(state="closed", state_reason="completed")
    run()
    n = len(get(i)["events"])
    run()
    assert len(get(i)["events"]) == n and get(other)["review"]
    act(i, "解决", message="完成")
    run("denied")
    assert get(i)["remote"] == "closed"
    gh.rows[0].update(state="open", state_reason="reopened")
    run()
    assert get(i)["review"] and get(i)["remote"] == "open"
    i = new()
    act(i, "保存", draft=draft)
    act(i, "批准", draft=draft)
    with pytest.raises(SystemExit):
        run("crash")
    run()
    assert gh.posts == 2 and get(i)["number"] == 2


@pytest.mark.parametrize(
    "granted", [{"issues": "write"}, {"issues": "write", "metadata": "read"}]
)
def test_installation_transport(tmp_path, monkeypatch, granted):
    import io
    import json
    from urllib.error import HTTPError

    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    import apps.worker.feedback as worker

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    path = tmp_path / "test.pem"
    path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    for k, v in {
        "GITHUB_APP_ID": "10",
        "GITHUB_INSTALLATION_ID": "20",
        "GITHUB_APP_KEY": str(path),
        "GITHUB_REPOSITORY": worker.NAME,
    }.items():
        monkeypatch.setenv(k, v)

    class Transport:
        def open(self, req, timeout):
            path = req.full_url.removeprefix("https://api.github.com")
            if path == "/app":
                assert req.get_header("Authorization").count(".") == 2
                obj = {"id": 10, "slug": "feedback-test"}
            elif path.endswith("/installation"):
                assert req.get_header("Authorization").count(".") == 2
                obj = {
                    "id": 20,
                    "app_id": 10,
                    "app_slug": "feedback-test",
                    "suspended_at": None,
                    "repository_selection": "selected",
                    "permissions": {"issues": "write", "metadata": "read"},
                }
            elif path == "/app/installations?per_page=2":
                assert req.get_header("Authorization").count(".") == 2
                obj = [{"id": 20, "app_id": 10}]
            elif path == "/installation/repositories?per_page=2":
                assert req.get_header("Authorization") == "Bearer probe"
                obj = {
                    "total_count": 1,
                    "repositories": [{"id": worker.REPO, "full_name": worker.NAME}],
                }
            elif path == "/app/installations/20/access_tokens" and json.loads(
                req.data
            ) == {"permissions": {"issues": "read"}}:
                assert req.get_header("Authorization").count(".") == 2
                obj = {"token": "probe"}
            elif path == "/app/installations/20/access_tokens":
                assert json.loads(req.data) == {
                    "repository_ids": [worker.REPO],
                    "permissions": {"issues": "write"},
                }
                obj = {
                    "token": "fake",
                    "permissions": granted,
                }
            else:
                assert req.get_header("Authorization") == "Bearer fake"
                if path.endswith("/issues"):
                    assert req.get_method() == "POST"
                    raise HTTPError(path, 429, "", {"Retry-After": "130"}, None)
                if path.endswith("/issues/4"):
                    assert req.get_header("If-none-match") == "abc"
                    raise HTTPError(path, 304, "", {}, None)
                obj = {
                    "id": worker.REPO,
                    "full_name": worker.NAME,
                    "private": False,
                    "archived": False,
                    "has_issues": True,
                }
            response = io.BytesIO(json.dumps(obj).encode())
            response.headers = {}
            return response

    monkeypatch.setattr(worker, "build_opener", lambda *_: Transport())
    gh = GitHub()
    gh.prepare()
    assert gh.run({"phase": "poll", "number": 4, "etag": "abc"}) == (None, "abc")
    with pytest.raises(Failure) as err:
        gh.run({"phase": "create", "snapshot": {"title": "demo", "body": "demo"}})
    assert err.value.delay >= 130 and err.value.rejected
    with pytest.raises(Failure, match="限流"):
        gh.run({"phase": "poll", "number": 4, "etag": "abc"})

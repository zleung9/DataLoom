"""Run against a new local database only. Never send a GitHub request."""
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker

from apps.api.modules.feedback import private, public, router


DRAFT = dict(title="窄屏按钮错位", summary="在列表页出现横向滚动", steps="", expected="", criteria="按钮完整可见")


@pytest.mark.parametrize("bad", ["泄密", "隐\u200b私", "ＰＲＩＶＡＣＹ", "security defect", "account issue", "密码", "帳戶問題"])
def test_internal_only(bad):
    assert private(dict(category="Bug", module="全站", title=bad, description="", expected="", steps=""))


@pytest.mark.parametrize("bad", ["手机号码", "身份证号", "security", "privacy", "ｕｓｅｒ＠example", "user。example", "内网地址", "data:text", "私钥", "反馈编号 F-23", "泄露"])
def test_invalid_draft(bad):
    with pytest.raises(HTTPException) as exc:
        public(dict(DRAFT, summary=bad), uuid4())
    assert exc.value.status_code == 422


@pytest.fixture(scope="module")
def sandbox():
    # The test owns an empty disposable DB. Refuse extra connection options.
    url = os.getenv("FEEDBACK060_TEST_URL")
    if not url:
        pytest.skip("set FEEDBACK060_TEST_URL to a new local feedback060_ database")
    u = make_url(url)
    assert u.drivername == "postgresql+psycopg" and u.database.startswith("feedback060_")
    assert u.host == "127.0.0.1" and not u.query
    engine = create_engine(url)
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        assert not conn.scalar(text("select count(*) from pg_tables where schemaname='public'"))
        conn.exec_driver_sql("create table users(id varchar(32) primary key,role text,is_active boolean default true,must_change_passphrase boolean default false)")
        conn.exec_driver_sql("insert into users(id,role) values ('admin','admin'),('other','admin'),('owner','user'),('module','user')")
        conn.exec_driver_sql(Path("migrations/010_feedback.sql").read_text())
        conn.exec_driver_sql(Path("migrations/017_feedback_issue_snapshot.sql").read_text())
    sessions = sessionmaker(engine)

    def db_session():
        with sessions() as db:
            yield db

    def authenticate(db, authorization):
        user = db.execute(text("select * from users where id=:name"), dict(name=authorization)).one()
        if not user.is_active:
            raise HTTPException(403)
        return user

    app = FastAPI()
    app.include_router(router(SimpleNamespace(db_session=db_session, authenticate_session=authenticate)))
    with TestClient(app) as client:
        def call(name, path, body=None):
            return client.request("GET" if body is None else "POST", "/api/v1/" + path,
                                  headers={"Authorization": name}, json=body)
        yield call, sessions, engine
    engine.dispose()


def test_notify_only_after_commit(sandbox, monkeypatch):
    call, sessions, engine = sandbox
    monkeypatch.setenv("FEEDBACK_GITHUB", "0")
    body = dict(nonce=str(uuid4()), title="原文标题", description="站内原文", category="Bug", module="全站")
    fid = call("owner", "feedback", body).json()["id"]
    path = f"feedback/{fid}"

    def get():
        return call("admin", path).json()

    def act(kind, name="admin", **kw):
        return call(name, f"admin/{path}/actions", dict(kind=kind, version=version, **kw)).status_code

    version = get()["version"]
    assert act("保存", draft=DRAFT) == 200
    version = get()["version"]
    assert act("批准", draft=DRAFT) == 503
    monkeypatch.setenv("FEEDBACK_GITHUB", "1")
    assert call("module", path).status_code == 404
    for name in ("owner", "module"):
        assert act("批准", name, draft=DRAFT) == 403
    assert act("批准", draft=dict(DRAFT, title="已编辑")) == 409
    assert act("批准", draft=DRAFT, target=123) == 422
    assert act("备注", message="仅供管理员") == 200
    assert act("批准", draft=DRAFT) == 409
    version = get()["version"]
    with sessions.begin() as db:
        assert not db.scalar(text("select count(*) from feedback_github_jobs where source=:fid"), dict(fid=fid))
        db.execute(text("update users set is_active=false where id='other'"))
    assert act("批准", "other", draft=DRAFT) == 403
    with sessions.begin() as db:
        db.execute(text("update users set is_active=true where id='other'"))

    def abort_after_notify(conn, cursor, statement, *args):
        if "pg_notify" in statement:
            raise RuntimeError("injected rollback")

    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as listener:
        listener.exec_driver_sql("listen feedback_jobs")
        event.listen(engine, "after_cursor_execute", abort_after_notify)
        try:
            with pytest.raises(RuntimeError, match="injected rollback"):
                act("批准", draft=DRAFT)
        finally:
            event.remove(engine, "after_cursor_execute", abort_after_notify)
        assert get()["version"] == version
        with ThreadPoolExecutor(2) as pool:
            assert sorted(pool.map(lambda name: act("批准", name, draft=DRAFT), ("admin", "other"))) == [200, 409]
        notices = list(listener.connection.driver_connection.notifies(timeout=0.25, stop_after=2))
        listener.exec_driver_sql("unlisten feedback_jobs")
    with sessions.begin() as db:
        job = db.execute(text("select * from feedback_github_jobs where source=:fid"), dict(fid=fid)).one()
        assert [n.payload for n in notices] == [str(job.id)]
        assert job.draft_version == version and job.snapshot == get()["preview"]
        assert "原文" not in str(job.snapshot) and "仅供管理员" not in str(job.snapshot)
        assert db.scalar(text("select count(*) from feedback_events where kind='批准' and fid=:fid"), dict(fid=fid)) == 1
    detail = call("owner", path).json()
    assert detail["sync"] == "待同步" and detail["status"] == "已采纳" and not detail["url"]
    assert detail["watch"] and "draft" not in detail and "仅供管理员" not in str(detail)


def test_shared_job_and_legacy_draft(sandbox, monkeypatch):
    call, sessions, _ = sandbox
    monkeypatch.setenv("FEEDBACK_GITHUB", "1")

    def new(owner, category="Bug"):
        return call(owner, "feedback", dict(nonce=str(uuid4()), title="测试", description="站内原文",
                                            category=category, module="全站")).json()["id"]

    def get(fid, name="admin"):
        return call(name, f"feedback/{fid}").json()

    def act(fid, kind, **kw):
        body = dict(kind=kind, version=get(fid)["version"], **kw)
        return call("admin", f"admin/feedback/{fid}/actions", body).status_code

    first, second = new("owner"), new("module")
    sensitive = new("owner", "账户问题")
    assert act(sensitive, "合并", target=first) == 409
    assert act(sensitive, "关联", target=88) == 409
    assert act(sensitive, "保存", draft=DRAFT) == 409
    assert act(first, "保存", draft=DRAFT) == 200
    with sessions.begin() as db:
        db.execute(text("update feedback set draft=jsonb_set(draft, '{title}', to_jsonb('泄密'::text)) where id=:id"), dict(id=first))
    assert get(first)["preview_invalid"] and get(first)["preview"] is None
    assert act(first, "批准", draft=dict(DRAFT, title="泄密")) == 422
    assert act(first, "保存", draft=DRAFT) == 200
    for fid, owner in [(first, "owner"), (second, "module")]:
        assert act(fid, "关联", target=88) == 200
        detail = get(fid, owner)
        assert detail["status"] == "已采纳" and detail["sync"] == "待同步"
        assert not detail["url"] and "关联编号" not in str(detail)
    assert call("module", f"feedback/{first}").status_code == 404
    with sessions.begin() as db:
        assert db.scalar(text("select count(*) from feedback_github_jobs where number=88")) == 1
        assert db.scalar(text("select count(distinct job_id) from feedback where id in (:a,:b)"), dict(a=first, b=second)) == 1

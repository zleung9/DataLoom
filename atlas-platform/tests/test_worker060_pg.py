"""Set WORKER_TEST_URL to a NEW loopback PostgreSQL database named worker_*.

Only synthetic records and mocked GitHub requests. This leaves the database intact.
"""

import json
import os
import threading
import time
from pathlib import Path
from unittest.mock import Mock

import pytest
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker

from apps.worker import feedback as worker
from apps.worker.feedback import sql


@pytest.fixture(scope="module")
def session():
    url = os.getenv("WORKER_TEST_URL")
    if not url:
        pytest.skip("requires a fresh worker_* loopback PostgreSQL database")
    cfg = make_url(url)
    assert cfg.drivername == "postgresql+psycopg" and cfg.host == "127.0.0.1"
    assert cfg.database.startswith("worker_") and not cfg.query
    engine = create_engine(cfg)
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as db:
        assert not sql(
            db, "select count(*) from pg_tables where schemaname='public'"
        ).scalar()
        db.exec_driver_sql("""create table users(id varchar(32) primary key, role text,
            is_active boolean default true, must_change_passphrase boolean default false)""")
        db.exec_driver_sql("insert into users(id, role) values ('reviewer','admin')")
        db.exec_driver_sql(Path("migrations/010_feedback.sql").read_text())
        db.exec_driver_sql(Path("migrations/017_feedback_issue_snapshot.sql").read_text())
    yield sessionmaker(engine)
    engine.dispose()


def queue(db, *, notify=False):
    draft = {"title": "公开标题", "summary": "示例", "criteria": "可点击"}
    f = (
        sql(
            db,
            """insert into feedback(owner_id,nonce,title,description,category,module,
        page_type,steps,expected,draft,status,version) values ('reviewer',gen_random_uuid(),
        '示例','测试','Bug','全站','总览','','',cast(:d as jsonb),'已采纳',2) returning *""",
            d=json.dumps(draft),
        )
        .mappings()
        .one()
    )
    approval = sql(
        db,
        """insert into feedback_events(fid,actor,kind,message,after_status)
        values(:f,'reviewer','批准','','已采纳') returning id""",
        f=f["id"],
    ).scalar()
    j = sql(
        db,
        """insert into feedback_github_jobs(repo,source,approval,approver,snapshot,
        draft_version,marker,phase) values(:repo,:f,:a,'reviewer',cast(:snap as jsonb),1,
        :marker,'create') returning id""",
        repo=worker.REPO,
        f=f["id"],
        a=approval,
        marker=f["marker"],
        snap=json.dumps(worker.public(draft, f["marker"])),
    ).scalar()
    sql(db, "update feedback set job_id=:j where id=:f", j=j, f=f["id"])
    if notify:
        sql(db, "select pg_notify('feedback_jobs',cast(:j as text))", j=j)
    return j


def get_job(session, job):
    with session.begin() as db:
        return (
            sql(db, "select * from feedback_github_jobs where id=:j", j=job)
            .mappings()
            .one()
        )


@pytest.mark.parametrize(
    "change",
    [
        "update users set is_active=false",
        "update users set role='user'",
        "update users set must_change_passphrase=true",
        "update feedback set category='账户问题' where job_id=:j",
        "update feedback set draft='{}' where job_id=:j",
        "update feedback_github_jobs set draft_version=2 where id=:j",
        "update feedback_github_jobs set snapshot='{}' where id=:j",
        "update feedback_github_jobs set marker=gen_random_uuid() where id=:j",
        "update feedback_github_jobs set repo=123 where id=:j",
        "update feedback_github_jobs set approval=null where id=:j",
    ],
)
def test_revalidate_before_send(session, monkeypatch, change):
    monkeypatch.setenv("FEEDBACK_GITHUB", "1")
    with session.begin() as db:
        job = queue(db)
        sql(db, change, j=job)
    gh = Mock(stop=None)
    worker.once(session, gh)
    gh.run.assert_not_called()
    assert get_job(session, job)["error"]
    with session.begin() as db:
        sql(
            db,
            "update users set is_active=true,role='admin',must_change_passphrase=false",
        )
        sql(db, "update feedback_github_jobs set due=null where id=:j", j=job)


def test_pg_listen_reconnect_rollback_missing_notify_and_busy_scan(
    session, monkeypatch
):
    import psycopg

    monkeypatch.setenv("FEEDBACK_GITHUB", "1")
    monkeypatch.setattr(worker.GitHub, "prepare", lambda self: None)
    stop, ready, disconnected, busy, resume = (threading.Event() for _ in range(5))
    original = psycopg.Connection.notifies
    calls = []
    notifications = []

    def disconnect_once(conn, **kwargs):
        if not disconnected.is_set():
            disconnected.set()
            raise psycopg.OperationalError("simulated disconnect")
        ready.set()
        for notice in original(conn, **kwargs):
            notifications.append(notice.payload)
            yield notice

    def simulate(self, j):
        if j["phase"] == "check":
            busy.set()
            resume.wait(10)
            raise worker.Failure("请人工复核")
        # The sending transition must already be durable in a separate transaction.
        assert get_job(session, j["id"])["phase"] == "sending"
        n = j["id"]
        calls.append(n)
        return dict(
            number=n,
            id=n,
            state="open",
            html_url=f"https://github.com/{worker.NAME}/issues/{n}",
            performed_via_github_app={"id": 10},
            **j["snapshot"],
        ), None

    monkeypatch.setattr(worker.GitHub, "run", simulate)
    monkeypatch.setattr(psycopg.Connection, "notifies", disconnect_once)
    with session.begin() as db:
        old = queue(db)
        sql(
            db,
            "update feedback_github_jobs set phase='sending',lease_until=now()-interval '1 second' where id=:j",
            j=old,
        )
    thread = threading.Thread(target=worker.loop, args=(session, stop))
    thread.start()
    try:
        assert busy.wait(3) and disconnected.wait(3)
        with session() as db:
            queue(db, notify=True)
            db.rollback()
        for notify in (False, True):
            if notify:
                assert ready.wait(4)
            with session.begin() as db:
                job = queue(db, notify=notify)
            # A disconnect lasts two seconds. The unnotified job must be picked up
            # before reconnect even when it just missed an idle scan.
            deadline = time.monotonic() + (3 if notify else 0.95)
            while (
                time.monotonic() < deadline and get_job(session, job)["phase"] != "poll"
            ):
                time.sleep(0.01)
            assert get_job(session, job)["phase"] == "poll"
            assert calls.count(job) == 1
        assert len(calls) == 2
        assert notifications == [str(job)]
    finally:
        resume.set()
        stop.set()
        thread.join(4)
    assert not thread.is_alive()
    assert get_job(session, old)["phase"] == "check"


def test_preflight_queue_and_pause(session, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", os.environ["WORKER_TEST_URL"])
    monkeypatch.setenv("FEEDBACK_GITHUB", "0")
    gh = Mock(stop=None)
    monkeypatch.setattr(worker, "GitHub", lambda: gh)
    with session.begin() as db:
        j = queue(db)
        sql(db, "update feedback_github_jobs set due=null where id=:j", j=j)
    assert worker.preflight() == 2
    gh.prepare.assert_called_once()
    worker.once(session, gh)
    gh.run.assert_not_called()
    assert get_job(session, j)["lease"] is None


def test_last_ambiguous_attempt_must_check_and_never_retry_post(session, monkeypatch):
    monkeypatch.setenv("FEEDBACK_GITHUB", "1")
    gh = Mock(stop=None)
    gh.run.side_effect = [TimeoutError(), worker.Failure("无匹配")]
    with session.begin() as db:
        job = queue(db)
        sql(db, "update feedback_github_jobs set attempts=4 where id=:j", j=job)
    worker.once(session, gh)
    row = get_job(session, job)
    assert row["phase"] == "check" and row["due"]
    with session.begin() as db:
        sql(db, "update feedback_github_jobs set due=now() where id=:j", j=job)
    worker.once(session, gh)
    row = get_job(session, job)
    assert row["phase"] == "check" and row["due"] is None
    assert [call.args[0]["phase"] for call in gh.run.call_args_list] == [
        "create",
        "check",
    ]

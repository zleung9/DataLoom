"""Direct publication and post-publication review.

Set POSTREVIEW_TEST_URL to a NEW loopback PostgreSQL database whose name starts
with ``postreview_``. The companion ``_polymer`` database is created and removed
by the fixture. Only synthetic accounts and files are used.
"""

import base64
import hashlib
import importlib
import json
import os
import secrets
import uuid
from pathlib import Path
from types import SimpleNamespace

import psycopg
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.engine import make_url

MIGRATIONS = Path("migrations")


def params(cfg, database):
    item = dict(dbname=database, user=cfg.username or "postgres")
    if cfg.password:
        item["password"] = cfg.password
    if cfg.host:
        item["host"] = cfg.host
    if cfg.port:
        item["port"] = cfg.port
    item.update({k: str(v) for k, v in cfg.query.items()})
    return item


def connect(cfg, database):
    return psycopg.connect(autocommit=True, **params(cfg, database))


def script(name, cfg):
    with connect(cfg, cfg.database) as db:
        db.execute(next(MIGRATIONS.glob(name)).read_text())


@pytest.fixture(scope="module")
def atlas(tmp_path_factory):
    raw = os.getenv("POSTREVIEW_TEST_URL")
    if not raw:
        pytest.skip("requires a fresh postreview_* loopback PostgreSQL database")
    cfg = make_url(raw)
    assert cfg.drivername == "postgresql+psycopg" and not cfg.host
    assert cfg.database.startswith("postreview_") and not cfg.query.get("port")
    base, polymer = cfg.database, cfg.database + "_polymer"
    storage = tmp_path_factory.mktemp("postreview-storage")
    ring = storage / "ring.json"
    ring.write_text(
        json.dumps(
            {
                "active": "v1",
                "keys": {"v1": base64.b64encode(secrets.token_bytes(32)).decode()},
            }
        )
    )
    saved = {
        k: os.environ.get(k)
        for k in (
            "DATABASE_URL",
            "POLYMER_DATABASE_URL",
            "ATLAS_STORAGE_ROOT",
            "ATLAS_KEYRING_FILE",
        )
    }
    with connect(cfg, "postgres") as db:
        for name in (base, polymer):
            assert not db.execute(
                "select 1 from pg_database where datname=%s", (name,)
            ).fetchone()
            db.execute("create database " + name)
    prefix = f"postgresql+psycopg://{cfg.username or 'postgres'}@/"
    suffix = "?host=" + cfg.query["host"] if cfg.query.get("host") else ""
    os.environ.update(
        DATABASE_URL=prefix + base + suffix,
        POLYMER_DATABASE_URL=prefix + polymer + suffix,
        ATLAS_STORAGE_ROOT=str(storage),
        ATLAS_KEYRING_FILE=str(ring),
    )
    import apps.api.main as imported

    api = importlib.reload(imported)
    try:
        # ORM create_all makes users/api_keys; migrations add the schema used by
        # transfers, publication and module catalogs.
        script("001_core.sql", cfg)
        script("002_modules.sql", cfg)
        script("005_workspace.sql", cfg)
        script("008_transfers.sql", cfg)
        script("011_publication.sql", cfg)
        script("013_postreview.sql", cfg)
        script("016_transfer_bytes.sql", cfg)
        with connect(cfg, polymer) as db:
            db.execute(
                """create table datasets(id text primary key,slug text unique not null,
                name text not null default '',subtitle text default '',description text default '',
                overview_markdown text default '',category text default '',tags jsonb default '[]',
                status text default 'available',source_url text default '',license text default '',
                owner text default '',version text default '0',created_at timestamptz default now(),
                updated_at timestamptz default now(),file_count int default 0,total_bytes bigint default 0,
                featured boolean default false,source_path text default '',metadata jsonb default '{}')"""
            )
            db.execute(
                """create table files(id text primary key,dataset_id text,path text,
                storage_path text,size bigint default 0,sha256 text,media_type text,
                modified_at timestamptz default now())"""
            )
            db.execute(
                """create table versions(id text primary key,dataset_id text,version text,
                created_at timestamptz default now(),file_count int default 0,
                total_bytes bigint default 0,message text default '',snapshot jsonb default '{}')"""
            )
            db.execute("create table version_files(version_id text,file_id text)")
            db.execute("create table entity_terms(file_id text)")
            db.execute(next(MIGRATIONS.glob("007_polymer_batches.sql")).read_text())
            db.execute(next(MIGRATIONS.glob("012_polymer_visibility.sql")).read_text())
        with api.SessionLocal.begin() as db:
            db.add(
                api.User(
                    id="migration-check",
                    username="migration-check",
                    email="migration-check@example.invalid",
                    passphrase_hash="synthetic",
                    role="member",
                )
            )
            db.flush()
            db.execute(
                text(
                    """insert into transfer_jobs(id,owner_id,module,kind,state,idem,
                    fingerprint,spec) values('migration-job','migration-check',
                    'polymer','upload','uploaded','migration','fp','{}')"""
                )
            )
        with connect(cfg, base) as db:
            before = db.execute("select count(*) from transfer_jobs").fetchone()[0]
            db.execute((MIGRATIONS / "rollback/013_postreview.sql").read_text())
            assert not db.execute(
                "select 1 from pg_tables where tablename='dl_postreview'"
            ).fetchone()
            db.execute((MIGRATIONS / "013_postreview.sql").read_text())
            after = db.execute("select count(*) from transfer_jobs").fetchone()[0]
            migrated = dict(before=before, after=after, rolled_back=True)
        yield SimpleNamespace(
            api=api, client=TestClient(api.app, base_url="https://testserver"),
            cfg=cfg, migrated=migrated,
        )
    finally:
        api.engine.dispose()
        api.PolymerEngine.dispose()
        with connect(cfg, "postgres") as db:
            for name in (polymer, base):
                db.execute("drop database if exists " + name + " with (force)")
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def account(ctx, label, role):
    c, api = ctx.client, ctx.api
    username = label + secrets.token_hex(3)
    body = dict(
        username=username,
        email=username + "@example.invalid",
        passphrase=secrets.token_urlsafe(24),
    )
    uid = c.post("/api/v1/auth/register", json=body).json()["id"]
    token = c.post("/api/v1/auth/login", json=body).json()["access_token"]
    with api.SessionLocal.begin() as db:
        db.get(api.User, uid).role = "member"
        for module in api.MODULES:
            row = db.query(api.UserModuleRole).filter_by(
                user_id=uid, module=module
            ).one_or_none()
            if row:
                row.role = role
            else:
                db.add(api.UserModuleRole(user_id=uid, module=module, role=role))
    return SimpleNamespace(
        id=uid, token=token, headers={"Authorization": "Bearer " + token},
        username=username,
    )


def key(ctx, user, scope):
    result = ctx.client.post(
        "/api/v1/auth/api-keys",
        headers=user.headers,
        json={"name": "postreview", "scopes": [scope]},
    )
    assert result.status_code == 201, result.text
    return result.json()["api_key"]


def sha(data):
    return hashlib.sha256(data).hexdigest()


def upload(ctx, token, spec, payload):
    headers = {"Authorization": "Bearer " + token, "Idempotency-Key": uuid.uuid4().hex}
    result = ctx.client.post("/api/v1/uploads", headers=headers, json=spec)
    assert result.status_code == 201, result.text
    job = result.json()
    auth = {"Authorization": "Bearer " + token}
    for item in job["spec"]["files"]:
        data = payload[item["path"]]
        chunk = ctx.client.patch(
            f"/api/v1/uploads/{job['id']}/files/{item['file_id']}",
            headers={
                **auth,
                "Upload-Offset": "0",
                "X-Chunk-SHA256": sha(data),
                "Content-Type": "application/octet-stream",
            },
            content=data,
        )
        assert chunk.status_code == 200, chunk.text
    return job


def validate(ctx, token, job):
    result = ctx.client.post(
        f"/api/v1/uploads/{job['id']}/validate",
        headers={"Authorization": "Bearer " + token},
    )
    assert result.status_code == 200, result.text
    return result.json()


def command(ctx, token, action, job, reason=""):
    body = {"action": action, "items": [{"id": job["id"], "revision": job["revision"]}]}
    if reason:
        body["reason"] = reason
    result = ctx.client.post(
        "/api/v1/actions", headers={"Authorization": "Bearer " + token}, json=body
    )
    assert result.status_code == 200, result.text
    return result.json()["results"][0]


def polymer_spec(name, slug):
    return dict(
        module="polymer",
        metadata=dict(name=name, slug=slug, description="合成验收数据", category="test"),
        files=[dict(path="sample.csv", size=13, sha256=b"")],
    )


def bench_spec(name, ident):
    return dict(
        module="bench",
        metadata=dict(name=name, metric="mean", dataset_id=ident, version="1"),
        files=[dict(path="questions.jsonl", size=0, sha256=b"")],
    )


def prepare(spec, payload):
    for item in spec["files"]:
        item["sha256"] = sha(payload[item["path"]])
        item["size"] = len(payload[item["path"]])
    return spec


def test_dataset_autopublish_records_event_and_pending(atlas):
    api = atlas.api
    author = account(atlas, "directauthor", "contributor")
    token = key(atlas, author, "polymer:upload")
    tag = secrets.token_hex(4)
    data = b"id,value\n1,35\n"
    spec = prepare(polymer_spec("合成数据集 " + tag, "sample-" + tag), {"sample.csv": data})
    uploaded = upload(atlas, token, spec, {"sample.csv": data})
    job = validate(atlas, token, uploaded)

    assert job["state"] == "published"
    rid = job["result"]["resource_id"]
    assert rid == job["id"]
    with api.PolymerEngine.connect() as db:
        assert db.scalar(
            text("select 1 from live_datasets where id=:d"), dict(d=rid)
        )
        assert db.scalar(
            text("select 1 from live_datasets where slug=:s"), dict(s="sample-" + tag)
        )
    with api.SessionLocal() as db:
        event = db.execute(
            text(
                "select action,actor,reason from dl_events where job=:j order by revision desc limit 1"
            ),
            dict(j=job["id"]),
        ).one()
        pending = db.execute(
            text("select status,module from dl_postreview where job=:j"), dict(j=job["id"])
        ).one()
    assert tuple(event) == ("autopublish", author.id, "direct")
    assert tuple(pending) == ("pending", "polymer")

    from apps.api.modules import publication

    publication.reconcile(api)
    with api.PolymerEngine.connect() as db:
        assert db.scalar(
            text("select synced from dl_receipts where job=:j"), dict(j=job["id"])
        )

    status = atlas.client.get(
        f"/api/v1/uploads/{job['id']}", headers=author.headers
    ).json()
    assert status["state"] == "published"
    assert status["post_review"]["status"] == "pending"

    listing = atlas.client.get(
        "/api/v1/publications",
        headers=author.headers,
        params={"module": "polymer", "q": tag},
    ).json()
    assert listing["items"][0]["state"] == "published"
    assert listing["items"][0]["post_review"]["status"] == "pending"


def test_bench_autopublish_enters_catalog(atlas):
    api, c = atlas.api, atlas.client
    author = account(atlas, "benchauthor", "contributor")
    token = key(atlas, author, "bench:upload")
    tag = secrets.token_hex(4)
    row = json.dumps(dict(question_id="Q1", prompt="合成问题", review_criteria="通过")).encode()
    spec = prepare(bench_spec("合成评测 " + tag, "bench-" + tag), {"questions.jsonl": row})
    job = validate(atlas, token, upload(atlas, token, spec, {"questions.jsonl": row}))

    assert job["state"] == "published"
    detail = c.get(
        "/api/v1/bench/datasets/" + "bench-" + tag, headers=author.headers
    )
    assert detail.status_code == 200, detail.text
    with api.SessionLocal() as db:
        assert db.scalar(
            text("select 1 from atlas_bench.live_datasets where id=:d"),
            dict(d="bench-" + tag),
        )


def test_admin_postapprove_has_no_resource_side_effect(atlas):
    api = atlas.api
    author = account(atlas, "approveauthor", "contributor")
    admin = account(atlas, "approveadmin", "admin")
    token = key(atlas, author, "polymer:upload")
    tag = secrets.token_hex(4)
    data = b"id,value\n1,35\n"
    spec = prepare(polymer_spec("复核通过 " + tag, "approve-" + tag), {"sample.csv": data})
    job = validate(atlas, token, upload(atlas, token, spec, {"sample.csv": data}))
    rid = job["result"]["resource_id"]

    result = command(atlas, admin.token, "postapprove", job)
    assert result["status"] == "success", result
    with api.SessionLocal() as db:
        row = db.execute(
            text("select state,result from transfer_jobs where id=:j"), dict(j=job["id"])
        ).one()
        review = db.execute(
            text("select status,actor,reason from dl_postreview where job=:j"),
            dict(j=job["id"]),
        ).one()
        acted = db.execute(
            text("select action,actor from dl_events where job=:j order by revision desc limit 1"),
            dict(j=job["id"]),
        ).one()
    assert row.state == "published" and row.result["resource_id"] == rid
    assert tuple(review) == ("approved", admin.id, "")
    assert tuple(acted) == ("postapprove", admin.id)
    with api.PolymerEngine.connect() as db:
        assert db.scalar(text("select 1 from live_datasets where id=:d"), dict(d=rid))


def test_admin_postreject_hides_and_returns_to_draft(atlas):
    api = atlas.api
    from apps.api.modules import publication

    author = account(atlas, "rejectauthor", "contributor")
    admin = account(atlas, "rejectadmin", "admin")
    token = key(atlas, author, "polymer:upload")
    tag = secrets.token_hex(4)
    data = b"id,value\n1,35\n"
    spec = prepare(polymer_spec("复核不通过 " + tag, "reject-" + tag), {"sample.csv": data})
    job = validate(atlas, token, upload(atlas, token, spec, {"sample.csv": data}))
    rid = job["result"]["resource_id"]
    reason = "合成数据缺少来源说明"

    result = command(atlas, admin.token, "postreject", job, reason)
    assert result["status"] == "success", result
    with api.SessionLocal() as db:
        state = db.scalar(
            text("select state from transfer_jobs where id=:j"), dict(j=job["id"])
        )
        review = db.execute(
            text("select status,actor,reason from dl_postreview where job=:j"),
            dict(j=job["id"]),
        ).one()
        event = db.execute(
            text("select action,actor,reason from dl_events where job=:j order by revision desc limit 1"),
            dict(j=job["id"]),
        ).one()
    assert state == "draft"
    assert tuple(review) == ("rejected", admin.id, reason)
    assert tuple(event) == ("postreject", admin.id, reason)
    with api.PolymerEngine.connect() as db:
        assert not db.scalar(text("select 1 from live_datasets where id=:d"), dict(d=rid))
    publication.reconcile(api)
    with api.PolymerEngine.connect() as db:
        assert db.scalar(
            text("select synced from dl_receipts where job=:j"), dict(j=job["id"])
        )

    mine = atlas.client.get(
        "/api/v1/publications",
        headers=author.headers,
        params={"module": "polymer", "q": tag},
    ).json()["items"][0]
    assert mine["state"] == "draft"
    assert mine["post_review"]["status"] == "rejected"
    assert mine["post_review"]["reason"] == reason
    assert mine["error"] == reason

    bench_author = account(atlas, "rejectbench", "contributor")
    bench_token = key(atlas, bench_author, "bench:upload")
    bench_id = "reject-bench-" + tag
    row = json.dumps(
        dict(question_id="Q1", prompt="合成问题", review_criteria="通过")
    ).encode()
    bench_job = validate(
        atlas,
        bench_token,
        upload(
            atlas,
            bench_token,
            prepare(bench_spec("待下架评测 " + tag, bench_id), {"questions.jsonl": row}),
            {"questions.jsonl": row},
        ),
    )
    assert bench_job["state"] == "published"
    assert command(atlas, admin.token, "postreject", bench_job, "评测内容需复核")[
        "status"
    ] == "success"
    with api.SessionLocal() as db:
        assert db.scalar(
            text("select 1 from atlas_bench.live_datasets where id=:d"),
            dict(d=bench_id),
        ) is None


def test_permissions_and_reason_validation(atlas):
    author = account(atlas, "perm-author", "contributor")
    other = account(atlas, "perm-other", "contributor")
    admin = account(atlas, "perm-admin", "admin")
    token = key(atlas, author, "polymer:upload")
    tag = secrets.token_hex(4)
    data = b"id,value\n1,35\n"
    spec = prepare(polymer_spec("权限验收 " + tag, "perm-" + tag), {"sample.csv": data})
    job = validate(atlas, token, upload(atlas, token, spec, {"sample.csv": data}))

    refused = command(atlas, author.token, "postapprove", job)
    assert refused["status"] == "failed" and refused["reason"] == "仅管理员可审核"
    refused = command(atlas, other.token, "postreject", job, "合成原因")
    assert refused["status"] == "failed" and refused["reason"] == "无操作权限"
    refused = command(atlas, admin.token, "postreject", job)
    assert refused["status"] == "failed" and refused["reason"] == "请填写具体原因"

    other_key = key(atlas, other, "polymer:upload")
    denied = atlas.client.post(
        f"/api/v1/uploads/{job['id']}/validate",
        headers={"Authorization": "Bearer " + other_key},
    )
    assert denied.status_code == 403


def test_lost_upload_permission_blocks_autopublish(atlas):
    api = atlas.api
    from apps.api.modules import jobs as job_module
    from apps.api.modules import publication

    author = account(atlas, "lostauthor", "contributor")
    token = key(atlas, author, "polymer:upload")
    tag = secrets.token_hex(4)
    data = b"id,value\n1,35\n"
    spec = prepare(polymer_spec("权限丢失 " + tag, "lost-" + tag), {"sample.csv": data})
    job = upload(atlas, token, spec, {"sample.csv": data})
    with api.SessionLocal() as db:
        db.query(api.UserModuleRole).filter_by(
            user_id=author.id, module="polymer"
        ).update({"role": "viewer"})
        db.flush()
        with pytest.raises(HTTPException) as stop:
            publication.release(api, db, job_module.fetch(db, job["id"], True))
        assert stop.value.status_code == 403
        assert "上传权限" in str(stop.value.detail)
        db.rollback()


def test_release_failure_stays_draft_and_can_retry(atlas, monkeypatch):
    api = atlas.api
    from apps.api.modules import publication

    author = account(atlas, "failauthor", "contributor")
    token = key(atlas, author, "polymer:upload")
    tag = secrets.token_hex(4)
    data = b"id,value\n1,35\n"
    spec = prepare(polymer_spec("发布失败 " + tag, "fail-" + tag), {"sample.csv": data})
    uploaded = upload(atlas, token, spec, {"sample.csv": data})
    real = publication.ingest.run

    def broken(api, db, job, write=False):
        if write:
            raise HTTPException(409, "模拟发布失败")
        return real(api, db, job, write)

    with monkeypatch.context() as patch:
        patch.setattr(publication.ingest, "run", broken)
        failed = validate(atlas, token, uploaded)
    assert failed["state"] == "failed"
    assert failed["error"] == "模拟发布失败"
    assert all(f["verified"] for f in failed["spec"]["files"])
    with api.SessionLocal() as db:
        assert db.scalar(
            text("select 1 from dl_postreview where job=:j"), dict(j=failed["id"])
        ) is None
        event = db.execute(
            text(
                "select action,reason from dl_events where job=:j order by revision desc limit 1"
            ),
            dict(j=failed["id"]),
        ).one()
    assert tuple(event) == ("autopublish", "模拟发布失败")

    retry = validate(atlas, token, failed)
    assert retry["state"] == "published"
    with api.SessionLocal() as db:
        assert db.scalar(
            text("select status from dl_postreview where job=:j"), dict(j=retry["id"])
        ) == "pending"


def test_historical_review_actions_stay_compatible(atlas):
    api = atlas.api
    author = account(atlas, "historyauthor", "contributor")
    admin = account(atlas, "historyadmin", "admin")
    token = key(atlas, author, "polymer:upload")
    tag = secrets.token_hex(4)
    data = b"id,value\n1,35\n"
    spec = prepare(polymer_spec("历史审核 " + tag, "history-" + tag), {"sample.csv": data})
    job = upload(atlas, token, spec, {"sample.csv": data})
    with api.SessionLocal.begin() as db:
        db.execute(
            text("update transfer_jobs set state='review' where id=:j"), dict(j=job["id"])
        )
    result = command(atlas, admin.token, "publish", job)
    assert result["status"] == "success", result
    with api.SessionLocal() as db:
        state = db.scalar(
            text("select state from transfer_jobs where id=:j"), dict(j=job["id"])
        )
        event = db.scalar(
            text("select action from dl_events where job=:j order by revision desc limit 1"),
            dict(j=job["id"]),
        )
    assert (state, event) == ("published", "publish")

    second = upload(atlas, token, prepare(polymer_spec("历史驳回 " + tag, "history-no-" + tag), {"sample.csv": data}), {"sample.csv": data})
    with api.SessionLocal.begin() as db:
        db.execute(
            text("update transfer_jobs set state='review' where id=:j"), dict(j=second["id"])
        )
    rejected = command(atlas, admin.token, "reject", second, "历史原因")
    assert rejected["status"] == "success", rejected
    with api.SessionLocal() as db:
        state = db.scalar(
            text("select state from transfer_jobs where id=:j"), dict(j=second["id"])
        )
    assert state == "rejected"


def test_review_listing_defaults_to_pending_and_filters(atlas):
    c = atlas.client
    admin = account(atlas, "listadmin", "admin")
    tag = secrets.token_hex(4)
    slug = "list-" + tag
    author = account(atlas, "listauthor", "contributor")
    token = key(atlas, author, "polymer:upload")
    data = b"id,value\n1,35\n"
    job = validate(
        atlas,
        token,
        upload(
            atlas,
            token,
            prepare(polymer_spec("列表过滤 " + tag, slug), {"sample.csv": data}),
            {"sample.csv": data},
        ),
    )
    default = c.get(
        "/api/v1/publications", headers=admin.headers, params={"review": "true", "q": tag}
    ).json()
    assert default["items"] and all(
        x["post_review"]["status"] == "pending" for x in default["items"]
    )
    approved = c.get(
        "/api/v1/publications",
        headers=admin.headers,
        params={"review": "true", "q": tag, "post_review": "approved"},
    ).json()
    assert approved["items"] == []
    command(atlas, admin.token, "postapprove", job)
    approved = c.get(
        "/api/v1/publications",
        headers=admin.headers,
        params={"review": "true", "q": tag, "post_review": "approved"},
    ).json()
    assert [x["id"] for x in approved["items"]] == [job["id"]]
    rejected = c.get(
        "/api/v1/publications",
        headers=admin.headers,
        params={"review": "true", "q": tag, "post_review": "rejected"},
    ).json()
    assert rejected["items"] == []


def test_migration_round_trip_preserves_jobs(atlas):
    cfg = atlas.cfg
    with connect(cfg, cfg.database) as db:
        assert db.execute(
            "select 1 from pg_tables where tablename='dl_postreview'"
        ).fetchone()
        assert db.execute(
            "select 1 from pg_indexes where indexname='dl_postreview_open'"
        ).fetchone()
    assert atlas.migrated["rolled_back"]
    assert atlas.migrated["before"] == atlas.migrated["after"]


def test_transfer_events_bytes_accept_large_export(atlas):
    cfg = atlas.cfg
    with connect(cfg, cfg.database) as db:
        column = db.execute(
            """select data_type from information_schema.columns
            where table_name='transfer_events' and column_name='bytes'"""
        ).fetchone()[0]
        assert column == "bigint", column
        db.execute(
            """insert into transfer_events(id,operation,module,resource_type,resource_id,
            status,bytes,request_id,client_ip,user_agent,error,started_at)
            values('evt-large','download','polymer','job-export','job-x','queued',
            4701767226,'req','127.0.0.1','qa','',now())"""
        )
        db.execute(
            "update transfer_events set status='completed' where id='evt-large'"
        )
        assert db.execute(
            "select bytes from transfer_events where id='evt-large'"
        ).fetchone()[0] == 4701767226

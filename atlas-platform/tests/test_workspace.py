import base64, hashlib, secrets
from datetime import timedelta


def account(c, name):
    pw = secrets.token_urlsafe(24)
    body = dict(username=name, email=name + "@example.invalid", passphrase=pw)
    r = c.post("/api/v1/auth/register", json=body)
    assert r.status_code == 201
    assert c.post("/api/v1/auth/register", json=body).status_code == 409
    assert (
        c.post(
            "/api/v1/auth/login", json=dict(body, passphrase=secrets.token_hex())
        ).status_code
        == 401
    )
    token = c.post("/api/v1/auth/login", json=body).json()["access_token"]
    return r.json()["id"], {"Authorization": "Bearer " + token}, body


def issue(c, h, scope, code=201):
    r = c.post(
        "/api/v1/auth/api-keys", headers=h, json={"scopes": [scope], "name": "test"}
    )
    assert r.status_code == code
    if code == 201:
        return r.json()["id"], {"Authorization": "Bearer " + r.json()["api_key"]}


def test_credentials(client):
    c, a = client
    uid, h, body = account(c, "sessioncheck")
    assert c.get("/api/v1/auth/me", headers=h).status_code == 200
    assert c.post("/api/v1/auth/logout", headers=h).status_code == 204
    assert c.get("/api/v1/auth/me", headers=h).status_code == 401
    h = {
        "Authorization": "Bearer "
        + c.post("/api/v1/auth/login", json=body).json()["access_token"]
    }
    with a.SessionLocal() as db:
        db.query(a.SessionRecord).update(
            {"expires_at": a.utcnow() - timedelta(seconds=1)}
        )
        user = db.get(a.User, uid)
        user.must_change_passphrase = True
        db.commit()
        assert c.get("/api/v1/auth/me", headers=h).status_code == 401
        assert c.post("/api/v1/auth/login", json=body).status_code == 403
        user.is_active = False
        user.must_change_passphrase = False
        db.commit()
        assert "停用" in c.post("/api/v1/auth/login", json=body).json()["detail"]


def test_argon(client):
    from cryptography.hazmat.primitives.kdf.argon2 import Argon2id

    c, a = client
    uid, h, body = account(c, "legacytest")
    salt = secrets.token_bytes(16)
    digest = Argon2id(
        salt=salt, length=32, iterations=2, lanes=1, memory_cost=8192
    ).derive(body["passphrase"].encode())
    with a.SessionLocal() as db:
        db.get(a.User, uid).passphrase_hash = "argon2id$m=8192,t=2,p=1$" + "$".join(
            base64.b64encode(x).decode() for x in (salt, digest)
        )
        db.commit()
    assert c.post("/api/v1/auth/login", json=body).status_code == 200


def test_roles_transfers(client):
    c, a = client
    _, admin, _ = account(c, "manager")
    uid, h, _ = account(c, "reader")
    assert (
        c.put(
            f"/api/v1/admin/users/{uid}/access",
            headers=admin,
            json=dict(approved=True, allow_upload=True),
        ).status_code
        == 200
    )
    issue(c, h, "polymer:upload", 403)
    _, read = issue(c, h, "polymer:read")
    issue(c, read, "polymer:download", 401)
    route = f"/api/v1/admin/users/{uid}/modules/polymer"
    assert c.put(route, json=dict(role="contributor"), headers=admin).status_code == 200
    assert c.put(route, json=dict(role="admin"), headers=h).status_code == 403
    kid, k = issue(c, h, "polymer:upload")
    _, dl = issue(c, h, "polymer:download")

    def upload(auth, data):
        return c.post(
            "/api/v1/data/polymer/dataset/sample",
            headers=auth,
            files={"file": ("a.txt", data)},
        )

    assert upload(k, b"").status_code == 422
    data = b"isolated"
    r = upload(k, data).json()
    assert r["sha256"] == hashlib.sha256(data).hexdigest()
    url = "/api/v1/files/" + r["file_id"]
    for auth, code in [({}, 401), (h, 401), (read, 403), (dl, 200)]:
        assert c.get(url, headers=auth).status_code == code
    assert c.get(url, headers=dl).content == data
    (a.STORAGE_ROOT / "incoming" / r["file_id"]).unlink()
    assert c.get(url, headers=dl).status_code == 410
    c.put(route, json=dict(role="viewer"), headers=admin)
    assert upload(k, data).status_code == 403
    c.delete("/api/v1/auth/api-keys/" + kid, headers=h)
    assert upload(k, data).status_code == 401
    events = c.get("/api/v1/transfers?limit=100", headers=h).json()["items"]
    assert {x["status"] for x in events} == {"failed", "completed"}
    assert all(x["user_id"] == uid and x["completed_at"] for x in events)
    assert c.get("/api/v1/transfers?all_users=true", headers=h).status_code == 403
    assert c.get("/api/v1/transfers?all_users=true", headers=admin).json()[
        "total"
    ] > len(events)


def test_access_lifecycle(client):
    c, a = client
    aid, admin, _ = account(c, "supervisor")
    uid, user, _ = account(c, "applicant")
    prefix = "/api/v1/admin/users/"
    path = prefix + uid + "/access"
    policy = dict(approved=True, allow_upload=False)
    me = lambda: c.get("/api/v1/auth/me", headers=user).json()
    assert not me()["approved"] and set(me()["modules"].values()) == {"none"}
    assert c.get("/api/v1/bench/matrix", headers=user).status_code == 403
    issue(c, user, "bench:read", 403)
    assert c.put(path, json=policy, headers=user).status_code == 403
    assert (
        c.put(prefix + aid + "/access", json=policy, headers=admin).status_code == 403
    )
    assert c.put(path, json=policy, headers=admin).status_code == 200
    assert me()["approved"] and not me()["allow_upload"]
    assert (
        c.put(
            prefix + uid + "/modules/polymer", headers=admin, json={"role": "admin"}
        ).status_code
        == 200
    )
    issue(c, user, "polymer:upload", 403)
    assert (
        c.put(
            path, json=dict(approved=True, allow_upload=True), headers=user
        ).status_code
        == 403
    )
    assert (
        c.put(
            prefix + aid + "/modules/polymer", headers=user, json={"role": "none"}
        ).status_code
        == 403
    )
    _, key = issue(c, user, "polymer:admin")

    def send():
        return c.post(
            "/api/v1/data/polymer/dataset/sample",
            headers=key,
            files={"file": ("test.txt", b"sample")},
        ).status_code

    assert send() == 403
    assert (
        c.put(
            path, headers=admin, json=dict(approved=True, allow_upload=True)
        ).status_code
        == 200
    )
    assert send() == 201
    assert c.put(path, headers=admin, json=policy).status_code == 200
    assert send() == 403
    assert (
        c.put(
            prefix + uid + "/modules/polymer", headers=admin, json={"role": "none"}
        ).status_code
        == 200
    )
    assert c.get("/api/v1/polymer/datasets", headers=key).status_code == 403
    _, key2 = issue(c, user, "bench:read")
    assert (
        c.put(
            path, headers=admin, json=dict(approved=False, allow_upload=False)
        ).status_code
        == 200
    )
    assert c.get("/api/v1/bench/matrix", headers=key2).status_code == 403
    assert c.get("/api/v1/bench/matrix", headers=user).status_code == 403
    with a.SessionLocal() as db:
        assert (
            db.query(a.AccessChange).filter_by(user_id=uid, actor_id=aid).count() == 6
        )


def test_batch_paths():
    from apps.api.modules.batches import clean_path
    from fastapi import HTTPException
    import pytest

    assert clean_path("数据/2026/file.csv") == "数据/2026/file.csv"
    for value in [
        "../f.csv",
        "/root",
        "runs//a",
        "C:/t",
        "run/./a",
        "runs\\file",
        "test\n.txt",
    ]:
        with pytest.raises(HTTPException):
            clean_path(value)


def test_batch_content(tmp_path):
    from apps.api.modules.batches import inspect_content
    from fastapi import HTTPException
    import pytest

    obj = tmp_path / "staged"
    obj.write_text("id,Tg\nA,20\n")
    assert inspect_content(obj, "sample.csv", "auto") == ("table", 1)
    for data in ["a,a\n1,2\n", "name,Tg\nA\n", "name,Tg\n"]:
        obj.write_text(data)
        with pytest.raises(HTTPException) as exc:
            inspect_content(obj, "sample.csv", "auto")
        assert exc.value.status_code == 422


def test_key_audit_is_module_scoped(client):
    c, _ = client
    _, login, _ = account(c, "auditcheck")
    _, upload = issue(c, login, "polymer:upload")
    _, bench = issue(c, login, "bench:read")
    response = c.post(
        "/api/v1/data/polymer/dataset/check",
        headers=upload,
        files={"file": ("test.txt", b"isolated")},
    )
    assert response.status_code == 201
    assert len(c.get("/api/v1/transfers", headers=login).json()) == 1
    assert c.get("/api/v1/transfers", headers=bench).json() == []
    assert c.get("/api/v1/transfers?limit=5", headers=bench).json()["total"] == 0


def test_first_read_and_tamper_checks(client, tmp_path, monkeypatch):
    from sqlalchemy import event
    from apps.api.services import storage
    import pytest
    from fastapi import HTTPException

    c, a = client
    _, h, _ = account(c, "firstreader")
    _, k = issue(c, h, "literature:download")
    monkeypatch.setenv("LEGACY_LITERATURE_ROOT", str(tmp_path))
    dbfile = str(tmp_path / "catalog.sqlite")
    a.engine.dispose()

    @event.listens_for(a.engine, "connect")
    def connect(conn, record):
        conn.execute("attach database ? as atlas_literature", (dbfile,))

    with a.engine.begin() as db:
        db.execute(
            a.text(
                "create table atlas_literature.files(id text primary key,paper_id text,object_key text,media_type text,sha256 text,size integer default 0)"
            )
        )
        for fid, name, media in [
            ("md", "article.md", "text/markdown"),
            ("pdf", "paper.pdf", "application/pdf"),
        ]:
            payload = ("test-" + fid).encode()
            (tmp_path / name).write_bytes(payload)
            db.execute(
                a.text(
                    "insert into atlas_literature.files(id,paper_id,object_key,media_type,sha256) values (:f,'p',:n,:m,:h)"
                ),
                dict(
                    f=fid,
                    n=name,
                    m=media,
                    h=hashlib.sha256(payload).hexdigest() if fid == "pdf" else None,
                ),
            )
    for fid, name in [("pdf", "paper.pdf"), ("md", "article.md")]:
        path = "/api/v1/literature/papers/p/download/" + fid
        data = (tmp_path / name).read_bytes()
        assert c.get(path, headers=k).content == data
        with a.engine.connect() as db:
            assert tuple(
                db.execute(
                    a.text(
                        "select size,sha256 from atlas_literature.files where id=:id"
                    ),
                    dict(id=fid),
                ).one()
            ) == (len(data), hashlib.sha256(data).hexdigest())
        assert c.get(path, headers=k).content == data
        (tmp_path / name).write_bytes(b"x" * len(data))
        assert c.get(path, headers=k).status_code == 409
    with pytest.raises(HTTPException) as exc:
        storage.inspect(tmp_path / "article.md", size=0)
    assert exc.value.status_code == 409

"""Run on a fresh atlas_checkNNNN clone after migrations 001-014.

Covers v0.6.1 validate-to-publish with autopublish/post-review, literature tag
and detected-metadata rules, chunking, idempotency, legacy review compatibility
and catalog isolation. No live credentials or production addresses.
Run with PYTHONPATH=.:scripts so transfer_samples imports."""

import os, sys, re, hashlib, secrets, io, zipfile
from sqlalchemy.engine import make_url
from fastapi.testclient import TestClient
from transfer_samples import samples

name = make_url(os.environ["DATABASE_URL"]).database
assert re.fullmatch(r"atlas_check[0-9]+", name)
assert make_url(os.environ["POLYMER_DATABASE_URL"]).database == name + "_polymer"
assert os.environ["ATLAS_STORAGE_ROOT"].startswith("/tmp/transfer-")
import apps.api.main as app
from apps.worker.main import once
from sqlalchemy import text

c = TestClient(app.app, base_url="https://testserver")


def call(path, k="", method="get", code=200, headers=None, **kw):
    h = {"Authorization": "Bearer " + k} if k else {}
    r = c.request(method, "/api/v1/" + path, headers={**h, **(headers or {})}, **kw)
    assert r.status_code == code, (
        path,
        code,
        r.status_code,
        r.text[:200] if r.status_code >= 400 else "",
    )
    return r


def account():
    u = secrets.token_hex(8)
    body = dict(
        username=u, email=u + "@example.invalid", passphrase=secrets.token_urlsafe(28)
    )
    uid = call("auth/register", "", "post", 201, json=body).json()["id"]
    return uid, call("auth/login", "", "post", json=body).json()["access_token"]


def key(tok, scopes):
    x = call(
        "auth/api-keys",
        tok,
        "post",
        201,
        json=dict(name="integration-check", scopes=scopes),
    ).json()
    return x["id"], x["api_key"]


mods = ["literature", "polymer", "bench"]
aid, a = account()
with app.SessionLocal.begin() as db:
    db.get(app.User, aid).role = "admin"
    db.query(app.UserModuleRole).filter_by(user_id=aid).update({"role": "admin"})
owner, u = account()
reader, r = account()
did, denied = account()
for uid, role in [(reader, "viewer"), (did, "none")]:
    for m in mods:
        call(f"admin/users/{uid}/modules/{m}", a, "put", json=dict(role=role))
_, admin = key(a, [m + ":admin" for m in mods])
_, up = key(u, [m + ":upload" for m in mods])
_, down = key(r, [m + ":download" for m in mods])
_, wrong = key(u, ["bench:upload"])
s = samples(name)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def stage(m, files, meta, target="", v="", bad=False, probe=False, **extra):
    body = dict(
        module=m,
        metadata=meta,
        **extra,
        target=target,
        base_version=v,
        files=[
            dict(path=k, size=len(b), sha256=sha(b if not bad else b"bad"))
            for k, b in files.items()
        ],
    )
    idem = {"Idempotency-Key": secrets.token_hex(16)}

    def start():
        return call("uploads", up, "post", 201, json=body, headers=idem).json()

    j = start()
    assert start()["id"] == j["id"]
    url = "uploads/" + j["id"]
    for f in j["spec"]["files"]:
        b = files[f["path"]]

        def patch(k, n, data, code=200):
            return call(
                url + "/files/" + f["file_id"],
                k,
                "patch",
                code,
                headers={"Upload-Offset": str(n), "X-Chunk-SHA256": sha(data)},
                content=data,
            )

        if probe:
            for tok, code in [("", 401), (u, 401), (wrong, 403), (admin, 403)]:
                patch(tok, 0, b, code)
            for revoke in [True, False]:
                kid, k = key(u, ["polymer:upload"])
                if revoke:
                    call("auth/api-keys/" + kid, u, "delete", 204)
                else:
                    with app.SessionLocal.begin() as db:
                        db.get(app.ApiKey, kid).expires_at = app.utcnow()
                patch(k, 0, b, 401)
            patch(up, 1, b[1:], 409)
            patch(up, 0, b[:4])
            patch(up, 0, b[:4])
            patch(up, 0, b"xxxx", 409)
            assert call(url, up).json()["spec"]["files"][0]["received"] == 4
            patch(up, 4, b[4:])
        else:
            for offset in range(0, len(b), 4194304):
                patch(up, offset, b[offset : offset + 4194304])
    return url


def move(url, op, k, rev, code=200, reason=""):
    return call(
        url + "/" + op + "?revision=" + str(rev),
        k,
        "post",
        code,
        json={"reason": reason},
    ).json()


def last_event(jid):
    with app.SessionLocal() as db:
        return db.scalar(
            text(
                "select action from dl_events where job=:j order by revision desc limit 1"
            ),
            dict(j=jid),
        )


def release(url, code=200):
    """Validate directly publishes (v0.6.1) and queues a pending post-review."""
    draft = call(url, up).json()
    call(url, r, code=403)
    if not draft["spec"]["target"]:
        prefix = draft["module"] + (
            "/papers/" if draft["module"] == "literature" else "/datasets/"
        )
        call(prefix + draft["id"], r, code=404)
    call(url + "/validate", up, "post", code)
    if code != 200:
        return
    job = call(url, up).json()
    assert job["state"] == "published", job
    assert job["post_review"]["status"] == "pending", job["post_review"]
    assert all(f["verified"] for f in job["spec"]["files"])
    assert last_event(job["id"]) == "autopublish"
    if not job["spec"]["target"]:
        _, review_key = key(a, [job["module"] + ":download"])
        f = job["spec"]["files"][0]
        review_path = url + "/files/" + f["file_id"]
        call(review_path, down, code=403)
        assert sha(call(review_path, review_key).content) == f["sha256"]
    result = job["result"]
    print("Published", result["url"], flush=True)
    return result["resource_id"]


def export(m, ids, v="", **kw):
    body = dict(module=m, resources=[dict(id=i, version=v) for i in ids], **kw)
    j = call("exports", down, "post", 202, json=body).json()
    jid = j["id"]
    assert once()
    z = call("exports/" + jid, down).json()
    assert z["state"] == "ready", z["error"]
    _, other = key(a, [m + ":download"])
    call("downloads/" + jid, other, code=403)
    data = call("downloads/" + jid, down).content
    assert sha(data) == z["result"]["sha256"]
    assert (
        call("downloads/" + jid, down, headers={"Range": "bytes=2-9"}, code=206).content
        == data[2:10]
    )
    return zipfile.ZipFile(io.BytesIO(data))


def get(p):
    return call(p, r).json()


call("uploads", up, "post", 422, json={"module": "bench", "files": []})
p = "polymer"
files = {"data/first.csv": s["first.csv"]}
meta = dict(
    name="Atlas Transfer Sample",
    description="First edition",
    category="test",
    tags=["demo"],
)
release(stage(p, files, meta, bad=True), 409)
jid = stage(p, files, meta, probe=True)
assert get("polymer/datasets?q=Atlas%20Transfer%20Sample")["total"] == 0
d = release(jid)
path = "polymer/datasets/" + d
assert get(path)["version"] == "1"

# Admin postapprove has no resource side effect; ordinary users are refused.
first = call(jid, up).json()
job_id = first["id"]
assert first["revision"] == 3
outside = call(
    "actions",
    u,
    "post",
    json={
        "action": "postapprove",
        "items": [{"id": job_id, "revision": first["revision"]}],
    },
).json()["results"][0]
assert outside["status"] == "failed" and "仅管理员" in outside["reason"], outside
before, before_files = get(path), get(path + "/files?version=1")["total"]
approved = call(
    "actions",
    a,
    "post",
    json={
        "action": "postapprove",
        "items": [{"id": job_id, "revision": first["revision"]}],
        "reason": "",
    },
).json()["results"][0]
assert approved["status"] == "success", approved
after = get(path)
assert after["version"] == before["version"] == "1"
assert get(path + "/files?version=1")["total"] == before_files
assert call(jid, up).json()["post_review"]["status"] == "approved"
with app.SessionLocal() as db:
    assert db.scalar(
        text("select status from dl_postreview where job=:j"), dict(j=job_id)
    ) == "approved"

# Concurrent validate must not create a second resource.
race = stage(
    p,
    {"race.csv": b"id,value\n1,2\n"},
    dict(meta, name="Atlas Concurrent Validate " + secrets.token_hex(3)),
)
race_jid = race.rsplit("/", 1)[-1]
from concurrent.futures import ThreadPoolExecutor


def validate_race():
    return c.post(
        "/api/v1/uploads/" + race_jid + "/validate",
        headers={"Authorization": "Bearer " + up},
    ).status_code


with ThreadPoolExecutor(2) as pool:
    codes = list(pool.map(lambda _: validate_race(), range(2)))
assert sorted(codes) == [200, 409], codes
race_job = call(race, up).json()
assert race_job["state"] == "published", race_job
with app.PolymerEngine.connect() as pc:
    assert pc.scalar(
        text("select count(*) from datasets where id=:r"),
        dict(r=race_job["result"]["resource_id"]),
    ) == 1
with app.SessionLocal() as db:
    assert db.scalar(
        text("select count(*) from dl_events where job=:j and action='autopublish'"),
        dict(j=race_jid),
    ) == 1
print("Post-review permissions, no side effect and concurrent validate OK")

second = {"second.csv": s["second.csv"]}
release(stage(p, second, dict(message="append"), d, "1"))
assert get(path + "/versions/2")["message"] == "append"
# A stale base version fails during validate and never publishes a version.
conflict = stage(p, {"alt.csv": s["second.csv"]}, {}, d, "1")
call(conflict + "/validate", up, "post", 409)
conflict_job = call(conflict, up).json()
assert conflict_job["state"] == "uploaded", conflict_job
assert get(path)["version"] == "2"

# Hide and restore remain available for published resources.
hidden = call(jid, up).json()
move(jid, "hide", admin, hidden["revision"], reason="合成验收下架")
call(path, r, code=404)
move(jid, "restore", admin, hidden["revision"] + 1)
call(path, r)

# Post-reject requires a reason, hides the resource and returns the job to draft.
rejected = stage(
    p,
    {"reject.csv": b"id,value\n1,2\n"},
    dict(meta, name="Atlas Post Review Reject " + secrets.token_hex(3)),
)
call(rejected + "/validate", up, "post")
reject_job = call(rejected, up).json()
reject_resource = reject_job["result"]["resource_id"]
reject_path = "polymer/datasets/" + reject_resource
call(reject_path, r)
bad = call(
    "actions",
    u,
    "post",
    json={
        "action": "postreject",
        "items": [{"id": reject_job["id"], "revision": reject_job["revision"]}],
        "reason": "普通用户尝试复核",
    },
).json()["results"][0]
assert bad["status"] == "failed" and "仅管理员" in bad["reason"], bad
empty = call(
    "actions",
    a,
    "post",
    json={
        "action": "postreject",
        "items": [{"id": reject_job["id"], "revision": reject_job["revision"]}],
    },
).json()["results"][0]
assert empty["status"] == "failed" and empty["reason"] == "请填写具体原因", empty
reason = "合成数据缺少来源说明"
move(
    "uploads/" + reject_job["id"],
    "postreject",
    admin,
    reject_job["revision"],
    reason=reason,
)
rejected_job = call(rejected, up).json()
assert rejected_job["state"] == "draft" and rejected_job["error"] == reason
assert rejected_job["post_review"]["status"] == "rejected"
assert rejected_job["post_review"]["reason"] == reason
call(reject_path, r, code=404)
mine = call("publications?module=polymer&q=" + reject_resource, u).json()["items"][0]
assert mine["state"] == "draft" and mine["post_review"]["reason"] == reason
with app.PolymerEngine.connect() as pc:
    assert pc.scalar(
        text("select 1 from live_datasets where id=:r"), dict(r=reject_resource)
    ) is None
print("Post-reject reason, live-view removal, draft rollback and author visibility OK")
f = get(path + "/files?version=1")["items"][0]
assert (
    call("polymer/files/" + f["id"] + "/download?version=1", down).content
    == s["first.csv"]
)
assert (
    get("polymer/versions/" + get(path + "/versions/2")["id"] + "/diff")["total"] == 1
)
for v in ["1", "2"]:
    z = export(p, [d], v)
    assert (
        z.read(d + "/v" + v + "/files/data/first.csv") == s["first.csv"]
        and len(z.namelist()) == int(v) + 1
    )
big = b"Atlas data line\n" * 650000
big_task = stage(
    "polymer", {"directory/file.txt": big}, dict(meta, name="Large transfer")
)
# Cancel before validate; validate itself now publishes immediately.
call(big_task + "/cancel?revision=1", up, "post")
from apps.worker.main import cleanup

cleanup()
assert call(big_task, up).json()["state"] == "cancelled"
# Force an interruption between the archive commit and core transaction commit.
from apps.api.modules import jobs, publication

legacy = call(
    "polymer/uploads",
    up,
    "post",
    201,
    files={"file": ("legacy.txt", b"legacy")},
    data={"dataset_id": d},
).json()
batch = call(
    "polymer/batches",
    up,
    "post",
    201,
    json=dict(
        dataset_id=d,
        base_version="2",
        files=[dict(file_id=legacy["file_id"], path="legacy.txt")],
    ),
).json()
assert batch["status"] == "draft"
call("polymer/batches/" + batch["id"] + "/publish", admin, "post", 409)
call("uploads/" + batch["id"] + "/submit?revision=1", up, "post")
with app.SessionLocal() as db:
    publication.transition(
        app, db, db.get(app.User, aid), jobs.fetch(db, batch["id"], True), "publish", 2
    )
    db.rollback()
publication.reconcile(app)
publication.reconcile(app)
assert call("uploads/" + batch["id"], up).json()["state"] == "published"
assert last_event(batch["id"]) == "publish"
with app.PolymerEngine.connect() as pc:
    assert pc.scalar(
        text("select synced from dl_receipts where job=:j"),
        dict(j=reject_job["id"]),
    )
assert get(path)["version"] == "3" and get(path + "/versions")["total"] == 3
print("Legacy batch, archive commit interruption and repeated recovery OK")
print("Polymer resume, deny, SHA, idempotency, v1/v2, stale and two snapshots OK")
l = "literature"
t = dict(
    title="Atlas Transfer Paper",
    doi="https://doi.org/10.1234/DEMO-ATLAS",
    authors=["Sample"],
    year=2026,
    tags=["高分子"],
)
papers = {k: s[k] for k in ["paper.pdf", "article.md", "figure.png"]}
# Literature uploads require exactly one enabled category tag.
untagged = stage(l, {"untagged.pdf": s["paper.pdf"]}, dict(title="未归类文献"))
call(untagged + "/validate", up, "post", 422)
assert call(untagged, up).json()["state"] == "uploaded"
pid = release(stage(l, papers, t))
pid2 = release(
    stage(l, {"only.pdf": s["only.pdf"]}, dict(title="Atlas PDF only", tags=["其它"]))
)
with app.SessionLocal() as db:
    metadata = db.scalar(
        text("select metadata from atlas_literature.papers where id=:p"), dict(p=pid)
    )
assert metadata["category"] == t["tags"][0]
assert metadata["tags"] == t["tags"]
assert isinstance(metadata.get("detected"), dict) and metadata["detected"]
assert metadata.get("source") in (
    "docinfo",
    "xmp",
    "layout",
    "doi",
    "filename",
), metadata.get("source")
mine = call("publications?module=literature&q=" + pid, u).json()["items"][0]
assert mine["spec"]["metadata"]["title"] == t["title"]
assert mine["spec"]["metadata"]["tags"] == t["tags"]
assert mine["post_review"]["status"] == "pending"
print("Literature tag requirement, detected metadata and mine fields OK")
assert get("literature/papers?doi=10.1234/demo-atlas")["items"][0]["id"] == pid
assert not get("literature/papers/" + pid2)["has_md"]
release(stage(l, papers, t), 409)
for f in get("literature/papers/" + pid + "/files")["items"]:
    assert (
        call("literature/papers/" + pid + "/download/" + f["id"], down).content
        == s[f["name"]]
    )
assert len(export(l, [pid, pid2]).namelist()) == 6
assert len(export(l, [pid], include_pdf=False).namelist()) == 3
release(
    stage(l, {"article.md": s["article.md"], "figure.png": s["figure.png"]}, {}, pid2)
)
assert get("literature/papers/" + pid2)["has_md"]
newfile = s["paper.pdf"].replace(b"%PDF-", b"%PDF-1")
rev = stage(
    l, {"revision.pdf": newfile}, dict(t, title="revised"), pid, pid, edition=True
)
assert get("literature/papers/" + pid)["title"] == t["title"]
release(rev)
assert get("literature/papers/" + pid)["title"] == "revised"
assert get("literature/papers/" + pid + "/files")["total"] == 1
print("Literature DOI, PDF only, dual, images, dedup and multi-paper ZIP OK")
b = "bench"
meta = dict(
    dataset_id="transfer-sample",
    version="2026",
    name="Atlas Transfer Questions",
    metric="mean",
)
d = release(stage(b, {k: s[k] for k in ["questions.jsonl", "figure.png"]}, meta))
base = "bench/datasets/" + d
assert get(base + "/questions")["total"] == 3
payload = dict(
    model_id="user",
    dataset_id=d,
    question_id="Q1",
    schema_version="1",
    idempotency_key="new-result",
    answer="black",
    score=0,
)
call("bench/evaluations", up, "post", 201, json=payload)
assert get(base + "/evaluations")["total"] == 0
release(stage(b, {"results.jsonl": s["results.jsonl"]}, {}, d, "2026"))
assert [x["score"] for x in get(base + "/evaluations")["items"]] == ["0", None]
assert get(base + "/questions?model=demo-v1&verdict=missing")["total"] == 1
z = export(b, [d], "2026", include_results=True)
copy = release(
    stage(
        b,
        {
            n.split("/", 1)[1]: z.read(n)
            for n in z.namelist()
            if not n.endswith(("metadata.json", "results.jsonl"))
        },
        dict(meta, dataset_id=d + "-copy"),
    )
)
for q in ["Q1", "Q2", "Q3"]:
    old = get(base + "/questions/" + q)
    new = get("bench/datasets/" + copy + "/questions/" + q)
    assert all(
        old[k] == new[k]
        for k in ["question_id", "assets", "review_criteria", "reference", "source"]
    )
    assert (
        call("bench/figures/" + old["assets"][0][7:71], down).content == s["figure.png"]
    )
call(base, denied, code=403)
from apps.api.modules import publication

with app.SessionLocal.begin() as db:
    for i in range(25):
        db.add(
            app.User(
                username="bulk" + str(i),
                email="bulk" + str(i) + "@example.invalid",
                passphrase_hash="!",
            )
        )
users = call("admin/users?q=bulk&targets=true", a).json()
assert len(users) == 25
users.pop(3)
users[1]["revision"] = 77
users.append(dict(id=aid, revision=1))
cmd = dict(action="grant", items=users, active=False)
response = call("actions", a, "post", json=cmd).json()
assert not response["done"]
for _ in range(2):
    with app.SessionLocal.begin() as db:
        assert publication.once(app, db)
report = call("actions/" + response["id"], a).json()
assert report["done"]
assert [
    sum(x["status"] == s for x in report["results"])
    for s in ["success", "failed", "skipped"]
] == [23, 1, 1]
call("actions/" + response["id"], u, code=404)
active = call("admin/users?q=bulk&active=false&targets=true", a).json()
assert len(active) == 23
for change in [dict(modules={m: "contributor" for m in mods}), dict(active=True)]:
    items = call("admin/users?q=bulk&active=false&targets=true", a).json()
    assert len(items) == 23
    call("actions", a, "post", json=dict(action="grant", items=items, **change))
    for _ in range(2):
        with app.SessionLocal.begin() as db:
            assert publication.once(app, db)
call("admin/users/" + reader + "/modules/bench", a, "put", json=dict(role="admin"))
call("admin/users/" + owner + "/modules/polymer", r, "put", 403, json=dict(role="none"))
call("admin/users/" + owner + "/modules/bench", r, "put", json=dict(role="contributor"))
print("Bulk cross-page exclusion, stale, denied, recovery and module boundary OK")
assert call("jobs", a).json()["items"] is not None
with app.SessionLocal.begin() as db:
    print(
        "Audit",
        db.execute(
            text("select status,count(*) from transfer_events group by 1")
        ).all(),
    )
    assert (
        db.scalar(
            text(
                "select count(*) from transfer_events where status in ('started','queued')"
            )
        )
        == 0
    )
    db.execute(text("update api_keys set revoked_at=now() where revoked_at is null"))
print(
    "Bench roundtrip, private submission, official results, missing vs zero vs ungraded, authorization, Range and audit OK"
)

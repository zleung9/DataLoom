"""Run on a fresh atlas_checkNNNN clone after 008. No live credentials."""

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

c = TestClient(app.app,base_url="https://testserver")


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
_, a = account()
owner, u = account()
reader, r = account()
_, denied = account()
for uid, role in [(owner, "contributor"), (reader, "viewer")]:
    call(
        "admin/users/" + uid + "/access",
        a,
        "put",
        json=dict(approved=True, allow_upload=uid == owner),
    )
    for m in mods:
        call(f"admin/users/{uid}/modules/{m}", a, "put", json=dict(role=role))
_, admin = key(a, [m + ":upload" for m in mods])
_, up = key(u, [m + ":upload" for m in mods])
_, down = key(r, [m + ":download" for m in mods])
_, wrong = key(u, ["bench:upload"])
s = samples(name)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def stage(m, files, meta, target="", v="", bad=False, probe=False):
    body = dict(
        module=m,
        metadata=meta,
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


def release(url, code=200):
    call(url + "/validate", up, "post", code)
    if code != 200:
        return
    call(url + "/publish", up, "post", 403)

    def publish():
        return call(url + "/publish", admin, "post").json()["result"]

    f = call(url, up).json()["spec"]["files"][0]
    review_path = url + "/files/" + f["file_id"]
    call(review_path, down, code=403)
    _, review_key = key(a, [call(url, up).json()["module"] + ":download"])
    assert sha(call(review_path, review_key).content) == f["sha256"]
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(2) as pool:
        first, second = pool.map(lambda _: publish(), range(2))
    result = first
    assert second == result == publish()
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
second = {"second.csv": s["second.csv"]}
conflict = stage(p, {"alt.csv": s["second.csv"]}, {}, d, "1")
call(conflict + "/validate", up, "post")
release(stage(p, second, dict(message="append"), d, "1"))
call(conflict + "/publish", admin, "post", 409)
assert get(path + "/versions/2")["message"] == "append"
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
call(big_task + "/validate", up, "post")
call(big_task + "/cancel", up, "post")
from apps.worker.main import cleanup

cleanup()
assert call(big_task, up).json()["state"] == "expired"
print("Polymer resume, deny, SHA, idempotency, v1/v2, stale and two snapshots OK")
l = "literature"
t = dict(
    title="Atlas Transfer Paper",
    doi="https://doi.org/10.1234/DEMO-ATLAS",
    authors=["Sample"],
    year=2026,
)
papers = {k: s[k] for k in ["paper.pdf", "article.md", "figure.png"]}
pid = release(stage(l, papers, t))
pid2 = release(stage(l, {"only.pdf": s["only.pdf"]}, dict(title="Atlas PDF only")))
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

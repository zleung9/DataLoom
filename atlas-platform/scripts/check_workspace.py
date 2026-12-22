"""Exercise real PG copies and read-only archives. Refuse a live core DB."""

import os, hashlib, secrets, sys
from sqlalchemy.engine import make_url
from fastapi.testclient import TestClient

url = make_url(os.environ["DATABASE_URL"])
if not sys.argv[1].startswith("atlas_check") or not sys.argv[1][11:].isdigit():
    raise SystemExit("requires isolated database")
os.environ["DATABASE_URL"] = url.set(database=sys.argv[1]).render_as_string(
    hide_password=False
)
os.environ["ATLAS_STORAGE_ROOT"] = "/tmp/test-objects"
import apps.api.main as app

c = TestClient(app.app,base_url="https://testserver")


def req(path, key="", expected=200, method="get", **kw):
    r = c.request(
        method,
        "/api/v1/" + path,
        headers={"Authorization": "Bearer " + key} if key else {},
        **kw,
    )
    if r.status_code != expected:
        raise AssertionError((path, r.status_code, r.json().get("detail")))
    return r


def account():
    uid = secrets.token_hex(9)
    body = dict(
        username=uid,
        email=uid + "@example.invalid",
        passphrase=secrets.token_urlsafe(30),
    )
    user = req("auth/register", "", 201, "post", json=body).json()
    return user["id"], req("auth/login", "", 200, "post", json=body).json()[
        "access_token"
    ]


def issue(auth, scopes):
    r = req(
        "auth/api-keys", auth, 201, "post", json=dict(name="isolation", scopes=scopes)
    ).json()
    return r["id"], r["api_key"]


_, admin = account()
uid, viewer = account()
assert not req("auth/me", viewer).json()["approved"]
req("bench/matrix", viewer, 403)
req(
    "admin/users/" + uid + "/access",
    admin,
    200,
    "put",
    json=dict(approved=True, allow_upload=True),
)
for module in ("bench", "polymer"):
    req(
        "admin/users/" + uid + "/modules/" + module,
        admin,
        200,
        "put",
        json=dict(role="contributor"),
    )
kid, k = issue(
    viewer,
    ["bench:upload", "polymer:upload", "polymer:download", "literature:download"],
)
_, read = issue(viewer, ["bench:read"])


def get(path):
    return req(path, viewer).json()


matrix = get("bench/matrix")
assert len(matrix["datasets"]) == 11 and len(matrix["scores"]) == 81
assert get("bench/models?limit=100")["total"] == 23
d = "bench/datasets/chempaperbench"
assert req(d, read).json()["n"] == 65
assert (
    get(d + "/questions?limit=1&offset=1&model=deepseek-v4.1-flash")["items"][0][
        "question_id"
    ]
    == "chempaperbench-row-0195"
)
r = get(d + "/questions/chempaperbench-row-0194")
assert r["evaluations"][0]["score"] == "0"
assert get(
    d
    + "/evaluations?model=deepseek-v4.1-flash&verdict="
    + r["evaluations"][0]["verdict"]
)["total"]
payload = dict(
    model_id="test",
    dataset_id="chempaperbench",
    question_id=r["question_id"],
    schema_version="1",
    idempotency_key="test",
    answer="isolated",
    score=0,
)
for key, code in [(viewer, 401), (read, 403), (k, 201), (k, 201)]:
    resp = req("bench/evaluations", key, code, "post", json=payload).json()
assert resp["idempotent"] and get("bench/submissions")["total"] == 1
req("bench/evaluations", k, 409, "post", json=dict(payload, answer="other"))
req("bench/evaluations", k, 422, "post", json=dict(payload, schema_version="x"))
print("bench matrix, answers, scopes, intake and idempotency OK")
for sample, count in [("1177116572557146", 2), ("56691", 1), ("1001830536797948", 2)]:
    root = "literature/papers/" + sample
    paper = get(root)
    result = get("literature/search?q=" + sample)
    assert result["total"] == 1
    if paper["doi"]:
        assert get("literature/search?doi=" + paper["doi"])["total"]
    files = get(root + "/files")["items"]
    assert len(files) == count
    for f in files:
        path = root + "/download/" + f["id"]
        for key, code in [("", 401), (viewer, 401), (read, 403), (k, 200)]:
            response = req(path, key, code)
        assert (
            hashlib.sha256(response.content).hexdigest()
            == response.headers["x-atlas-sha256"]
        )
        print("paper", sample, f["media_type"], len(response.content))
# Exercise first reads in an isolated catalog, not just previously cached rows.
for pid in (
    "1277462597254470",
    "1711772527259564",
    "2185748763522018",
    "2341974048009783",
    "2690305422546379",
    "5319605303132878",
):
    ids = ["pdf-" + pid] + (["md-" + pid] if pid == "2341974048009783" else [])
    for fid in ids:
        url_path = "literature/papers/" + pid + "/download/" + fid
        # A newer backup may have these sizes cached. Recreate the original
        # catalog state only inside the isolated copy selected above.
        assert app.engine.url.database == sys.argv[1]
        with app.engine.begin() as conn:
            assert (
                conn.execute(
                    app.text("""update atlas_literature.files set size=0,
                       sha256=case when media_type='text/markdown' then null else sha256 end
                       where id=:id"""),
                    dict(id=fid),
                ).rowcount
                == 1
            )
        first = req(url_path, k)
        digest = hashlib.sha256(first.content).hexdigest()
        assert first.content and req(url_path, k).content == first.content
        with app.engine.connect() as conn:
            assert tuple(
                conn.execute(
                    app.text(
                        "select size,sha256 from atlas_literature.files where id=:f"
                    ),
                    dict(f=fid),
                ).one()
            ) == (len(first.content), digest)
        print("first + repeat", fid, len(first.content), "verified")
with app.engine.begin() as conn:
    conn.execute(
        app.text(
            "insert into atlas_literature.files(id,paper_id,object_key) values ('absent','56691','absent/paper.pdf') on conflict do nothing"
        )
    )
req("literature/papers/56691/download/absent", k, 410)
with app.engine.begin() as conn:
    conn.execute(
        app.text(
            "delete from atlas_literature.files where id='absent' and object_key='absent/paper.pdf'"
        )
    )
assert (
    get("polymer/datasets")["total"] == 26
    and get("polymer/search?q=archive-documentation")["total"] == 1
)
for sample, count in [("archive-documentation", 4), ("standardized-data", 12150)]:
    path = "polymer/datasets/" + sample
    info = get(path)
    version = get(path + "/versions")["items"][0]
    assert get(path + "/versions/1")["id"] == version["id"]
    assert get("polymer/versions/" + version["id"] + "/diff")["total"] == count
    rows = get(path + "/files")
    assert rows["total"] == count
    if count == 4:
        for x in rows["items"]:
            assert "storage_path" not in x
            resp = req("polymer/files/" + x["id"] + "/download", k)
            assert hashlib.sha256(resp.content).hexdigest() == x["sha256"]
            print(x["path"], len(resp.content))
    else:
        f = get(path + "/files?studio=true")["items"][0]
        assert req("polymer/files/" + f["id"] + "/preview", k).json()["columns"]
hit = get("polymer/entities?q=Poly%28CL49-co-TOSUO4%29")
assert hit["total"] and get("polymer/entities/" + hit["items"][0]["entity_id"])["total"]
assert get("literature/categories")["total"] and get("literature/venues")["total"]
assert get("literature/papers?author=Arun&source=SPE&year=2026&kind=dual")["total"]
print("entity, evidence, filters OK")
data = b"isolated test"
obj = req(
    "polymer/uploads",
    k,
    201,
    "post",
    files={"file": ("verify.txt", data)},
    data={"dataset_id": info["id"]},
).json()
assert req("files/" + obj["file_id"], k).content == data
assert get("polymer/uploads")["total"] == 1
req("auth/api-keys/" + kid, viewer, 204, "delete")
req("files/" + obj["file_id"], k, 401)
ev = get("transfers?limit=100")["items"]
assert all(
    x["user_id"] == uid and x["completed_at"] and x["status"] != "started" for x in ev
)
assert any(
    x["module"] == "literature" and x["sha256"] and x["status"] == "completed"
    for x in ev
)
print("PG + mounted file checks passed, personal events", len(ev))

# Writes are restricted to a second, explicitly isolated Polymer database.
if app.PolymerEngine.url.database == sys.argv[1] + "_polymer":
    batch_path = "polymer/batches"
    d = get("polymer/datasets/archive-documentation")
    _, contributor = issue(viewer, ["polymer:upload"])
    _, publisher = issue(admin, ["polymer:upload"])

    def stage(name, content):
        r = req(
            "polymer/uploads",
            contributor,
            201,
            "post",
            files={"file": (name, content)},
            data={"dataset_id": d["id"]},
        ).json()
        return dict(file_id=r["file_id"], path="runs/001/" + name)

    rows = [stage("sample.csv", b"col,value\nA,42\n"), stage("other.txt", b"isolated")]
    body = dict(files=rows, base_version=d["version"], dataset_id=d["id"])
    req(batch_path, publisher, 409, "post", json=body)
    req(
        batch_path,
        contributor,
        422,
        "post",
        json=dict(body, files=[dict(rows[0], path="../sample.csv")]),
    )
    ids = [
        req(batch_path, contributor, 201, "post", json=body).json()["id"]
        for i in range(2)
    ]
    assert get(batch_path + "?dataset_id=" + d["id"])["total"] == 2
    publish = [batch_path + "/" + bid + "/publish" for bid in ids]
    req(publish[0], contributor, 403, "post")
    req(publish[0], admin, 401, "post")
    for i in range(2):
        assert req(publish[0], publisher, 200, "post").json()["version"] == "2"
    req(publish[1], publisher, 409, "post")
    req(batch_path, contributor, 409, "post", json=dict(body, base_version="2"))
    base = "polymer/datasets/archive-documentation"
    assert get(base + "/files?version=1")["total"] == 4
    assert get(base + "/files?version=2")["total"] == 6
    v = get(base + "/versions/2")
    assert get("polymer/versions/" + v["id"] + "/diff")["total"] == 2
    f = get(base + "/files?version=2&studio=true")["items"][0]
    _, key = issue(viewer, ["polymer:download"])
    endpoint = "polymer/files/" + f["id"]
    assert req(endpoint + "/preview?version=2", key).json()["rows"] == [["A", "42"]]
    assert req(endpoint + "/download?version=2", key).content == b"col,value\nA,42\n"
    req(endpoint + "/download?version=1", key, 404)
    print(
        "Isolated Polymer: upload, validate, ownership, publish, retry, stale, diff, old + new files, preview OK"
    )

"""Isolated PG acceptance for version attribution, key delivery and full cells."""

import csv, hashlib, io, os, re, secrets
from sqlalchemy.engine import make_url
from fastapi.testclient import TestClient
from sqlalchemy import select
import pyarrow as pa
import pyarrow.parquet as pq

name = make_url(os.environ["DATABASE_URL"]).database
if not (
    re.fullmatch("atlas_check[0-9]+", name)
    and make_url(os.environ["POLYMER_DATABASE_URL"]).database == name + "_polymer"
    and os.environ["ATLAS_STORAGE_ROOT"].startswith("/tmp/transfer-")
):
    raise SystemExit("requires isolated PG and storage")

import apps.api.main as app

client = TestClient(app.app, base_url="https://testserver")


def req(path, token="", method="GET", status=200, **kwargs):
    resp = client.request(
        method,
        "/api/v1/" + path,
        headers={"Authorization": "Bearer " + token, **kwargs.pop("headers", {})},
        **kwargs,
    )
    assert resp.status_code == status, (
        path,
        status,
        resp.status_code,
        resp.json().get("detail") if resp.status_code >= 400 else "",
    )
    return resp.json() if resp.content else None


def identity(label, role):
    username = label + secrets.token_hex(3)
    body = dict(
        username=username,
        email=username + "@example.invalid",
        passphrase=secrets.token_urlsafe(26),
    )
    uid = req("auth/register", "", "POST", 201, json=body)["id"]
    with app.SessionLocal.begin() as db:
        db.get(app.AccountAccess, uid).approved = True
        db.get(app.AccountAccess, uid).allow_upload = role != "viewer"
        db.scalar(
            select(app.UserModuleRole).where(
                app.UserModuleRole.user_id == uid,
                app.UserModuleRole.module == "polymer",
            )
        ).role = role
    return username, req("auth/login", "", "POST", json=body)["access_token"]


keys = []


def issue(tok, scope):
    k = req("auth/api-keys", tok, "POST", 201, json=dict(scopes=["polymer:" + scope]))
    keys.append((tok, k["id"]))
    assert secrets.compare_digest(
        req("auth/api-keys/" + k["id"] + "/reveal", tok, "POST")["api_key"],
        k["api_key"],
    )
    return k["api_key"]


def sha(data):
    return hashlib.sha256(data).hexdigest()


suffix = secrets.token_hex(3)


def publish(token, files, target="", base=""):
    spec = dict(
        module="polymer",
        base_version=base,
        target=target,
        metadata=dict(message="append")
        if target
        else dict(
            name="Studio QA " + suffix,
            slug="studio-" + suffix,
            description="isolated UI regression",
            category="test",
        ),
        files=[dict(path=k, size=len(v), sha256=sha(v)) for k, v in files.items()],
    )
    j = req(
        "uploads",
        token,
        "POST",
        201,
        headers={"Idempotency-Key": secrets.token_hex(16)},
        json=spec,
    )
    url = "uploads/" + j["id"]
    for f in j["spec"]["files"]:
        data = files[f["path"]]
        req(
            url + "/files/" + f["file_id"],
            token,
            "PATCH",
            headers={"Upload-Offset": "0", "X-Chunk-SHA256": sha(data)},
            content=data,
        )
    req(url + "/validate", token, "POST")
    req(url + "/publish", token, "POST", 403)
    return req(url + "/publish", release, "POST")["result"]["resource_id"]


long = "开头\n" + "中文测试<>&" * 310 + "\n尾部校验✓"
files = {}
cols = ["name", "value", "empty", "zero", "bool"]
for ext in ("csv", "tsv"):
    buf = io.StringIO(newline="")
    writer = csv.writer(buf, delimiter="," if ext == "csv" else "\t")
    writer.writerow(cols)
    writer.writerows([["记录", long, "", 0, "false"]] * 21)
    files["sample." + ext] = buf.getvalue().encode()
buf = io.BytesIO()
pq.write_table(
    pa.table(
        {
            k: [v] * 21
            for k, v in zip(cols + ["null"], ["记录", long, "", 0, False, None])
        }
    ),
    buf,
)
files["sample.parquet"] = buf.getvalue()
try:
    A, a = identity("AuthorA", "contributor")
    B, b = identity("ReviewerB", "admin")
    C, c = identity("ReaderC", "viewer")
    D, d = identity("AuthorD", "contributor")
    release = issue(b, "upload")
    down = issue(c, "download")
    up = issue(a, "upload")
    req("auth/api-keys/" + keys[-1][1] + "/reveal", b, "POST", 404)
    resource = publish(up, files)
    publish(issue(d, "upload"), {"next.csv": b"a,b\n1,2\n"}, resource, "1")
    path = "polymer/datasets/" + resource
    labels = {x["version"]: x["uploader"] for x in req(path + "/versions", c)["items"]}
    assert labels == {"1": A, "2": D}
    print(
        "Reader C verified distinct uploaders",
        labels,
        "published by B",
        "studio-" + suffix,
        flush=True,
    )
    for f in req(path + "/files?version=1", c)["items"]:
        url = "polymer/files/" + f["id"] + "/preview?version=1&offset=20"
        assert req(url, down)["truncated"][0][1]
        assert req(url + "&column=1", down)["value"] == long
        req(url + "&column=1", up, status=403)
        req(url + "&column=1", c, status=401)
        req(url.replace("version=1", "version=99") + "&column=1", down, status=404)
        print(
            f["path"],
            "page 2, characters",
            len(long),
            "download scope + version guard OK",
        )
finally:
    for token, kid in keys:
        req("auth/api-keys/" + kid, token, "DELETE", 204)

"""Isolated PG acceptance for direct publication, post-review, version attribution,
key delivery and full cells. Requires atlas_checkNNNN plus its _polymer sibling
and ATLAS_STORAGE_ROOT below /tmp/transfer-; migrations 001-014 must be loaded."""

import csv, hashlib, io, os, re, secrets
from sqlalchemy.engine import make_url
from fastapi.testclient import TestClient
from sqlalchemy import select, text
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
        metadata=dict(message="append", purposes=["预训练", "结构化"])
        if target
        else dict(
            name="Studio QA " + suffix + " " + secrets.token_hex(2),
            slug="studio-" + suffix + "-" + secrets.token_hex(2),
            description="isolated UI regression",
            category="test",
            tags=["研究标签", "后训练"],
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
    job = req(url, token)
    # v0.6.1: validate publishes immediately and queues a post-publication review.
    assert job["state"] == "published", job
    assert job["post_review"]["status"] == "pending", job["post_review"]
    assert all(f["verified"] for f in job["spec"]["files"])
    with app.SessionLocal() as db:
        assert (
            db.scalar(
                text(
                    "select action from dl_events where job=:j order by revision desc limit 1"
                ),
                dict(j=job["id"]),
            )
            == "autopublish"
        )
    return job["result"]["resource_id"], job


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
    release = issue(b, "admin")
    down = issue(c, "download")
    up = issue(a, "upload")
    req("auth/api-keys/" + keys[-1][1] + "/reveal", b, "POST", 404)
    resource, first = publish(up, files)
    path = "polymer/datasets/" + resource
    # Ordinary users cannot act on the post-publication review.
    req(
        "uploads/" + first["id"] + "/postapprove?revision=" + str(first["revision"]),
        up,
        "POST",
        403,
    )
    req(
        "uploads/" + first["id"] + "/postreject?revision=" + str(first["revision"]),
        up,
        "POST",
        403,
        json={"reason": "普通用户尝试复核"},
    )
    before = req(path, c)
    req(
        "uploads/" + first["id"] + "/postapprove?revision=" + str(first["revision"]),
        release,
        "POST",
    )
    approved = req("uploads/" + first["id"], a)
    # Approving afterwards must not publish a second resource or bump the version.
    assert approved["state"] == "published"
    assert approved["post_review"]["status"] == "approved"
    assert approved["result"]["resource_id"] == resource
    after = req(path, c)
    assert before["version"] == after["version"] == "1"
    publish(issue(d, "upload"), {"next.csv": b"a,b\n1,2\n"}, resource, "1")
    # Filters must intersect with research tags, and apply before pagination.
    for purpose in ["预训练", "结构化"]:
        data = req(f"polymer/datasets?purpose={purpose}&tag=研究标签&category=test&q={resource}&limit=1&formats=true", c)
        assert data["total"] == 1 and data["items"][0]["id"] == resource
        assert data["items"][0]["formats"] == ["CSV", "PARQUET", "TSV"]
    assert not req(f"polymer/datasets?purpose=后训练&q={resource}", c)["items"]
    req("polymer/datasets?purpose=unknown", c, status=422)
    own = req("jobs?mine=true&limit=3", a)["items"]
    assert len(own) == 1 and own[0]["result"]["resource_id"] == resource
    assert req("jobs?job_id=" + own[0]["id"], b)["items"]
    assert not req("jobs?mine=true&job_id=" + own[0]["id"], b)["items"]
    print("Classification, formats, ID lookup, personal jobs and admin isolation OK")
    labels = {x["version"]: x["uploader"] for x in req(path + "/versions", c)["items"]}
    assert labels == {"1": A, "2": D}
    print(
        "Reader C verified distinct uploaders",
        labels,
        "published by B",
        "studio-" + suffix,
        flush=True,
    )
    # Post-rejection: requires a reason, hides the resource and returns the job to draft.
    rejected_id, rejected = publish(up, {"reject.csv": b"id,value\n1,2\n"})
    rejected_path = "polymer/datasets/" + rejected_id
    req(rejected_path, c)
    req(
        "uploads/" + rejected["id"] + "/postreject?revision=" + str(rejected["revision"]),
        release,
        "POST",
        422,
        json={"reason": ""},
    )
    req(
        "uploads/" + rejected["id"] + "/postreject?revision=" + str(rejected["revision"]),
        release,
        "POST",
        json={"reason": "合成数据缺少来源说明"},
    )
    refused = req("uploads/" + rejected["id"], a)
    assert refused["state"] == "draft" and refused["error"] == "合成数据缺少来源说明"
    assert refused["post_review"]["status"] == "rejected"
    assert refused["post_review"]["reason"] == "合成数据缺少来源说明"
    req(rejected_path, c, status=404)
    mine = req("jobs?mine=true&job_id=" + rejected["id"], a)["items"]
    assert mine[0]["state"] == "draft" and refused["post_review"]["reason"] in mine[0]["error"]
    print("Post-publication approve/reject, reason and visibility OK")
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

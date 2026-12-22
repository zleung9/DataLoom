import base64
import csv
import json
import os
import secrets
from pathlib import Path

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from test_workspace import account
from apps.api.services import storage, keyring

KEYS = "/api/v1/auth/api-keys"


def test_private_credentials(client, monkeypatch):
    c, a = client
    _, admin, _ = account(c, "reviewer")
    uid, user, body = account(c, "author")
    access = "/api/v1/admin/users/" + uid + "/access"
    assert (
        c.put(
            access, headers=admin, json=dict(approved=True, allow_upload=False)
        ).status_code
        == 200
    )
    opt = dict(scopes=["polymer:download"])

    def issue(**kw):
        r = c.post(KEYS, headers=user, json={**opt, **kw})
        assert r.status_code == 201 and r.headers["cache-control"] == "no-store"
        return r.json()

    first, second, tmp = issue(), issue(), issue(temporary=True)
    assert first["api_key"] != second["api_key"]
    meta = c.get(KEYS, headers=user)
    assert (
        len(meta.json()) == 2
        and first["api_key"] not in meta.text
        and "ciphertext" not in meta.text
    )

    def url(k):
        return KEYS + "/" + k["id"] + "/reveal"

    for bad, status in (
        (admin, 404),
        ({"Authorization": "Bearer " + second["api_key"]}, 401),
        ({}, 401),
    ):
        assert c.post(url(first), headers=bad).status_code == status
    assert c.post(url(tmp), headers=user).status_code == 404
    http = TestClient(a.app, base_url="http://testserver")
    assert (
        http.post(
            KEYS, headers={**user, "X-Forwarded-Proto": "https"}, json=opt
        ).status_code
        == 403
    )
    assert http.post(url(first), headers=user).status_code == 403
    insecure = http.post("/api/v1/auth/login", json=body).json()["access_token"]
    assert (
        c.post(url(first), headers={"Authorization": "Bearer " + insecure}).status_code
        == 403
    )
    ring = Path(os.environ["ATLAS_KEYRING_FILE"])
    data = json.loads(ring.read_text())
    data["active"] = "v2"
    data["keys"]["v2"] = base64.b64encode(secrets.token_bytes(32)).decode()
    ring.write_text(json.dumps(data))
    from apps.api.services.rotate_keys import rotate

    assert rotate(a) == 2
    assert rotate(a) == 0
    with a.SessionLocal.begin() as db:
        k = db.get(a.ApiKey, first["id"])
        assert k.key_version == "v2" and first["api_key"] not in k.ciphertext
        assert db.get(a.ApiKey, tmp["id"]).ciphertext is None
        keyring.seal(k, keyring.open_key(k))
        assert k.key_version == "v2"
        other = db.get(a.ApiKey, second["id"])
        other.ciphertext, other.key_version = k.ciphertext, k.key_version
        with pytest.raises(HTTPException):
            keyring.open_key(other)
        other.ciphertext = other.key_version = None
    assert c.post(url(second), headers=user).status_code == 409
    assert (
        c.get(
            "/api/v1/transfers",
            headers={"Authorization": "Bearer " + second["api_key"]},
        ).status_code
        == 200
    )
    assert c.post("/api/v1/auth/logout", headers=user).status_code in (200, 204)
    assert c.post(url(first), headers=user).status_code == 401
    user = {
        "Authorization": "Bearer "
        + c.post("/api/v1/auth/login", json=body).json()["access_token"]
    }
    r = c.post(url(first), headers=user)
    assert r.headers["cache-control"] == "no-store" and secrets.compare_digest(
        r.json()["api_key"], first["api_key"]
    )
    c.put(access, headers=admin, json=dict(approved=False, allow_upload=False))
    assert c.post(url(first), headers=user).status_code == 403
    c.put(access, headers=admin, json=dict(approved=True, allow_upload=False))
    with a.SessionLocal.begin() as db:
        db.get(a.ApiKey, second["id"]).expires_at = a.utcnow()
        assert db.query(a.KeyEvent).filter_by(operation="reveal").count() == 1
    assert c.post(url(second), headers=user).status_code == 410
    monkeypatch.delenv("ATLAS_KEYRING_FILE")
    assert c.post(KEYS, headers=user, json=opt).status_code == 503
    assert c.post(url(first), headers=user).status_code == 503
    for k in (tmp, first, second):
        assert c.delete(KEYS + "/" + k["id"], headers=user).status_code == 204
    assert c.post(url(first), headers=user).status_code == 410


@pytest.mark.parametrize("ext", ["csv", "tsv", "parquet"])
def test_detail(tmp_path, ext):
    long = "前文\r\n" + '长文本<>&"中文' * 350 + "\n尾部校验✓"
    path = tmp_path / ("sample." + ext)
    names = ["a", "a", "empty", "bool", "number", "nullable"]
    if ext == "parquet":
        pa = pytest.importorskip("pyarrow")
        import pyarrow.parquet as pq

        pq.write_table(
            pa.Table.from_arrays(
                [pa.array([v] * 21) for v in ("短", long, "", False, 0, None)],
                names=names,
            ),
            path,
        )
    else:
        with path.open("w", newline="") as f:
            writer = csv.writer(f, delimiter="," if ext == "csv" else "\t")
            writer.writerow(names)
            writer.writerows([["短", long, "", "false", "0"]] * 21)
    data = json.loads(storage.preview(path, 20))
    assert data["truncated"] == [[False, True, False, False, False, False]]
    assert data["rows"][0] == [
        "短",
        long[:500],
        "",
        False if ext == "parquet" else "false",
        "0",
        None,
    ]
    assert json.loads(storage.preview(path, 20, column=1))["value"] == long
    assert json.loads(storage.preview(path, 20, column=0))["value"] == "短"
    for row, col in [(21, 0), (0, -1), (0, 6)]:
        with pytest.raises(HTTPException):
            storage.preview(path, row, column=col)

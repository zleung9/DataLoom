import io


def register_and_login(client):
    response = client.post("/api/v1/auth/register", json={"username": "alice", "email": "alice@example.org", "passphrase": "a-long-development-passphrase"})
    assert response.status_code == 201, response.text
    response = client.post("/api/v1/auth/login", json={"username": "alice", "passphrase": "a-long-development-passphrase"})
    assert response.status_code == 200, response.text
    return response.json()["access_token"]


def test_api_key_scoped_upload_download_and_audit(client):
    c, _ = client
    session = register_and_login(c)
    response = c.post("/api/v1/auth/api-keys", headers={"Authorization": f"Bearer {session}"}, json={"name": "integration", "scopes": ["polymer:read", "polymer:upload", "polymer:download"]})
    assert response.status_code == 201, response.text
    api_key = response.json()["api_key"]

    response = c.post("/api/v1/data/polymer/dataset/demo", headers={"Authorization": f"Bearer {api_key}"}, files={"file": ("sample.txt", io.BytesIO(b"atlas-data"), "text/plain")})
    assert response.status_code == 201, response.text
    file_id = response.json()["file_id"]
    assert len(response.json()["sha256"]) == 64

    response = c.get(f"/api/v1/files/{file_id}", headers={"Authorization": f"Bearer {api_key}"})
    assert response.status_code == 200
    assert response.content == b"atlas-data"
    assert response.headers["x-atlas-sha256"]

    response = c.get("/api/v1/transfers", headers={"Authorization": f"Bearer {api_key}"})
    assert response.status_code == 200
    assert [row["operation"] for row in response.json()] == ["download", "upload"]
    assert all(row["status"] == "completed" for row in response.json())


def test_upload_requires_api_key_and_scope(client):
    c, _ = client
    session = register_and_login(c)
    response = c.post("/api/v1/auth/api-keys", headers={"Authorization": f"Bearer {session}"}, json={"name": "read-only", "scopes": ["polymer:read"]})
    api_key = response.json()["api_key"]
    response = c.post("/api/v1/data/polymer/dataset/demo", headers={"Authorization": f"Bearer {api_key}"}, files={"file": ("sample.txt", b"atlas-data", "text/plain")})
    assert response.status_code == 403


def test_key_plaintext_is_not_returned_from_list(client):
    c, _ = client
    session = register_and_login(c)
    created = c.post("/api/v1/auth/api-keys", headers={"Authorization": f"Bearer {session}"}, json={"name": "key", "scopes": ["bench:read"]}).json()
    rows = c.get("/api/v1/auth/api-keys", headers={"Authorization": f"Bearer {session}"}).json()
    assert rows[0]["id"] == created["id"] and "prefix" not in rows[0] and "name" not in rows[0]
    assert "api_key" not in rows[0]


def test_module_index_is_unified(client):
    c, _ = client
    assert [row["id"] for row in c.get("/api/v1/modules").json()["modules"]] == ["bench", "literature", "polymer"]


def test_portal_home_is_available(client):
    c, _ = client
    response = c.get("/")
    assert response.status_code == 200
    assert "<title>DataLoom</title>" in response.text
    for asset in ("home.js", "home.css", "logo.svg"):
        assert f"/static/{asset}" in response.text
        assert c.get(f"/static/{asset}").status_code == 200

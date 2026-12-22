import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'atlas.db'}")
    monkeypatch.delenv("POLYMER_DATABASE_URL", raising=False)
    monkeypatch.setenv("ATLAS_STORAGE_ROOT", str(tmp_path / "storage"))
    # Import after environment setup so this test never touches a developer DB.
    import importlib
    import apps.api.main as api

    importlib.reload(api)
    import json, base64, secrets

    ring = tmp_path / "ring.json"
    ring.write_text(
        json.dumps(
            {
                "active": "v1",
                "keys": {"v1": base64.b64encode(secrets.token_bytes(32)).decode()},
            }
        )
    )
    monkeypatch.setenv("ATLAS_KEYRING_FILE", str(ring))
    return TestClient(api.app, base_url="https://testserver"), api

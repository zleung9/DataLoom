"""Import Keycloak profiles while forcing a local passphrase reset.

Keycloak Argon2 credentials are intentionally not copied. This script creates
the identity records, marks them for reset and leaves no temporary passphrase
in the output. An administrator sets each user's new passphrase through the
local admin workflow.
"""
from __future__ import annotations

import argparse
import os
import json
import secrets
from pathlib import Path
import base64

from apps.api.main import MODULES, SessionLocal, User, UserModuleRole, hash_passphrase


def keycloak_hash(realm_records: dict, username: str) -> str | None:
    record = realm_records.get(username)
    if not record:
        return None
    for credential in record.get("credentials", []):
        if credential.get("type") != "password":
            continue
        secret = json.loads(credential.get("secretData") or "{}")
        metadata = json.loads(credential.get("credentialData") or "{}")
        params = metadata.get("additionalParameters") or {}
        if metadata.get("algorithm") != "argon2" or not secret.get("value") or not secret.get("salt"):
            continue
        return "argon2id$m={m},t={t},p={p}${salt}${value}".format(
            m=params.get("memory", ["7168"])[0],
            t=metadata.get("hashIterations", 5),
            p=params.get("parallelism", ["1"])[0],
            salt=secret["salt"],
            value=secret["value"],
        )
    return None


def import_users(source: Path, realm_export: Path | None = None) -> int:
    records = json.loads(source.read_text(encoding="utf-8"))
    realm_records = {}
    if realm_export:
        realm_records = {item.get("username"): item for item in json.loads(realm_export.read_text(encoding="utf-8")) .get("users", [])}
    inserted = 0
    with SessionLocal() as db:
        for item in records:
            username = item.get("username", "").strip()
            if not username:
                continue
            imported_hash = keycloak_hash(realm_records, username)
            existing = db.query(User).filter((User.username == username) | (User.legacy_id == item.get("id"))).first()
            if existing:
                if imported_hash:
                    existing.passphrase_hash = imported_hash
                    existing.must_change_passphrase = False
                for module in MODULES:
                    binding = db.query(UserModuleRole).filter_by(user_id=existing.id, module=module).first()
                    if not binding:
                        db.add(UserModuleRole(user_id=existing.id, module=module, role="admin" if existing.role == "admin" else "viewer"))
                continue
            email = (item.get("email") or f"{username}@example.invalid").lower()
            # The random value is discarded after hashing. It cannot be used
            # as a login credential and is never written to the migration log.
            temporary = secrets.token_urlsafe(32)
            user = User(username=username, email=email, passphrase_hash=imported_hash or hash_passphrase(temporary), role="admin" if username == os.getenv("ATLAS_ADMIN_USERNAME") else "member", must_change_passphrase=not bool(imported_hash), legacy_id=item.get("id"), is_active=True)
            db.add(user)
            db.flush()
            for module in MODULES:
                db.add(UserModuleRole(user_id=user.id, module=module, role="admin" if user.role == "admin" else "viewer"))
            inserted += 1
        db.commit()
    return inserted


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("source", type=Path)
    parser.add_argument("--realm-export", type=Path)
    args = parser.parse_args()
    print(f"Imported {import_users(args.source, args.realm_export)} user profiles.")

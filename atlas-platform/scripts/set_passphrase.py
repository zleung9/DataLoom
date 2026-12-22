"""Set a local passphrase during the Keycloak-to-Atlas migration."""
from __future__ import annotations

import argparse
import getpass

from apps.api.main import SessionLocal, User, hash_passphrase


def set_passphrase(username: str, value: str) -> None:
    with SessionLocal() as db:
        user = db.query(User).filter_by(username=username).first()
        if not user:
            raise SystemExit(f"Unknown user: {username}")
        user.passphrase_hash = hash_passphrase(value)
        user.must_change_passphrase = False
        db.commit()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("username")
    parser.add_argument("--passphrase")
    args = parser.parse_args()
    value = args.passphrase or getpass.getpass("New passphrase: ")
    if len(value) < 12:
        raise SystemExit("Passphrase must contain at least 12 characters")
    set_passphrase(args.username, value)
    print(f"Updated passphrase for {args.username}")

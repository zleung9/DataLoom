"""Rewrap existing personal secrets after provisioning a new active key."""

from sqlalchemy import select
from . import keyring


def rotate(api):
    version, _ = keyring.load()
    count = 0
    with api.SessionLocal.begin() as db:
        query = (
            select(api.ApiKey)
            .where(
                api.ApiKey.purpose == "personal",
                api.ApiKey.ciphertext.is_not(None),
                api.ApiKey.key_version != version,
            )
            .with_for_update()
        )
        for key in db.scalars(query):
            raw = keyring.open_key(key)
            if api.hash_secret(raw) != key.secret_hash:
                raise ValueError("Key integrity check failed")
            keyring.seal(key, raw)
            if key.key_version != version or keyring.open_key(key) != raw:
                raise ValueError("Keyring changed during rotation")
            count += 1
    return count


if __name__ == "__main__":
    from apps.api import main

    print("Rewrapped", rotate(main))

"""Versioned AES-GCM envelopes. The operator provisions the keyring separately."""

import base64
import json
import os
import secrets
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi import HTTPException


def load(version=None):
    try:
        data = json.loads(Path(os.environ["ATLAS_KEYRING_FILE"]).read_text())
        version = version or data["active"]
        if not isinstance(version, str) or not 1 <= len(version) <= 40:
            raise ValueError
        key = base64.b64decode(data["keys"][version], validate=True)
        if len(key) != 32:
            raise ValueError
        return version, AESGCM(key)
    except (OSError, KeyError, ValueError, TypeError):
        raise HTTPException(
            503, "个人密钥主密钥未配置或版本不可用，请联系管理员"
        ) from None


def context(key):
    return json.dumps(
        ["atlas-key-v1", key.key_version, key.id, key.user_id, key.secret_hash]
    ).encode()


def seal(key, raw):
    key.key_version, cipher = load()
    nonce = secrets.token_bytes(12)
    key.ciphertext = base64.b64encode(
        nonce + cipher.encrypt(nonce, raw.encode(), context(key))
    ).decode()


def open_key(key):
    if not key.ciphertext or not key.key_version:
        raise HTTPException(409, "旧密钥无法回看，请主动换发")
    _, cipher = load(key.key_version)
    try:
        data = base64.b64decode(key.ciphertext, validate=True)
        return cipher.decrypt(data[:12], data[12:], context(key)).decode()
    except (ValueError, InvalidTag):
        raise HTTPException(503, "密钥完整性校验失败，请联系管理员") from None

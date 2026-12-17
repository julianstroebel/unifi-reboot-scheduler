"""Encryption of stored UniFi API keys (Fernet, key derived from SECRET_KEY)."""
from __future__ import annotations

import base64
import hashlib

from cryptography.fernet import Fernet, InvalidToken

from . import config

_fernet: Fernet | None = None


def _f() -> Fernet:
    global _fernet
    if _fernet is None:
        digest = hashlib.sha256(("unifi-reboot-scheduler:" + config.secret_key()).encode()).digest()
        _fernet = Fernet(base64.urlsafe_b64encode(digest))
    return _fernet


def encrypt(plain: str) -> str:
    return _f().encrypt(plain.encode()).decode()


class DecryptError(Exception):
    pass


def decrypt(token: str) -> str:
    try:
        return _f().decrypt(token.encode()).decode()
    except InvalidToken as exc:
        raise DecryptError(
            "API-Key kann nicht entschlüsselt werden (wurde SECRET_KEY geändert?). Bitte Key neu eintragen."
        ) from exc

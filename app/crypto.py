"""Encryption at rest for personal data and TMS keys."""

import hashlib
import hmac
import json
import os
from pathlib import Path

from cryptography.fernet import Fernet


class Cipher:
    def __init__(self, key: str | bytes):
        raw = key.encode() if isinstance(key, str) else key
        self._fernet = Fernet(raw)
        self._mac_key = hashlib.sha256(b"resq-mac:" + raw).digest()

    @classmethod
    def load(cls, secret_key: str, db_path: str) -> "Cipher":
        if secret_key:
            return cls(secret_key)
        path = Path(f"{db_path}.key")
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            return cls(path.read_bytes().strip())
        with os.fdopen(fd, "wb") as handle:
            key = Fernet.generate_key()
            handle.write(key)
        return cls(key)

    def seal(self, value) -> bytes:
        return self._fernet.encrypt(json.dumps(value, ensure_ascii=False).encode())

    def open(self, blob: bytes):
        return json.loads(self._fernet.decrypt(blob))

    def tag(self, value: str) -> str:
        """Stable, non-reversible identifier for a secret."""
        return hmac.new(self._mac_key, value.encode(), hashlib.sha256).hexdigest()[:16]

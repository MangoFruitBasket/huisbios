"""New versions of the Android app, for the phones that have it already.

They come along with the server, in app.bin. That file is encrypted: the repository is public and the app holds the
address of your server. tools/pack_app.py makes it. Your own server opens it with the code you enter once in Settings.
What it holds is signed as well, so a phone only takes an update that was made with the same key as the app it has.
"""
from __future__ import annotations

import json
import os
from base64 import urlsafe_b64decode
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .diary import note
from .store import Store

KEY = "app_update_key"


def lock(about: dict, apk: bytes, code: str) -> bytes:
    nonce = os.urandom(12)
    return nonce + AESGCM(unb64(code)).encrypt(nonce, json.dumps(about).encode() + b"\n" + apk, None)


def unlock(data: bytes, code: str) -> tuple[dict, bytes]:
    """ValueError when the code doesn't belong to this file."""
    try:
        about, apk = AESGCM(unb64(code)).decrypt(data[:12], data[12:], None).split(b"\n", 1)
    except InvalidTag:
        raise ValueError("another code") from None
    return json.loads(about), apk


def unb64(code: str) -> bytes:
    raw = urlsafe_b64decode(code.strip() + "=" * (-len(code.strip()) % 4))
    if len(raw) != 32:
        raise ValueError("not a code")
    return raw


class PhoneApp:
    def __init__(self, store: Store):
        self.store = store
        self.file = Path(os.environ.get("APP_FILE") or Path(__file__).with_name("app.bin"))
        self.seen: tuple | None = None
        self.now: tuple[dict, bytes] | None = None

    def there(self) -> bool:
        return self.file.is_file()

    def newest(self) -> tuple[dict, bytes] | None:
        """{"code": 6, "name": "1.5"} and the app itself. None without a file or the right code."""
        code = self.store.get(KEY)
        if not code or not self.there():
            return None
        seen = (code, self.file.stat().st_mtime_ns)
        if seen != self.seen:
            try:
                self.now = unlock(self.file.read_bytes(), code)
            except ValueError as e:
                self.now = None
                note.failed("app update", e)
            self.seen = seen
        return self.now

    def about(self) -> dict | None:
        return (self.newest() or (None,))[0]

    def use(self, code: str) -> None:
        unlock(self.file.read_bytes(), code)
        self.store.put(KEY, code.strip())

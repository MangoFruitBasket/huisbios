"""Notifications for the Android app: a request was accepted, declined or is ready to watch, for the admins: a new one came in,
and for the owner: downloading or filing stands still.

They go straight from here to Google's push service, encrypted for one phone (web push, RFC 8291 and 8292),
so Google can't read them and no account with Google is needed.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import ipaddress
import json
import os
import secrets
import struct
import time
from urllib.parse import urlsplit

import httpx
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .diary import note
from .connectors import ConnectorError
from .phoneapp import PhoneApp
from .store import Store

SERVICE = "https://fcm.googleapis.com/"     # nothing else, or a friend could make this server call any address
CURVE = ec.SECP256R1()
KEEP = 2 * 86400        # how long Google holds a message for a phone that is off
WAIT = (5, 60, 600)     # seconds before trying again


def b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def point(key) -> bytes:
    return key.public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)


def read_key(p256dh: str, auth: str):
    """The phone's key. ValueError when it isn't one."""
    secret = unb64(auth)
    if len(secret) != 16:
        raise ValueError("auth")
    return ec.EllipticCurvePublicKey.from_encoded_point(CURVE, unb64(p256dh)), secret


def encrypt(message: bytes, p256dh: str, auth: str, own=None, salt: bytes | None = None) -> bytes:
    theirs, secret = read_key(p256dh, auth)
    own, salt = own or ec.generate_private_key(CURVE), salt or os.urandom(16)

    def derive(salt: bytes, key: bytes, info: bytes, length: int) -> bytes:       # HKDF, one block is enough
        return hmac.digest(hmac.digest(salt, key, "sha256"), info + b"\1", "sha256")[:length]
    mine = point(own.public_key())
    shared = derive(secret, own.exchange(ec.ECDH(), theirs), b"WebPush: info\0" + point(theirs) + mine, 32)
    key = derive(salt, shared, b"Content-Encoding: aes128gcm\0", 16)
    nonce = derive(salt, shared, b"Content-Encoding: nonce\0", 12)
    return salt + struct.pack(">IB", 4096, len(mine)) + mine + AESGCM(key).encrypt(nonce, message + b"\2", None)


def private(url: str) -> bool:
    """Is this an address inside your home or your own VPN?"""
    try:
        parts = urlsplit(url)
        host, ok = parts.hostname or "", parts.scheme in ("http", "https") and (parts.port or True)
    except ValueError:
        return False
    try:
        ip = ipaddress.IPv4Address(host)
    except ValueError:      # a name
        return bool(ok and host) and ":" not in host and ("." not in host or host.endswith((".ts.net", ".local", ".lan", ".home.arpa")))
    return bool(ok) and any(ip in ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10"))


class Push:
    def __init__(self, store: Store, requests):
        self.store, self.requests = store, requests
        self.busy: set[asyncio.Task] = set()
        saved = store.get("push_key")
        if not saved:
            store.put("push_key", saved := b64(ec.generate_private_key(CURVE).private_numbers().private_value.to_bytes(32)))
        self.key = ec.derive_private_key(int.from_bytes(unb64(saved)), CURVE)
        self.public = b64(point(self.key.public_key()))
        self.app = PhoneApp(store)
        requests.push = self
        self.main_admin()

    # the phones
    def add(self, session: str, endpoint: str, p256dh: str, auth: str) -> None:
        """Belongs to a login: logging out, blocking or removing someone ends the notifications too."""
        self.store.run("INSERT INTO phones VALUES (?,?,?,?) ON CONFLICT(endpoint) DO UPDATE SET session=excluded.session, "
                       "p256dh=excluded.p256dh, auth=excluded.auth", endpoint, session, p256dh, auth)

    def admin(self, user_id: int) -> dict | None:
        """Where the admin part is, only for an account that is admin."""
        addresses = self.store.get("admin_addresses", [])
        if not addresses or not self.store.one("SELECT 1 FROM admins WHERE user_id=?", user_id):
            return None
        return {"addresses": addresses, "key": self.home_key()}

    def main_admin(self) -> int | None:
        """The owner's login has no phone of its own. Its notifications go to the first account that was made admin."""
        admins = [a["user_id"] for a in self.store.all("SELECT user_id FROM admins")]
        now = self.store.get("main_admin")
        if now not in admins:           # never guess between several people
            now = admins[0] if len(admins) == 1 else None
            self.store.put("main_admin", now)
        return now

    def home_key(self) -> str:
        key = self.store.get("home_key")
        if not key:
            self.store.put("home_key", key := secrets.token_hex(32))
        return key

    def prove(self, nonce: str) -> str:
        """Shows the app that this is your server, and not another device with the same address on someone else's Wi-Fi."""
        return hmac.new(bytes.fromhex(self.home_key()), nonce.encode(), hashlib.sha256).hexdigest()

    # sending
    def tell(self, request_id: int, what: str, but: int | None = None, **more) -> None:
        r = self.store.one("SELECT title FROM requests WHERE id=?", request_id)
        phones = self.store.all("SELECT f.* FROM phones f JOIN sessions s ON s.token=f.session JOIN request_people p ON p.user_id=s.user_id "
                                "WHERE p.request_id=? AND s.expires>? AND s.user_id IS NOT ?", request_id, time.time(), but)
        self.spread(phones, {"what": what, "title": r["title"], "id": request_id} | more)

    def own_phones(self) -> list[dict]:
        """Of the account that hears about the server: the first that was made admin."""
        return self.store.all("SELECT f.* FROM phones f JOIN sessions s ON s.token=f.session WHERE s.expires>? AND s.user_id=?",
                              time.time(), self.main_admin())

    def alert(self, code: str) -> bool:
        """Something stands still, see inbox.py. The app has the words. False when there is no phone to tell."""
        phones = self.own_phones()
        self.spread(phones, {"what": "alert", "code": code})
        return bool(phones)

    def spread(self, phones: list[dict], message: dict) -> None:
        for phone in phones:
            task = asyncio.create_task(self.send(phone, message))
            self.busy.add(task)
            task.add_done_callback(self.busy.discard)

    def signature(self) -> str:
        part = lambda x: b64(json.dumps(x).encode())
        text = part({"typ": "JWT", "alg": "ES256"}) + "." + part(
            {"aud": SERVICE.rstrip("/"), "exp": int(time.time()) + 12 * 3600, "sub": "mailto:huisbios@example.com"})
        r, s = decode_dss_signature(self.key.sign(text.encode(), ec.ECDSA(hashes.SHA256())))
        return f"vapid t={text}.{b64(r.to_bytes(32) + s.to_bytes(32))}, k={self.public}"

    async def send(self, phone: dict, message: dict) -> bool:
        for wait in (*WAIT, None):
            try:
                body = encrypt(json.dumps(message).encode(), phone["p256dh"], phone["auth"])
                async with httpx.AsyncClient(timeout=20) as web:
                    r = await web.post(phone["endpoint"], content=body, headers={
                        "Authorization": self.signature(), "Content-Encoding": "aes128gcm", "TTL": str(KEEP), "Urgency": "high"})
                if r.is_success:
                    return True
                if r.status_code in (404, 410):         # the app was removed from this phone
                    self.store.run("DELETE FROM phones WHERE endpoint=?", phone["endpoint"])
                    return False
                if r.status_code != 429 and r.status_code < 500:
                    note("notification refused", status=r.status_code)
                    return False
            except httpx.HTTPError as e:
                note.seldom("push", 3600, "notification not sent", error=type(e).__name__)
            except ValueError as e:
                note.failed("notification", e)
                return False
            if wait is None:
                return False
            await asyncio.sleep(wait)

    # when to send
    def asked(self, request_id: int, by: dict) -> None:
        """For the admins: someone asks for something. Also reaches the phone when it can't open the admin part right now."""
        r = self.store.one("SELECT title FROM requests WHERE id=? AND status='pending'", request_id)
        if r:           # otherwise it was approved automatically
            self.spread(self.store.all("SELECT f.* FROM phones f JOIN sessions s ON s.token=f.session JOIN admins a ON a.user_id=s.user_id "
                                       "WHERE s.expires>? AND s.user_id!=?", time.time(), by["id"]),
                        {"what": "asked", "title": r["title"], "id": request_id, "who": by["name"]})

    def accepted(self, request_id: int, by: int | None = None) -> None:
        """by: whoever asked just now and was approved automatically, who doesn't need to hear it."""
        self.store.run("INSERT OR REPLACE INTO told VALUES (?,'accepted')", request_id)
        self.tell(request_id, "accepted", by)

    def declined(self, request_id: int, reason: str) -> None:
        self.tell(request_id, "declined", reason=reason)

    def added(self, user: dict, kind: str, ref: str) -> None:
        """An admin added this in the admin part, without a request."""
        self.store.run("INSERT OR REPLACE INTO added (user_id,kind,ref,created) VALUES (?,?,?,?)", user["id"], kind, ref, time.time())

    async def look_added(self) -> None:
        """A film is told once. A series stays: each season is told once, when all of it that was on TV is there."""
        rows = self.store.all("SELECT a.*, u.role FROM added a JOIN users u ON u.id=a.user_id")
        for kind in {r["kind"] for r in rows}:
            try:
                known = {t.ref: t for t in await self.requests.hub.titles(kind)}
            except ConnectorError:
                continue
            for r in (r for r in rows if r["kind"] == kind):
                t, told, more = known.get(r["ref"]), json.loads(r["told"]), {}
                if not t:
                    if time.time() - r["created"] > 600:            # removed again
                        self.store.run("DELETE FROM added WHERE id=?", r["id"])
                    continue
                if kind == "series":
                    new = [s["number"] for s in t.seasons if s["number"] and s["number"] not in told and s["have"]
                           and (s["have"] >= s["total"] or t.have >= t.total)]
                    if not new:
                        continue
                    more = {"seasons": new}
                    self.store.run("UPDATE added SET told=? WHERE id=?", json.dumps(told + new), r["id"])
                elif t.state == "available":
                    self.store.run("DELETE FROM added WHERE id=?", r["id"])
                else:
                    continue
                self.spread(self.store.all("SELECT f.* FROM phones f JOIN sessions s ON s.token=f.session WHERE s.expires>? AND s.user_id=?",
                                           time.time(), self.main_admin() if r["role"] == "owner" else r["user_id"]),
                            {"what": "ready", "title": t.title, "id": -r["id"]} | more)

    async def look(self) -> None:
        """Is something that was accepted ready by now?"""
        if not self.store.one("SELECT 1 FROM requests r LEFT JOIN told t ON t.request_id=r.id "
                              "WHERE r.status='approved' AND (t.what IS NULL OR t.what='accepted')"):
            return
        told = {t["request_id"]: t["what"] for t in self.store.all("SELECT * FROM told")}
        for r in await self.requests.listing():
            before, ready = told.get(r["id"]), r["progress"] == "available"
            if r["status"] != "approved" or r["progress"] == "approved" or before == "ready":
                continue            # "approved" here means that the library doesn't answer
            if ready:
                self.store.run("INSERT OR REPLACE INTO told VALUES (?,'ready')", r["id"])
                if before:          # requests from before this existed are only written down
                    self.tell(r["id"], "ready")
            elif not before:
                self.store.run("INSERT INTO told VALUES (?,'accepted')", r["id"])

    async def keep(self) -> None:
        while True:
            try:
                await self.look()
                await self.look_added()
            except Exception as e:
                note.failed("notifications", e)
            await asyncio.sleep(120)

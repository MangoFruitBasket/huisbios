"""Everything the app itself remembers, in one SQLite file."""
from __future__ import annotations

import hashlib
import json
import os
import secrets
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS users (
  id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE COLLATE NOCASE, password TEXT NOT NULL,
  role TEXT NOT NULL CHECK (role IN ('owner','friend')), active INTEGER NOT NULL DEFAULT 1,
  auto_approve INTEGER NOT NULL DEFAULT 0, weekly_limit INTEGER NOT NULL DEFAULT 5, created REAL NOT NULL);
CREATE TABLE IF NOT EXISTS sessions (
  token TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, expires REAL NOT NULL);
CREATE TABLE IF NOT EXISTS invites (
  code TEXT PRIMARY KEY, note TEXT NOT NULL DEFAULT '', auto_approve INTEGER NOT NULL DEFAULT 0,
  weekly_limit INTEGER NOT NULL DEFAULT 5, expires REAL NOT NULL);
CREATE TABLE IF NOT EXISTS requests (
  id INTEGER PRIMARY KEY, kind TEXT NOT NULL, ref TEXT NOT NULL, title TEXT NOT NULL, year INTEGER,
  poster TEXT, overview TEXT NOT NULL DEFAULT '', scope TEXT NOT NULL DEFAULT 'all',
  status TEXT NOT NULL DEFAULT 'pending', reason TEXT NOT NULL DEFAULT '', created REAL NOT NULL, decided REAL);
CREATE TABLE IF NOT EXISTS request_people (
  request_id INTEGER NOT NULL REFERENCES requests(id) ON DELETE CASCADE,
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, created REAL NOT NULL,
  PRIMARY KEY (request_id, user_id));
CREATE TABLE IF NOT EXISTS phones (
  endpoint TEXT PRIMARY KEY, session TEXT NOT NULL REFERENCES sessions(token) ON DELETE CASCADE,
  p256dh TEXT NOT NULL, auth TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS told (
  request_id INTEGER PRIMARY KEY REFERENCES requests(id) ON DELETE CASCADE, what TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS watched (
  request_id INTEGER NOT NULL, user_id INTEGER NOT NULL, done REAL NOT NULL, have INTEGER,
  PRIMARY KEY (request_id, user_id),
  FOREIGN KEY (request_id, user_id) REFERENCES request_people(request_id, user_id) ON DELETE CASCADE);
CREATE TABLE IF NOT EXISTS decided (ref TEXT PRIMARY KEY, at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS views (
  who TEXT NOT NULL COLLATE NOCASE, ref TEXT NOT NULL, season INTEGER NOT NULL, episode INTEGER NOT NULL, at REAL NOT NULL,
  player TEXT NOT NULL, PRIMARY KEY (ref, season, episode, who, player));
CREATE TABLE IF NOT EXISTS admins (user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE);
CREATE TABLE IF NOT EXISTS added (
  id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, kind TEXT NOT NULL, ref TEXT NOT NULL,
  created REAL NOT NULL, told TEXT NOT NULL DEFAULT '[]', UNIQUE (user_id, ref));
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY, at REAL NOT NULL, what TEXT NOT NULL, kind TEXT NOT NULL, title TEXT NOT NULL, n INTEGER NOT NULL, size INTEGER NOT NULL, source TEXT NOT NULL,
  protocol TEXT NOT NULL, release TEXT NOT NULL, why TEXT NOT NULL, app TEXT NOT NULL, key TEXT UNIQUE, job TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS events_at ON events(at);
CREATE INDEX IF NOT EXISTS events_job ON events(job) WHERE job!='';
-- of a download: why that release was taken
CREATE TABLE IF NOT EXISTS picks (event INTEGER PRIMARY KEY REFERENCES events(id) ON DELETE CASCADE, data TEXT NOT NULL);
CREATE UNIQUE INDEX IF NOT EXISTS one_open_request ON requests(ref) WHERE status IN ('pending','working');
"""


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    key = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1)
    return f"{salt.hex()}${key.hex()}"


def check_password(password: str, stored: str) -> bool:
    salt, key = stored.split("$")
    got = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=2**14, r=8, p=1)
    return secrets.compare_digest(got.hex(), key)


# checked when a name doesn't exist, so a wrong name takes as long as a wrong password
NOBODY = hash_password(secrets.token_hex(16))


def digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class Store:
    def __init__(self, folder: str | Path):
        Path(folder).mkdir(parents=True, exist_ok=True)
        path = Path(folder) / "huisbios.db"
        # the file holds API keys: readable by this user only
        os.close(os.open(path, os.O_CREAT | os.O_RDWR, 0o600))
        self.db = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        # one connection, shared by the event loop and the login threads
        self.lock = threading.RLock()
        self.db.executescript("PRAGMA journal_mode=WAL; PRAGMA foreign_keys=ON;" + SCHEMA)
        if "door" not in {c["name"] for c in self.all("PRAGMA table_info(sessions)")}:       # from before friends could be admin
            self.db.execute("ALTER TABLE sessions ADD COLUMN door TEXT NOT NULL DEFAULT ''")
        if "lang" not in {c["name"] for c in self.all("PRAGMA table_info(users)")}:          # empty: the same as the device
            self.db.execute("ALTER TABLE users ADD COLUMN lang TEXT NOT NULL DEFAULT ''")
        if "airing" not in {c["name"] for c in self.all("PRAGMA table_info(requests)")}:     # of a series: ended, continuing and so on
            self.db.execute("ALTER TABLE requests ADD COLUMN airing TEXT")
        # a restart in the middle of an approval puts the request back in line
        self.db.execute("UPDATE requests SET status='pending' WHERE status='working'")

    @contextmanager
    def transaction(self):
        with self.lock:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                yield
            except BaseException:
                self.db.execute("ROLLBACK")
                raise
            self.db.execute("COMMIT")

    def all(self, sql: str, *args) -> list[dict]:
        with self.lock:
            return [dict(r) for r in self.db.execute(sql, args)]

    def one(self, sql: str, *args) -> dict | None:
        with self.lock:
            r = self.db.execute(sql, args).fetchone()
        return dict(r) if r else None

    def run(self, sql: str, *args) -> sqlite3.Cursor:
        with self.lock:
            return self.db.execute(sql, args)

    # settings
    def get(self, key: str, default=None):
        r = self.one("SELECT value FROM settings WHERE key=?", key)
        return json.loads(r["value"]) if r else default

    def put(self, key: str, value) -> None:
        self.run("INSERT INTO settings VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                 key, json.dumps(value))

    # people
    def add_user(self, name: str, password: str, role: str, auto_approve=False, weekly_limit=5) -> int:
        return self.run("INSERT INTO users (name,password,role,auto_approve,weekly_limit,created) VALUES (?,?,?,?,?,?)",
                        name, hash_password(password), role, int(auto_approve), weekly_limit, time.time()).lastrowid

    def login(self, name: str, password: str, role: str) -> dict | None:
        """role is the side someone wants in: a friend you made admin can log in to both, with the same password."""
        u = self.one("SELECT * FROM users WHERE name=? AND active=1 AND (role=? OR ?='owner' AND id IN (SELECT user_id FROM admins))",
                     name, role, role)
        ok = check_password(password, u["password"] if u else NOBODY)
        return u if u and ok else None

    def open_session(self, user_id: int, days: int, door: str) -> str:
        self.run("DELETE FROM sessions WHERE expires<?", time.time())
        token = secrets.token_urlsafe(32)
        self.run("INSERT INTO sessions (token,user_id,expires,door) VALUES (?,?,?,?)", digest(token), user_id, time.time() + days * 86400, door)
        return token

    def session_user(self, token: str | None, role: str) -> dict | None:
        if not token:
            return None
        return self.one("SELECT u.* FROM sessions s JOIN users u ON u.id=s.user_id "
                        "WHERE s.token=? AND s.expires>? AND u.active=1 AND (s.door=? OR s.door='' AND u.role=?) "
                        # looked up every time: who isn't admin any more is out at once
                        "AND (u.role=? OR ?='owner' AND u.id IN (SELECT user_id FROM admins))",
                        digest(token), time.time(), role, role, role, role)

    def close_session(self, token: str | None) -> None:
        if token:
            self.run("DELETE FROM sessions WHERE token=?", digest(token))

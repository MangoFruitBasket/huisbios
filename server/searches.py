"""What every search for a film or episode came to, kept so that it can be looked back on in the app."""
from __future__ import annotations

import json
import time
from collections import Counter
from contextvars import ContextVar

from .store import Store

KEEP = 50               # per film or episode
# What started a search: Thuisbios itself, you with a button, the list to choose from, or something among the newest uploads
HOW: ContextVar[str] = ContextVar("how", default="itself")


async def started_by(how: str, work):
    before = HOW.set(how)
    try:
        return await work
    finally:
        HOW.reset(before)


class Searches:
    """state is taken, trial (would have been taken), unsuitable, nothing, later (couldn't be done, comes back by itself) or shown (only a list for you)."""

    def __init__(self, store: Store, table: str, parent: str):
        self.store, self.table, self.parent = store, table, parent
        with store.lock:
            store.db.executescript(f"""CREATE TABLE IF NOT EXISTS {table} (
  id INTEGER PRIMARY KEY, item INTEGER NOT NULL REFERENCES {parent}(id) ON DELETE CASCADE, created REAL NOT NULL, how TEXT NOT NULL, state TEXT NOT NULL, found INTEGER, fits INTEGER,
  release TEXT NOT NULL DEFAULT '', source TEXT NOT NULL DEFAULT '', why TEXT NOT NULL DEFAULT '[]', errors TEXT NOT NULL DEFAULT '[]', times INTEGER NOT NULL DEFAULT 1);
CREATE INDEX IF NOT EXISTS {table}_item ON {table}(item, id);""")

    def add(self, item: int, state: str, choices=(), errors=(), row: dict | None = None, how: str = "") -> None:
        """choices are the releases of this film or episode, best first; row is the one it is about."""
        why = Counter(c.why[0] for c in choices if c.why).most_common(4)
        row = row or (choices[0].row if choices else {})
        values = (time.time(), how or HOW.get(), state, None if state in ("taken", "trial") else len(choices), sum(c.ok for c in choices), row.get("title") or "", row.get("source") or "", json.dumps(why), json.dumps([str(e)[:300] for e in list(errors)[:5]]))
        last = self.store.one(f"SELECT id, state FROM {self.table} WHERE item=? ORDER BY id DESC LIMIT 1", item)
        if state == "later" and last and last["state"] == "later":          # every hour the same: that would push everything else out
            self.store.run(f"UPDATE {self.table} SET created=?,how=?,state=?,found=?,fits=?,release=?,source=?,why=?,errors=?,times=times+1 WHERE id=?", *values, last["id"])
            return
        # it can have been removed while the search was going
        self.store.run(f"INSERT INTO {self.table} (created,how,state,found,fits,release,source,why,errors,item) SELECT ?,?,?,?,?,?,?,?,?,id FROM {self.parent} WHERE id=?", *values, item)
        self.store.run(f"DELETE FROM {self.table} WHERE item=? AND id NOT IN (SELECT id FROM {self.table} WHERE item=? ORDER BY id DESC LIMIT {KEEP})", item, item)

    @staticmethod
    def _row(r: dict) -> dict:
        return {k: v for k, v in r.items() if k not in ("id", "item")} | {"why": json.loads(r["why"]), "errors": json.loads(r["errors"])}

    def of(self, item: int) -> list[dict]:
        return [self._row(r) for r in self.store.all(f"SELECT * FROM {self.table} WHERE item=? ORDER BY id DESC", item)]

    def last(self, items) -> dict[int, dict]:
        items = list(items)
        rows = self.store.all(f"SELECT * FROM {self.table} WHERE id IN (SELECT MAX(id) FROM {self.table} WHERE item IN (SELECT value FROM json_each(?)) GROUP BY item)", json.dumps(items))
        return {r["item"]: self._row(r) for r in rows}


class News:
    """When the newest uploads were last held against what is wanted, also after a restart."""

    def __init__(self, store: Store, key: str):
        self.store, self.key = store, key
        self.failed = self.partly = 0           # times in a row
        self.settled = False            # just after a start failing is normal, and nothing to show

    def seen(self, found: int, errors) -> float | None:
        """Gives the seconds after which to try again when it didn't work. Right after a start the VPN isn't there yet, so the first times come quickly."""
        gone = bool(errors and not found)
        self.failed, self.partly = self.failed + 1 if gone else 0, self.partly + 1 if errors else 0
        self.settled = self.settled or not errors or self.failed > 3 or not gone and self.partly > 1
        if gone:
            self.store.put(self.key, self.store.get(self.key, {}) | {"failed": time.time(), "errors": list(errors)[:3]})
        else:
            self.store.put(self.key, {"at": time.time(), "found": found, "failed": None, "errors": list(errors)[:3]})
        if gone:
            return min(900, 15 * 2 ** (self.failed - 1))
        return 60 if self.partly == 1 else None         # one that keeps failing is no reason to ask the others all the time

    def about(self, due: float) -> dict:
        """due is the moment of the next check on the monotonic clock."""
        return {"at": None, "found": 0, "failed": None, "errors": []} | self.store.get(self.key, {}) | ({} if self.settled else {"failed": None, "errors": []}) | {"next": time.time() + max(0, due - time.monotonic())}

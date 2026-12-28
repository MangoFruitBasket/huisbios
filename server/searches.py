"""What every search for a film or episode came to, kept so that it can be looked back on in the app."""
from __future__ import annotations

import asyncio
import hashlib
import json
import time
from collections import Counter
from contextvars import ContextVar
from datetime import datetime

from .connectors.base import ConnectorError
from .diary import note
from .store import Store

KEEP = 50               # per film or episode
QUARTER, SOONEST = 900, 300          # seconds between two checks of the newest uploads
KEPT = 3600              # seconds that the results of a search are used again, when a download fails or the search is started again
PAGES, REMEMBER = 20, 3000           # of one indexer, and how many uploads of it are known again
# What started a search: Thuisbios itself, you with a button, the list to choose from, or something among the newest uploads
HOW: ContextVar[str] = ContextVar("how", default="itself")


async def started_by(how: str, work):
    before = HOW.set(how)
    try:
        return await work
    finally:
        HOW.reset(before)


class Reuse:
    """Results since this moment may be used again. used says whether that happened."""

    def __init__(self, since: float):
        self.since, self.used = since, False


class Kept:
    """What the indexers gave in the last hour. Only in memory: after a restart there is simply a new search.

    The rows are kept as they came, so whoever uses them judges them again: by what was refused, is there or was set in the meantime.
    """

    def __init__(self, browser):
        self.browser = browser
        self.asked: dict[tuple, tuple[float, list[dict]]] = {}
        self.seen: dict[tuple, tuple[float, dict]] = {}             # the newest uploads

    def key(self, query: str, protocol: str) -> tuple:
        """With other indexers, or other settings of one, it is another search."""
        return query, protocol, json.dumps([x for x in self.browser.indexers() if x["on"] and x["protocol"] == protocol], sort_keys=True)

    def put(self, query: str, protocol: str, at: float, rows: list[dict]) -> None:
        self.asked = {k: v for k, v in self.asked.items() if v[0] > time.time() - KEPT} | {self.key(query, protocol): (at, rows)}

    def get(self, query: str, protocol: str, reuse: Reuse | None) -> list[dict] | None:
        at, rows = self.asked.get(self.key(query, protocol), (0, []))
        if not reuse or at < reuse.since:
            return None
        reuse.used = True
        note("used the results of an earlier search", protocol=protocol, query=query, results=len(rows), minutes=round((time.time() - at) / 60))
        return [r | {"kept": at} for r in rows]

    def saw(self, rows: list[dict]) -> None:
        """The newest uploads, so that what came out since the search isn't passed over."""
        now = time.time()
        self.seen = {k: v for k, v in self.seen.items() if v[0] > now - KEPT} | {(r["title"], r.get("source")): (now, r) for r in rows}

    def newest(self, reuse: Reuse | None) -> list[dict]:
        return [r | {"kept": at} for at, r in self.seen.values() if at >= reuse.since] if reuse else []


async def twice(work, again: bool) -> int:
    """First with the results of the last hour, and with a new search when that gives nothing. work(reuse) says how many were taken."""
    if not again:
        return await work(None)
    start = time.time()
    got = await work(reuse := Reuse(start - KEPT))
    # what had to be asked just now isn't asked once more
    return got if got or not reuse.used else await work(Reuse(start))


def found_earlier(row: dict) -> str:
    return f". Found earlier, {max(1, round((time.time() - row['kept']) / 60))} min ago." if row.get("kept") else ""


class Line:
    """What was ticked together, searched one after the other so that the indexers aren't flooded. Written down, so a restart doesn't lose the rest."""

    def __init__(self, engine):
        self.engine, self.store, self.key, self.going = engine, engine.store, f"{engine.kind}_line", False

    @property
    def waiting(self) -> dict[str, list[int] | None]:
        """By title: the episodes to search for, or None for everything that is missing."""
        return self.store.get(self.key, {})

    def add(self, wanted: dict[int, list[int] | None]) -> None:
        line = self.waiting
        for id, only in wanted.items():
            before = line.get(str(id), [])
            line[str(id)] = None if only is None or before is None else sorted({*before, *only})
        self.store.put(self.key, line)
        self.go()

    def go(self) -> None:
        if not self.going and self.waiting:
            self.going = True
            self.engine.later(self._run())

    async def _run(self) -> None:
        try:
            while line := self.waiting:
                if self.engine.mode == "off":           # switched back in the meantime: the other app searches now
                    self.store.put(self.key, {})
                    break
                id = next(iter(line))
                only = line.pop(id)
                self.store.put(self.key, line)          # what is cut off from here on comes back by itself, like every search
                try:
                    await self.engine.search_ticked(int(id), only)
                except ConnectorError as e:             # removed while it was waiting
                    note("skipped in the line of searches", kind=self.engine.kind, id=id, why=str(e))
                await asyncio.sleep(2)
        finally:
            self.going = False


class Searches:
    """state is taken, trial (would have been taken), unsuitable, nothing, later (couldn't be done, comes back by itself) or shown (only a list for you)."""

    def __init__(self, store: Store, table: str, parent: str):
        self.store, self.table, self.parent = store, table, parent
        with store.lock:
            store.db.executescript(f"""CREATE TABLE IF NOT EXISTS {table} (
  id INTEGER PRIMARY KEY, item INTEGER NOT NULL REFERENCES {parent}(id) ON DELETE CASCADE, created REAL NOT NULL, how TEXT NOT NULL, state TEXT NOT NULL, found INTEGER, fits INTEGER,
  release TEXT NOT NULL DEFAULT '', source TEXT NOT NULL DEFAULT '', why TEXT NOT NULL DEFAULT '[]', errors TEXT NOT NULL DEFAULT '[]', times INTEGER NOT NULL DEFAULT 1);
CREATE INDEX IF NOT EXISTS {table}_item ON {table}(item, id);""")
            if "earlier" not in {r[1] for r in store.db.execute(f"PRAGMA table_info({table})")}:
                store.db.execute(f"ALTER TABLE {table} ADD COLUMN earlier REAL")            # when a release was found, if that was not by a new search

    def add(self, item: int, state: str, choices=(), errors=(), row: dict | None = None, how: str = "") -> None:
        """choices are the releases of this film or episode, best first; row is the one it is about."""
        why = Counter(c.why[0] for c in choices if c.why).most_common(4)
        row = row or (choices[0].row if choices else {})
        values = (time.time(), how or HOW.get(), state, None if state in ("taken", "trial") else len(choices), sum(c.ok for c in choices), row.get("title") or "", row.get("source") or "", json.dumps(why), json.dumps([str(e)[:300] for e in list(errors)[:5]]), row.get("kept") if state in ("taken", "trial") else None)
        last = self.store.one(f"SELECT id, state FROM {self.table} WHERE item=? ORDER BY id DESC LIMIT 1", item)
        if state == "later" and last and last["state"] == "later":          # every hour the same: that would push everything else out
            self.store.run(f"UPDATE {self.table} SET created=?,how=?,state=?,found=?,fits=?,release=?,source=?,why=?,errors=?,earlier=?,times=times+1 WHERE id=?", *values, last["id"])
            return
        # it can have been removed while the search was going
        self.store.run(f"INSERT INTO {self.table} (created,how,state,found,fits,release,source,why,errors,earlier,item) SELECT ?,?,?,?,?,?,?,?,?,?,id FROM {self.parent} WHERE id=?", *values, item)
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
    """Reads the newest uploads of every indexer, on from where it was the time before, so that none is missed.

    Of each indexer it is remembered what was seen, also after a restart. When there is more new than fits on one page
    it reads on until something known comes by. Where that isn't possible, that indexer is asked more often, and what
    may have been missed is a reason for the engine to search for what is wanted (missed_until).
    """

    def __init__(self, store: Store, key: str):
        self.store, self.key = store, key
        self.due: dict[str, float] = {}             # monotonic, per indexer
        self.fails: dict[str, int] = {}             # times in a row
        self.wrong: dict[str, str] = {}
        self.worked: set[str] = set()               # since the start; before that failing is normal, because the VPN isn't there yet
        self.failed: float | None = None

    @staticmethod
    def mark(r: dict) -> str:
        return hashlib.sha1((r.get("guid") or f"{r['title']}|{r.get('size')}").encode()).hexdigest()[:12]

    def forget(self) -> None:
        """Nothing is wanted, so nothing can be missed either."""
        if self.store.get(self.key + "_seen"):
            self.store.put(self.key + "_seen", {})

    async def check(self, browser, category: str) -> tuple[list[dict], bool]:
        """The uploads, and whether any indexer answered. Asks the ones whose turn it is, or all when it is called earlier."""
        on, now = [x for x in browser.indexers() if x["on"]], time.monotonic()
        turn = [x for x in on if self.due.get(x["id"], 0) < now + 60] or on
        seen = self.store.get(self.key + "_seen", {})
        found = await asyncio.gather(*(self.read(browser, category, x, seen.get(x["id"])) for x in turn))
        rows, new, now = [], [], time.monotonic()
        for x, (got, state, error, wait) in zip(turn, found):
            rows += got
            if state:
                seen[x["id"]] = state
                new.append(state["new"])
            if error:
                self.fails[x["id"]] = self.fails.get(x["id"], 0) + 1
                self.wrong[x["id"]] = f"{x['name']}: {error}"
                wait = min(QUARTER, 15 * 2 ** (self.fails[x["id"]] - 1))
            else:
                self.fails.pop(x["id"], None)
                self.wrong.pop(x["id"], None)
                self.worked.add(x["id"])
            self.due[x["id"]] = now + wait
        here = {x["id"] for x in browser.indexers()}
        self.store.put(self.key + "_seen", {k: v for k, v in seen.items() if k in here})
        answered = len(new) > 0 or not turn
        if answered:
            known = [n for n in new if n is not None]
            self.store.put(self.key, {"at": time.time(), "new": sum(known) if known else None})
        self.failed = None if answered else time.time()
        return rows, answered

    async def read(self, browser, category: str, x: dict, before: dict | None) -> tuple[list[dict], dict | None, str, float]:
        """One indexer: its rows, what to remember, what went wrong, and after how long to ask again."""
        before = before if before and before["ids"] else None
        known, rows, offset, pages, closed, more, error = set(before["ids"]) if before else set(), {}, 0, 0, False, False, ""
        fixed = bool(before and before.get("fixed"))            # it says that it can be read on, and that turned out not to be so
        while pages < PAGES:
            try:
                got, more = await browser.newest(x, category, offset)
            except ConnectorError as e:
                error = str(e)
                break
            pages += 1
            fresh = {self.mark(r): r for r in got if self.mark(r) not in rows}
            if pages > 1:
                fixed = not fresh               # it always gives the same page
            more = more and bool(fresh)
            rows = fresh | rows if pages == 1 else rows | fresh
            # one known upload can be a coincidence, when the list isn't quite in order
            closed = not known or sum(k in known for k in rows) >= min(3, len(known))
            if closed or not more or not got:
                break
            offset += len(got)
            await asyncio.sleep(1)
        now, new = time.time(), sum(k not in known for k in rows) if before else None
        unfinished = before["unfinished"] + 1 if error and pages and before else 0
        gap = bool(before and rows and not closed and (not error or unfinished > 2))
        note("newest uploads", kind=category, indexer=x["name"], pages=pages, found=len(rows), new=new, missed=gap and f"some since {datetime.fromtimestamp(before['at']):%d-%m %H:%M}", error=error)
        if not rows and not error:              # it answered, with nothing
            return [], (before or {"ids": [], "unfinished": 0, "gap": None}) | {"at": now, "new": 0 if before else None}, "", QUARTER
        if error and not gap:                   # what was seen stays as it was, so the next time reads on until there again
            return list(rows.values()), before and rows and before | {"unfinished": unfinished, "new": new} or None, error, QUARTER
        wait = QUARTER
        if before and (fixed or not more) and len(rows) >= 10 and new:         # can't be read on: early enough that at most 40% of the list is new
            wait = min(QUARTER, max(SOONEST, .4 * len(rows) * (now - before["at"]) / new))
        state = {"at": now, "new": new, "unfinished": 0, "fixed": fixed, "ids": list(dict.fromkeys([*rows, *(before["ids"] if before else [])]))[:REMEMBER],
                 "gap": {"from": before["at"], "to": now} if gap else before and before["gap"]}
        return list(rows.values()), state, error, wait

    def next(self) -> float:
        """When the next check is due, on the monotonic clock."""
        return min(self.due.values(), default=time.monotonic() + QUARTER)

    def missed_until(self) -> float:
        """Until when something may have been uploaded that was never seen."""
        return max((s["gap"]["to"] for s in self.store.get(self.key + "_seen", {}).values() if s["gap"]), default=0)

    def about(self, browser) -> dict:
        names = {x["id"]: x["name"] for x in browser.indexers() if x["on"]}
        wrong = [i for i in self.wrong if i in names and (i in self.worked or self.fails[i] > 3)]
        gaps = [{"name": names[i]} | s["gap"] for i, s in self.store.get(self.key + "_seen", {}).items() if i in names and s["gap"] and time.time() - s["gap"]["to"] < 86400]
        due = min((self.due[i] for i in self.wrong if i in self.due), default=time.monotonic())
        return {"at": None, "new": None} | {k: v for k, v in self.store.get(self.key, {}).items() if k in ("at", "new")} | {
            "failed": self.failed if wrong else None, "errors": [self.wrong[i] for i in wrong], "gaps": gaps, "next": time.time() + max(0, due - time.monotonic())}

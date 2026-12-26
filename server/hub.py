"""Holds the connected apps and combines what they know."""
from __future__ import annotations

import asyncio
import time
from datetime import datetime, timedelta, timezone

from .connectors import ENGINES, Connector, ConnectorError, Library, Title
from .store import Store

KINDS = ("series", "film")


class NotConnected(ConnectorError):
    pass


async def outcome(make) -> dict:
    """One app being down must never take the page down with it.

    Takes a function, so an app that isn't connected is caught here too.
    """
    try:
        return {"ok": True, "data": await make()}
    except ConnectorError as e:
        return {"ok": False, "error": str(e), "connected": not isinstance(e, NotConnected)}


class Hub:
    def __init__(self, store: Store):
        self.store = store
        self.live: dict[str, Connector] = {}
        self.cache: dict[str, tuple[float, object]] = {}
        self.locks: dict[str, asyncio.Lock] = {}
        self.own_series = None      # the built-in replacement of Sonarr, set at the start

    def built_in(self, role: str) -> bool:
        return role == "series" and self.own_series is not None and self.own_series.mode == "on"

    def config(self, role: str) -> dict | None:
        return self.store.get(f"connection.{role}")

    def make(self, role: str, config: dict) -> Connector:
        return ENGINES[role][config["engine"]](config)

    def use(self, role: str):
        return self.own_series if self.built_in(role) else self.connected(role)

    def connected(self, role: str):
        """The app of your own, also while the built-in engine does the work."""
        if role not in self.live:
            config = self.config(role)
            if not config:
                name = next(iter(ENGINES[role].values())).label
                raise NotConnected(f"{name} is not connected yet.")
            self.live[role] = self.make(role, config)
        return self.live[role]

    def library(self, kind: str) -> Library:
        return self.use(kind)

    async def reconnect(self, role: str, config: dict | None) -> None:
        old = self.live.pop(role, None)
        if config is None:
            self.store.run("DELETE FROM settings WHERE key=?", f"connection.{role}")
        else:
            self.store.put(f"connection.{role}", config)
        self.cache.clear()
        if old:
            await old.close()

    async def close(self) -> None:
        for c in self.live.values():
            await c.close()

    async def cached(self, key: str, seconds: float, make):
        async with self.locks.setdefault(key, asyncio.Lock()):
            hit = self.cache.get(key)
            if hit and hit[0] > time.monotonic():
                return hit[1]
            value = await make()
            self.cache[key] = (time.monotonic() + seconds, value)
            return value

    def forget(self, kind: str) -> None:
        self.cache.pop(f"titles.{kind}", None)
        self.cache.pop(f"queue.{kind}", None)

    async def titles(self, kind: str) -> list[Title]:
        return await self.cached(f"titles.{kind}", 30, lambda: self.library(kind).titles())

    async def queue(self, kind: str):
        return await self.cached(f"queue.{kind}", 5, lambda: self.library(kind).queue())

    async def busy(self, kind: str) -> set[int]:
        """Library ids that are downloading right now."""
        try:
            return {q.title_id for q in await self.queue(kind) if q.title_id}
        except ConnectorError:
            return set()

    async def search(self, term: str) -> dict:
        async def one(kind):
            found, have = await asyncio.gather(self.library(kind).lookup(term), self.titles(kind))
            known = {t.ref: t for t in have}
            busy = await self.busy(kind)
            out = []
            for t in found[:20]:
                t = known.get(t.ref, t)
                out.append(t.dict() | {"busy": t.id in busy if t.id else False})
            return out
        results = await asyncio.gather(*(outcome(lambda k=k: one(k)) for k in KINDS))
        return dict(zip(KINDS, results))

    async def downloads(self) -> dict:
        """The downloader's own list, with titles and problems from the libraries.

        Anything the libraries track that the downloader doesn't (torrents, files
        waiting for import) is listed too.
        """
        async def client():
            d = self.use("downloader")
            status, rows = await asyncio.gather(d.status(), d.downloads())
            return {"status": status, "rows": rows, "client": d.label}
        down, *queues = await asyncio.gather(outcome(client), *(outcome(lambda k=k: self.queue(k)) for k in KINDS))
        groups: dict[str, dict] = {}
        for kind, q in zip(KINDS, queues):
            for item in q.get("data", []):
                key = (item.download_id or f"{kind}-{item.id}").lower()
                g = groups.setdefault(key, {"kind": kind, "title_id": item.title_id, "labels": [], "queue_id": item.id,
                                            "release": item.release, "size": item.size, "left": item.left,
                                            "state": item.state, "client": item.client, "problems": []})
                g["labels"].append(item.label)
                g["problems"] += [p for p in item.problems if p not in g["problems"]]
        rows = []
        for d in (down.get("data") or {}).get("rows", []):
            g = groups.pop((d.link or "").lower(), None) or {}
            rows.append({"id": d.id, "release": d.name, "size": d.size, "left": d.left, "state": d.state,
                         "client": down["data"]["client"], "detail": d.detail, "labels": g.get("labels", []), "problems": g.get("problems", []),
                         "kind": g.get("kind"), "queue_id": g.get("queue_id")})
        rows += [{"id": None, "detail": g["client"] or "", **g} for g in groups.values()]
        return {"ok": down["ok"], "error": down.get("error"), "connected": down.get("connected", True),
                "status": (down.get("data") or {}).get("status"), "rows": rows,
                "errors": [q["error"] for q in queues if not q["ok"] and q["connected"]]}

    async def elsewhere(self) -> dict | None:
        """What downloaders of your own are busy with, or have ready for Radarr or Sonarr. The NZB page only has what Thuisbios downloads itself."""
        async def look():
            rows = [r for r in (await self.downloads())["rows"] if r.get("client") not in (None, "", "NZB", "Torrents")]
            return {"client": " and ".join(sorted({r["client"] for r in rows})), "count": len(rows)} if rows else None
        return await self.cached("elsewhere", 10, look)

    async def calendar(self, days: int, back: int = 0) -> dict:
        now = datetime.now(timezone.utc)
        start, end = now - timedelta(days=back), now + timedelta(days=days)
        results = await asyncio.gather(*(outcome(lambda k=k: self.library(k).calendar(start, end)) for k in KINDS))
        items = sorted((i for r in results for i in r.get("data", [])), key=lambda i: i["date"] or "")
        return {"items": items, "errors": [r["error"] for r in results if not r["ok"] and r["connected"]]}

    async def health(self) -> list[dict]:
        async def one(role):
            c = self.use(role)
            version, warnings = await asyncio.gather(c.check(), c.warnings())
            return {"version": version, "warnings": warnings}
        roles = [r for r in ENGINES if self.config(r) or self.built_in(r)]

        async def everything():
            found = await asyncio.gather(*(outcome(lambda r=r: one(r)) for r in roles))
            return [{"role": r, "name": "Series" if self.built_in(r) else ENGINES[r][self.config(r)["engine"]].label, **f}
                    for r, f in zip(roles, found)]
        return await self.cached("health", 60, everything)

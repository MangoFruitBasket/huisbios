"""Holds the connected apps and combines what they know."""
from __future__ import annotations

import asyncio
import time
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from datetime import time as time_of_day

from .connectors import ENGINES, Connector, ConnectorError, Library, Title
from .connectors.base import Unreachable
from .store import Store

KINDS = ("series", "film")


class NotConnected(ConnectorError):
    pass


COMING = ("downloading", "finding details")
WORKING = ("checking", "verifying", "repairing", "unpacking", "moving", "importing")


async def outcome(make) -> dict:
    """One app being down must never take the page down with it.

    Takes a function, so an app that isn't connected is caught here too.
    """
    try:
        return {"ok": True, "data": await make()}
    except ConnectorError as e:
        return {"ok": False, "error": str(e), "connected": not isinstance(e, NotConnected), "away": isinstance(e, Unreachable)}


class Hub:
    def __init__(self, store: Store):
        self.store = store
        self.live: dict[str, Connector] = {}
        self.cache: dict[str, tuple[float, object]] = {}
        self.locks: dict[str, asyncio.Lock] = {}
        self.own_series = None      # the built-in replacement of Sonarr, set at the start
        self.own_films = None       # and of Radarr

    def built_in(self, role: str) -> bool:
        """During the trial for films both work: the built-in library then shows what Radarr has as well."""
        if role == "film":
            return self.own_films is not None and self.own_films.works
        return role == "series" and self.own_series is not None and self.own_series.mode == "on"

    def engines(self) -> list:
        return [e for e in (self.own_series, self.own_films) if e]

    def own(self, role: str):
        return {"series": self.own_series, "film": self.own_films}.get(role)

    def config(self, role: str) -> dict | None:
        return self.store.get(f"connection.{role}")

    def quiet(self, role: str) -> bool:
        """You asked not to be told when this app is off."""
        return bool(self.store.get(f"quiet.{role}"))

    def hush(self, role: str, quiet: bool) -> None:
        if quiet:
            self.store.put(f"quiet.{role}", True)
        else:
            self.store.run("DELETE FROM settings WHERE key=?", f"quiet.{role}")
        self.cache.clear()

    def warned(self, role: str, result: dict) -> bool:
        """Whether this failure from outcome() is one to show."""
        return not result["ok"] and result["connected"] and not (result["away"] and self.quiet(role))

    def make(self, role: str, config: dict) -> Connector:
        return ENGINES[role][config["engine"]](config)

    def use(self, role: str):
        return self.own(role) if self.built_in(role) else self.connected(role)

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
            self.store.run("DELETE FROM settings WHERE key IN (?, ?)", f"connection.{role}", f"quiet.{role}")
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
        self.cache.pop(f"theirs.{kind}", None)

    async def titles(self, kind: str) -> list[Title]:
        return await self.cached(f"titles.{kind}", 30, lambda: self.library(kind).titles())

    async def theirs(self, kind: str) -> tuple[list[Title], bool]:
        """What the app of your own has while Thuisbios does this kind itself, and whether that app answered.

        When it doesn't answer, for example during a restart, the list from the last time counts,
        so a title of that app isn't downloaded twice.
        """
        if not self.built_in(kind) or not self.config(kind):
            return [], False
        key = f"theirs.{kind}"

        async def ask():
            try:
                found = await asyncio.wait_for(self.connected(kind).titles(), 10)
            except (ConnectorError, TimeoutError):
                return [Title(kind, ref, title) for ref, title in self.store.get(key, [])], False
            known = sorted([t.ref, t.title] for t in found)
            if known != self.store.get(key):
                self.store.put(key, known)
            return found, True
        return await self.cached(key, 30, ask)

    async def outside(self, kind: str) -> dict[str, Title]:
        """Titles that only the app of your own has. Their id is of that app, not of our library."""
        theirs, _ = await self.theirs(kind)
        if not theirs:
            return {}
        mine = {t.ref for t in await self.titles(kind)}
        return {t.ref: t for t in theirs if t.ref not in mine}

    async def in_both(self, kind: str) -> list[str]:
        """What Thuisbios and the app of your own both look for, so it would be downloaded twice."""
        theirs, answered = await self.theirs(kind)
        if not answered:
            return []
        mine = {t.ref for t in await self.titles(kind) if t.monitored}
        return sorted(t.title for t in theirs if t.monitored and t.ref in mine)

    async def add(self, kind: str, ref: str, scope: str, profile: int | None, folder: str | None, **more) -> int:
        self.forget(kind)
        try:
            if ref in await self.outside(kind):
                name = self.connected(kind).label
                raise ConnectorError(f"This title is already in {name}, so Thuisbios doesn't download it again.")
            return await self.library(kind).add(ref, scope, profile, folder, **more)
        finally:
            self.forget(kind)

    async def queue(self, kind: str):
        return await self.cached(f"queue.{kind}", 5, lambda: self.library(kind).queue())

    async def busy(self, kind: str) -> set[int]:
        """Library ids that are downloading right now."""
        try:
            return {q.title_id for q in await self.queue(kind) if q.title_id}
        except ConnectorError:
            return set()

    async def about(self, kind: str, ref: str) -> dict | None:
        """One title with its episodes, also when it isn't in the library."""
        t = next((t for t in await self.titles(kind) if t.ref == ref), None)
        if t:
            episodes, busy = await asyncio.gather(self.library(kind).episodes(t.id), self.busy(kind))
            return t.dict() | {"episodes": episodes, "busy": t.id in busy}
        there = (await self.outside(kind)).get(ref)
        if there and there.id:
            app = self.connected(kind)
            return replace(there, id=None).dict() | {"episodes": await app.episodes(there.id), "busy": False, "app": app.label}
        t, episodes = await self.library(kind).preview(ref)
        return t and t.dict() | {"episodes": episodes, "busy": False, "app": self.connected(kind).label if there else None}

    async def search(self, term: str) -> dict:
        async def one(kind):
            found, have, outside = await asyncio.gather(self.library(kind).lookup(term), self.titles(kind), self.outside(kind))
            known = {t.ref: t for t in have}
            busy = await self.busy(kind)
            out = []
            for t in found[:20]:
                t = replace(known.get(t.ref, t), known=t.known)
                there = outside.get(t.ref)
                out.append(t.dict() | {"busy": t.id in busy if t.id else False, "app": self.connected(kind).label if there else None} | ({"state": there.state} if there else {}))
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
        async def ours(d):
            status, rows = await asyncio.gather(d.status(), d.downloads())
            return {"status": status, "rows": rows, "client": d.label}
        own = self.own_downloaders()
        down, *rest = await asyncio.gather(outcome(client), *(outcome(lambda d=d: ours(d)) for d in own), *(outcome(lambda k=k: self.queue(k)) for k in KINDS))
        mine, queues = rest[:len(own)], rest[len(own):]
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
        # what you added yourself on the NZB and Torrents pages; downloads for series and films are in the list already
        listed = set().union(*(e.jobs_listed() for e in self.engines() if self.built_in(e.kind)))
        for m in mine:
            rows += [{"id": None, "own": True, "release": d.name, "size": d.size, "left": d.left, "state": d.state, "client": m["data"]["client"], "detail": m["data"]["client"],
                      "labels": [], "problems": [d.detail] if d.detail else [], "kind": None, "queue_id": None} for d in (m["data"]["rows"] if m["ok"] else []) if d.id not in listed]
        return {"ok": down["ok"], "error": down.get("error"), "connected": down.get("connected", True),
                "status": self.together([x["data"]["status"] for x in (down, *mine) if x["ok"]]), "rows": rows,
                "errors": [q["error"] for q in mine if not q["ok"] and q["connected"]] + [q["error"] for k, q in zip(KINDS, queues) if self.warned(k, q)]}

    async def downloading(self) -> bool:
        """Whether something really comes in or is being filed: not what waits, is paused or needs you."""
        async def look():
            d = await self.downloads()
            paused = bool(d["status"] and d["status"]["paused"])
            return any(r["state"].startswith(WORKING) or r["state"] in COMING and not paused for r in d["rows"])
        return await self.cached("downloading", 6, look)

    def own_downloaders(self) -> list:
        """The NZB and torrent downloaders of Thuisbios itself, when they can work."""
        return [d for d in (self.live.get("usenet"), self.live.get("torrents")) if d and d.ready]

    @staticmethod
    def together(all_: list[dict]) -> dict | None:
        if not all_:
            return None
        busy = [s for s in all_ if s["left"] > 0] or all_
        limits = {s["limit"] for s in all_}
        return {"speed": sum(s["speed"] for s in all_), "left": sum(s["left"] for s in all_), "paused": all(s["paused"] for s in busy), "some_paused": any(s["paused"] for s in all_),
                "limit": limits.pop() if len(limits) == 1 else None, "free": next((s["free"] for s in all_ if s["free"]), 0), "downloaders": len(all_)}

    async def every_downloader(self, work) -> None:
        """Pause, resume or limit everything on the Downloads page. One that fails doesn't hold up the others."""
        own = self.own_downloaders()
        todo = [self.use("downloader")] if self.config("downloader") or not own else []
        failed = [r["error"] for r in await asyncio.gather(*(outcome(lambda d=d: work(d)) for d in todo + own)) if not r["ok"]]
        if failed:
            raise ConnectorError(" ".join(failed))

    async def elsewhere(self) -> dict | None:
        """What downloaders of your own are busy with, or have ready for Radarr or Sonarr. The NZB page only has what Thuisbios downloads itself."""
        async def look():
            rows = [r for r in (await self.downloads())["rows"] if r.get("client") not in (None, "", "NZB", "Torrents")]
            return {"client": " and ".join(sorted({r["client"] for r in rows})), "count": len(rows)} if rows else None
        return await self.cached("elsewhere", 10, look)

    async def calendar(self, days: int, back: int = 0) -> dict:
        now = datetime.now(timezone.utc)
        return await self.between(now - timedelta(days=back), now + timedelta(days=days))

    async def ahead(self, days: int) -> dict:
        """Whole days on your own clock: all of today, and as many days after it."""
        today = datetime.now().date()
        start, end = (datetime.combine(today + timedelta(days=n), time_of_day()).astimezone() for n in (0, days + 1))
        last = end - timedelta(seconds=1)
        return await self.between(start, last) | {"first": today.isoformat(), "last": last.date().isoformat()}

    async def between(self, start: datetime, end: datetime) -> dict:
        results = await asyncio.gather(*(outcome(lambda k=k: self.library(k).calendar(start, end)) for k in KINDS))
        items = sorted((i for r in results for i in r.get("data", [])), key=lambda i: i["date"] or "")
        return {"items": items, "errors": [r["error"] for k, r in zip(KINDS, results) if self.warned(k, r)]}

    async def health(self) -> list[dict]:
        async def one(role, c=None):
            c = c or self.use(role)
            version, warnings = await asyncio.gather(c.check(), c.warnings())
            return {"version": version, "warnings": warnings}
        roles = [r for r in ENGINES if self.config(r) or self.built_in(r)]

        async def everything():
            found = await asyncio.gather(*(outcome(lambda r=r: one(r)) for r in roles))
            rows = [{"role": r, "name": {"series": "Series", "film": "Films"}[r] if self.built_in(r) else ENGINES[r][self.config(r)["engine"]].label,
                     "built_in": self.built_in(r), **f} for r, f in zip(roles, found)]
            if self.built_in("film") and self.own_films.theirs():           # both are needed now
                rows.append({"role": "film", "name": self.own_films.theirs().label, **await outcome(lambda: one("film", self.own_films.theirs()))})
            return [x for x in rows if x["ok"] or not (x["away"] and self.quiet(x["role"]))]
        return await self.cached("health", 60, everything)

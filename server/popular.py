"""What is popular right now, for the search screen before you type: the films and series TMDB sees trending this week.

The list is made every 12 hours and kept, so it is there right after a restart. What you have already is left out when
the list is asked for, not when it is made, so a title is gone as soon as you add it.

This product uses the TMDB API but is not endorsed or certified by TMDB.
"""
from __future__ import annotations

import asyncio
import time
from datetime import date

from .connectors import ConnectorError
from .diary import note
from .films.info import Films
from .hub import KINDS, Hub, outcome
from .scores import Scores
from .series.guide import Guide
from .store import Store

EVERY = 12 * 3600
RETRY = 1800            # after a list that couldn't be made
PAGES = 3               # of 20 titles each, so enough is left after taking out what you have
SHOWN = 18              # of each kind
LEFT_OUT = {10763, 10767}           # news and talk shows: every evening another one, nothing to collect
KEY = "popular"


class Popular:
    def __init__(self, store: Store, hub: Hub, films: Films, guide: Guide, scores: Scores):
        self.store, self.hub, self.films, self.guide, self.scores = store, hub, films, guide, scores
        self.tried = 0.0
        self.scores_wait = 0.0          # after MDBList didn't answer, or had enough
        self.scoring = asyncio.Lock()

    def kept(self) -> dict:
        return self.store.get(KEY, {})

    def due(self) -> bool:
        kept, now = self.kept(), time.time()
        if not self.films.key or now - self.tried < RETRY:
            return False
        return any(now - kept.get(f"{kind}_at", 0) >= EVERY for kind in KINDS)

    async def keep(self) -> None:
        while True:
            try:
                if self.due():
                    await self.renew()
                await self.score()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                note.failed("popular", e)
            await asyncio.sleep(60)

    async def score(self, now: bool = False) -> None:
        """The scores of everything in the lists. Right away when the key was just filled in."""
        if not now and time.time() < self.scores_wait:
            return
        async with self.scoring:
            try:
                await self.scores.fill([x["ref"] for kind in KINDS for x in self.kept().get(kind, [])])
            except ConnectorError as e:
                self.scores_wait = time.time() + RETRY
                note("scores not renewed", error=str(e))

    async def renew(self) -> None:
        """One kind failing doesn't cost the other one. What can't be made stays as it was."""
        self.tried, start = time.time(), time.time()
        for kind, make in (("film", self.trending_films), ("series", self.trending_series)):
            if start - self.kept().get(f"{kind}_at", 0) < EVERY:
                continue
            try:
                rows = await make()
            except ConnectorError as e:
                note("popular titles not renewed", kind=kind, error=str(e))
                continue
            self.store.put(KEY, self.kept() | {kind: rows, f"{kind}_at": start})
            note("popular titles renewed", kind=kind, titles=len(rows))

    async def trending(self, what: str) -> list[dict]:
        rows = []
        for page in range(1, PAGES + 1):
            found = await self.films.ask(f"/trending/{what}/week", page=page) or {}
            rows += found.get("results") or []
        return [x for x in {x["id"]: x for x in rows}.values() if not x.get("adult")]

    @staticmethod
    def rating(x: dict) -> float | None:
        """A grade from a handful of votes says nothing."""
        return round(x["vote_average"], 1) if (x.get("vote_count") or 0) >= 20 and x.get("vote_average") else None

    async def trending_films(self) -> list[dict]:
        out, today = [], date.today().isoformat()
        for x in await self.trending("movie"):
            f = self.films.brief(x)
            if f["date"] and f["date"] <= today:            # what isn't out anywhere yet has nothing to get
                out.append({"kind": "film", "ref": f"tmdb:{f['tmdb']}", "title": f["title"], "year": f["year"], "overview": f["overview"], "poster": f["poster"], "rating": self.rating(x)})
        return out

    async def trending_series(self) -> list[dict]:
        """TMDB says what is popular, TVmaze is where Thuisbios gets its series from. TheTVDB's number connects the two."""
        out = []
        for x in await self.trending("tv"):
            if LEFT_OUT & set(x.get("genre_ids") or []):
                continue
            tvdb = (await self.films.ask(f"/tv/{x['id']}/external_ids") or {}).get("tvdb_id")
            found = tvdb and await self.guide.maze("/lookup/shows", thetvdb=tvdb)
            if not found:
                continue
            s = self.guide.show(found)
            if s["tvdb"] and s["started"]:
                out.append({"kind": "series", "ref": f"tvdb:{s['tvdb']}", "title": s["title"], "year": s["year"], "overview": s["overview"],
                            "poster": s["poster"], "airing": "ended" if s["ended"] else s["airing"], "rating": self.rating(x)})
        return out

    async def listing(self) -> dict:
        """Series and films in turn, each in the order TMDB gives them, without what you have."""
        kept = self.kept()

        async def have(kind):
            return {t.ref for t in await self.hub.titles(kind)} | set(await self.hub.outside(kind))
        found = await asyncio.gather(*(outcome(lambda k=k: have(k)) for k in KINDS))
        lists, errors = [], []
        for kind, mine in zip(KINDS, found):
            if mine["ok"]:
                lists.append([x for x in kept.get(kind, []) if x["ref"] not in mine["data"]][:SHOWN])
            elif mine["connected"]:          # without knowing what you have, nothing of this kind is offered
                errors.append(mine["error"])
        longest, scores = max(map(len, lists), default=0), self.scores.kept() if self.scores.key else {}
        return {"items": [rows[i] | {"scores": self.scores.of(rows[i]["ref"], scores)} for i in range(longest) for rows in lists if i < len(rows)], "errors": errors,
                "key": bool(self.films.key), "made": any(f"{k}_at" in kept for k in KINDS)}

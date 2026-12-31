"""Where episode data comes from.

TVmaze (tvmaze.com, CC BY-SA 4.0) for series and episodes. TheXEM (thexem.info) for the
cases where release groups number episodes differently from TheTVDB.
"""
from __future__ import annotations

import asyncio
import html
import os
import re
import time

import httpx

from ..connectors import ConnectorError
from ..connectors.base import exact
from ..store import Store

MAZE, XEM = os.environ.get("TVMAZE_URL", "https://api.tvmaze.com"), os.environ.get("XEM_URL", "https://thexem.info/map")
AGENT = {"user-agent": "Huisbios (home media server)"}
DAY = 86400


AIRING = {"Running": "continuing", "Ended": "ended", "To Be Determined": "undecided", "In Development": "upcoming"}


class Guide:
    def __init__(self, store: Store):
        self.store = store
        self.web = httpx.AsyncClient(timeout=30, follow_redirects=True, headers=AGENT)
        self.gate, self.next = asyncio.Lock(), 0.0
        self.xem_kept: dict | None = None

    async def maze(self, path: str, **params):
        """TVmaze allows about two questions a second."""
        for attempt in range(4):
            async with self.gate:
                await asyncio.sleep(max(0, self.next - time.monotonic()))
                self.next = time.monotonic() + .55
            try:
                r = await self.web.get(MAZE + path, params=params)
            except httpx.HTTPError:
                raise ConnectorError("TVmaze, where the episode data comes from, can't be reached.") from None
            if r.status_code == 429:
                await asyncio.sleep(5 * (attempt + 1))
                continue
            if r.status_code == 404:
                return None
            if r.status_code >= 400:
                break
            return r.json()
        raise ConnectorError("TVmaze, where the episode data comes from, is not answering normally.")

    @staticmethod
    def show(s: dict) -> dict:
        kind = "standard"
        days = (s.get("schedule") or {}).get("days") or []
        if s.get("type") in ("Talk Show", "News") or len(days) >= 4 and s.get("type") not in ("Animation", "Scripted"):
            kind = "daily"
        elif "Anime" in (s.get("genres") or []):
            kind = "anime"
        picture = (s.get("image") or {}).get("medium") or ""
        return {"maze": s["id"], "tvdb": (s.get("externals") or {}).get("thetvdb") or 0, "title": s["name"], "year": int((s.get("premiered") or "0")[:4]) or None,
                "ended": s.get("status") == "Ended", "airing": AIRING.get(s.get("status"), ""), "started": bool(s.get("premiered")) and s["premiered"] <= time.strftime("%Y-%m-%d"),
                "overview": html.unescape(re.sub(r"<[^>]+>", "", s.get("summary") or "")).strip(), "poster": picture if picture.startswith("https://") else None,
                "language": s.get("language") or "", "runtime": s.get("averageRuntime") or s.get("runtime") or 0, "kind": kind}

    async def search(self, term: str) -> list[dict]:
        if m := re.fullmatch(r"tvdb:(\d+)", term.strip()):
            found = await self.maze("/lookup/shows", thetvdb=m[1])
            return [self.show(found)] if found else []
        rows = [r["show"] for r in await self.maze("/search/shows", q=term) or []]
        found = [self.show(s) | {"known": (s.get("weight") or 0) + exact(term, s["name"])} for s in rows]          # the weight is from 0 to 100
        return sorted((x for x in found if x["tvdb"]), key=lambda x: x["known"], reverse=True)

    async def details(self, maze: int) -> tuple[dict, list[dict], list[str]]:
        """The show, its episodes (specials in season 0), and its other names."""
        s = await self.maze(f"/shows/{maze}")
        if not s:
            raise ConnectorError("TVmaze doesn't know this series any more.")
        rows = await self.maze(f"/shows/{maze}/episodes", specials=1) or []
        names = [a["name"] for a in await self.maze(f"/shows/{maze}/akas") or [] if a.get("name")]
        out, specials, running = [], 0, 0
        for e in sorted(rows, key=lambda e: (e.get("airdate") or "9999", e.get("number") or 0)):
            if e.get("number") is None:
                specials += 1
                season, number, absolute = 0, specials, None
            else:
                season, number, absolute = e["season"], e["number"], None
            out.append({"season": season, "number": number, "absolute": absolute, "title": e.get("name") or "", "date": e.get("airdate") or None, "stamp": e.get("airstamp"),
                        "runtime": e.get("runtime") or 0})
        for e in sorted((e for e in out if e["season"]), key=lambda e: (e["season"], e["number"])):
            running += 1
            e["absolute"] = running
        return self.show(s), out, names

    # scene numbering
    async def xem(self, path: str, **params):
        try:
            r = await self.web.get(XEM + path, params={"origin": "tvdb"} | params)
            body = r.json() if r.status_code == 200 else {}
        except (httpx.HTTPError, ValueError):
            raise ConnectorError("TheXEM can't be reached. The numbering that was saved before stays in use.") from None
        if body.get("result") != "success":
            if "no single connection" in str(body.get("message")) or "no show" in str(body.get("message")):
                return []
            raise ConnectorError("TheXEM is not answering normally. The numbering that was saved before stays in use.")
        return body.get("data") or []

    def kept(self) -> dict:
        """Read from the database once: every upload is held against the names of every series, and it is a long list."""
        if self.xem_kept is None:
            self.xem_kept = self.store.get("xem", {"at": 0, "ids": [], "names": {}})
        return self.xem_kept

    async def renew_xem(self) -> None:
        """Once a day: which series have their own scene numbering, and other names per season."""
        if time.time() - self.kept()["at"] < DAY:
            return
        ids = [int(x) for x in await self.xem("/havemap") if str(x).isdigit()]
        names: dict[str, list] = {}
        for tvdb, rows in dict(await self.xem("/allNames", seasonNumbers=1) or {}).items():
            pairs = [[name, int(season)] for row in rows if isinstance(row, dict) for name, season in row.items() if str(season).lstrip("-").isdigit()]
            # the same exception Sonarr makes, for Fate/Zero
            names[str(tvdb)] = [p for p in pairs if not (str(tvdb) == "79151" and p[1] > 1)]
        self.xem_kept = {"at": time.time(), "ids": ids, "names": names}
        self.store.put("xem", self.xem_kept)

    async def scene_map(self, tvdb: int) -> list[dict] | None:
        """[{scene: {season, episode, absolute}, tvdb: {...}}], or None when this series needs none."""
        if tvdb not in self.kept()["ids"]:
            return None
        return [m for m in await self.xem("/all", id=tvdb) if isinstance(m, dict) and m.get("scene") and m.get("tvdb")]

    def scene_names(self, tvdb: int) -> list[list]:
        """[name, season it stands for]; -1 is the whole series."""
        return self.kept()["names"].get(str(tvdb), [])


def number_scene(episodes: list[dict], rows: list[dict] | None) -> None:
    """Adds scene numbers to episodes, in the way Sonarr does."""
    for e in episodes:
        e["scene"] = e["scene2"] = None
    at = {(e["season"], e["number"]): e for e in episodes}
    for m in rows or []:
        # double episodes: one scene episode for two of ours, or the other way round
        for t in (m["tvdb"], m.get("tvdb_2")):
            e = at.get((t.get("season"), t.get("episode"))) if t else None
            for key, s in (("scene", m["scene"]), ("scene2", m.get("scene_2"))):
                if e and s and not (s.get("season") == 0 and s.get("episode") == 0 and s.get("absolute") == 0):
                    e[key] = [s["season"], s["episode"], s.get("absolute") or None]

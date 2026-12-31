"""Who watched what, as Plex and Jellyfin tell it. Only the admin part shows this.

Plex keeps a history of what was played to the end, per account. Jellyfin marks per user what was played.
What is read is kept here, so it stays when a title is removed or a player is off.
"""
from __future__ import annotations

import asyncio
import time
from datetime import datetime

from .connectors import ConnectorError
from .connectors.http import Api
from .diary import note
from .players import Players
from .store import Store

EVERY = 600             # seconds between readings on its own
PAGE = 500
MOST = 50_000           # plays in one reading


class Viewing:
    def __init__(self, store: Store, players: Players):
        self.store, self.players = store, players
        self.reading: asyncio.Task | None = None
        self.read_at = float("-inf")

    async def fresh(self, age: float = 60, wait: float | None = 2) -> None:
        """Reads again when that was a while ago, without keeping a page waiting for long."""
        if not self.players.saved():
            return
        if self.reading is None or self.reading.done():
            if time.monotonic() - self.read_at < age:
                return
            self.reading = asyncio.create_task(self.read())
        await asyncio.wait([self.reading], timeout=wait)

    async def keep(self) -> None:
        while True:
            await self.fresh(age=EVERY - 5, wait=None)
            await asyncio.sleep(EVERY)

    async def read(self) -> None:
        for player, config in self.players.saved().items():
            api = self.players.api(player, config)
            try:
                new = await (self.plex if player == "plex" else self.jellyfin)(api, config["url"])
                if new:
                    note("watch history read", player=player, new=new)
            except ConnectorError as e:
                note.seldom(f"viewing {player}", 3600, "watch history not read", player=player, error=str(e))
            except Exception as e:          # an answer that looks different than expected
                note.failed("watch history", e)
            finally:
                await api.close()
        self.read_at = time.monotonic()

    def keep_views(self, views: list[tuple]) -> int:
        """(who, ref, season, episode, at); a film has season and episode 0. Gives how many weren't known."""
        with self.store.transaction():
            before = self.store.one("SELECT COUNT(*) n FROM views")["n"]
            for view in views:
                self.store.run("INSERT INTO views (who,ref,season,episode,at) VALUES (?,?,?,?,?) "
                               "ON CONFLICT(ref,season,episode,who) DO UPDATE SET at=MAX(at,excluded.at)", *view)
            return self.store.one("SELECT COUNT(*) n FROM views")["n"] - before

    async def plex(self, api: Api, url: str) -> int:
        last = self.store.get("viewing_plex", {})
        since = last.get("at", 0) if last.get("url") == url else 0
        plays, start = [], 0
        while start < MOST:
            # a little overlap, so a play that was written late isn't missed
            box = (await api.call("GET", "/status/sessions/history/all", timeout=60,
                                  params={"sort": "viewedAt:desc"} | ({"viewedAt>": since - 3600} if since else {}),
                                  headers={"X-Plex-Container-Start": str(start), "X-Plex-Container-Size": str(PAGE)}))["MediaContainer"]
            rows = box.get("Metadata") or []
            plays += rows
            start += len(rows)
            if len(rows) < PAGE or start >= box.get("totalSize", MOST):
                break
        if not plays:
            return 0
        names = {a["id"]: a.get("name") for a in (await api.call("GET", "/accounts"))["MediaContainer"].get("Account") or []}
        # the history has only Plex's own numbers; the libraries say which film or series that is
        refs = {}
        for library in await self.players.libraries("plex", api):
            if not library["kind"]:
                continue
            site = "tmdb" if library["kind"] == "film" else "tvdb"
            box = await api.call("GET", f"/library/sections/{library['id']}/all", params={"includeGuids": 1}, timeout=60)
            for item in box["MediaContainer"].get("Metadata") or []:
                for guid in item.get("Guid") or []:
                    if guid["id"].startswith(site + "://"):
                        refs[str(item["ratingKey"])] = f"{site}:{guid['id'].split('://')[1]}"
        views = []
        for p in plays:
            if p.get("type") == "movie":
                key, season, episode = p.get("ratingKey"), 0, 0
            elif p.get("type") == "episode":
                key = p.get("grandparentRatingKey") or str(p.get("grandparentKey", "")).rsplit("/", 1)[-1]
                season, episode = p.get("parentIndex"), p.get("index")
            else:
                continue
            who, ref = names.get(p.get("accountID")), refs.get(str(key))
            if who and ref and season is not None and episode is not None:
                views.append((who, ref, season, episode, p.get("viewedAt", 0)))
        new = self.keep_views(views)
        self.store.put("viewing_plex", {"url": url, "at": max(p.get("viewedAt", 0) for p in plays)})
        return new

    async def jellyfin(self, api: Api, url: str) -> int:
        async def items(**params):
            return (await api.call("GET", "/Items", params={"recursive": "true", "fields": "ProviderIds"} | params, timeout=60))["Items"]
        shows = {s["Id"]: s["ProviderIds"]["Tvdb"] for s in await items(includeItemTypes="Series") if (s.get("ProviderIds") or {}).get("Tvdb")}
        views = []
        for user in await api.call("GET", "/Users") or []:
            for x in await items(userId=user["Id"], includeItemTypes="Movie,Episode", filters="IsPlayed", enableUserData="true"):
                played = (x.get("UserData") or {}).get("LastPlayedDate")
                at = datetime.fromisoformat(played).timestamp() if played else 0
                if x["Type"] == "Movie":
                    if film := (x.get("ProviderIds") or {}).get("Tmdb"):
                        views.append((user["Name"], f"tmdb:{film}", 0, 0, at))
                    continue
                show, season, first = shows.get(x.get("SeriesId")), x.get("ParentIndexNumber"), x.get("IndexNumber")
                if show and season is not None and first is not None:
                    # one file can hold two episodes
                    views += [(user["Name"], f"tvdb:{show}", season, n, at) for n in range(first, (x.get("IndexNumberEnd") or first) + 1)]
        return self.keep_views(views)

    def totals(self) -> dict[str, list[dict]]:
        """Per title who watched it, and of a series how many episodes."""
        found: dict[str, list[dict]] = {}
        for r in self.store.all("SELECT ref, who, COUNT(*) n, MAX(at) at FROM views GROUP BY ref, who ORDER BY who"):
            found.setdefault(r["ref"], []).append({"name": r["who"], "n": r["n"], "at": r["at"]})
        return found

    def of(self, ref: str) -> dict[str, list[str]]:
        """Who watched each part of a title, by "season:episode"; a film is "0:0"."""
        found: dict[str, list[str]] = {}
        for r in self.store.all("SELECT season, episode, who FROM views WHERE ref=? ORDER BY who", ref):
            found.setdefault(f"{r['season']}:{r['episode']}", []).append(r["who"])
        return found

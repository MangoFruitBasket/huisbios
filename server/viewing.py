"""Who watched what, as Plex and Jellyfin tell it. Only the admin part shows this.

Jellyfin marks per user what was played or ticked as watched. Plex keeps a history of what was played to
the end; what someone ticked is only told to that person, so for each person you share your server with,
plex.tv is asked for their access to it. That is kept in memory only, never stored or written to the log.
What is read is kept here, so it stays when a title is removed. It is shown while that player is connected
and its switch for that place is on.
"""
from __future__ import annotations

import asyncio
import time
import xml.etree.ElementTree as ElementTree
from urllib.parse import quote
from datetime import datetime, timezone

import httpx

from .connectors import ConnectorError
from .connectors.base import Unreachable
from .connectors.http import Api
from .diary import note
from .hub import Hub
from .players import Players
from .store import Store

EVERY = 600             # seconds between readings on its own
SOON = 300              # a page that shows it asks for a reading when the last one is older than this
PAGE = 500
MOST = 50_000           # plays in one reading
PLACES = ("requests", "library")        # where it can be shown, each with its own switch per player


class Viewing:
    def __init__(self, store: Store, players: Players):
        self.store, self.players = store, players
        self.reading: asyncio.Task | None = None
        self.read_at = float("-inf")
        self.access: tuple | None = None        # (when, for which server and token, [(user id, name, token)])
        self.refused = False                    # plex.tv didn't give access for the others

    def switches(self, player: str) -> dict[str, bool]:
        return {place: True for place in PLACES} | self.store.get("viewers_show", {}).get(player, {})

    def switch(self, player: str, changes: dict[str, bool]) -> None:
        self.store.put("viewers_show", self.store.get("viewers_show", {}) | {player: self.switches(player) | changes})
        self.read_at = float("-inf")

    def public(self) -> list[dict]:
        return [p | {"show": self.switches(p["id"])} | ({"ticks_refused": True} if p["id"] == "plex" and p["on"] and self.refused else {})
                for p in self.players.public()]

    def shown(self, place: str) -> list[str]:
        return [p for p in self.players.saved() if self.switches(p)[place]]

    def fresh(self, age: float = SOON) -> asyncio.Task | None:
        """Starts a reading when the last one was a while ago. A page never waits for it: it shows what was kept,
        and what is new is there the next time."""
        if (self.reading is None or self.reading.done()) and time.monotonic() - self.read_at >= age and self.players.saved():
            self.reading = asyncio.create_task(self.read())
        return self.reading

    async def keep(self) -> None:
        while True:
            if reading := self.fresh(age=EVERY - 5):
                await asyncio.wait([reading])
            await asyncio.sleep(EVERY)

    async def read(self) -> None:
        for player, config in self.players.saved().items():
            if not any(self.switches(player).values()):
                continue
            api = self.players.api(player, config)
            try:
                new = await (self.plex(api, config) if player == "plex" else self.jellyfin(api))
                if new:
                    note("watch history read", player=player, new=new)
            except ConnectorError as e:
                note.seldom(f"viewing {player}", 3600, "watch history not read", player=player, error=str(e))
            except Exception as e:          # an answer that looks different than expected
                note.failed("watch history", e)
            finally:
                await api.close()
        self.read_at = time.monotonic()

    def keep_views(self, player: str, views: list[tuple]) -> int:
        """(who, ref, season, episode, at); a film has season and episode 0. Gives how many weren't known."""
        with self.store.transaction():
            before = self.store.one("SELECT COUNT(*) n FROM views")["n"]
            for view in views:
                self.store.run("INSERT INTO views (who,ref,season,episode,at,player) VALUES (?,?,?,?,?,?) "
                               "ON CONFLICT(ref,season,episode,who,player) DO UPDATE SET at=MAX(at,excluded.at)", *view, player)
            return self.store.one("SELECT COUNT(*) n FROM views")["n"] - before

    async def plex(self, api: Api, config: dict) -> int:
        url = config["url"]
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
        names = {a["id"]: a.get("name") for a in (await api.call("GET", "/accounts"))["MediaContainer"].get("Account") or []}

        async def items(section: str, token: str, **params) -> list[dict]:
            box = await api.call("GET", f"/library/sections/{section}/all", params=params, headers={"X-Plex-Token": token}, timeout=60)
            return box["MediaContainer"].get("Metadata") or []

        # the history and the marks have only Plex's own numbers; the libraries say which film or series that is
        refs, sections = {}, [x for x in await self.players.libraries("plex", api) if x["kind"]]
        for library in sections:
            site = "tmdb" if library["kind"] == "film" else "tvdb"
            for item in await items(library["id"], config["api_key"], includeGuids=1):
                for guid in item.get("Guid") or []:
                    if guid["id"].startswith(site + "://"):
                        refs[str(item["ratingKey"])] = f"{site}:{guid['id'].split('://')[1]}"

        def view(who, x, at) -> tuple | None:
            if x.get("type") == "movie":
                key, season, episode = x.get("ratingKey"), 0, 0
            elif x.get("type") == "episode":
                key = x.get("grandparentRatingKey") or str(x.get("grandparentKey", "")).rsplit("/", 1)[-1]
                season, episode = x.get("parentIndex"), x.get("index")
            else:
                return None
            ref = refs.get(str(key))
            return (who, ref, season, episode, at) if who and ref and season is not None and episode is not None else None

        views = [view(names.get(p.get("accountID")), p, p.get("viewedAt", 0)) for p in plays]
        # what is marked as watched: with your token your own, with theirs what the others marked
        people = [(names.get(1), config["api_key"])]
        people += [(names.get(user) or name, token) for user, name, token in await self.others(api, config)]
        for who, token in people:
            for library in sections:
                asked = {"type": 1, "unwatched": 0} if library["kind"] == "film" else {"type": 4, "episode.unwatched": 0}
                try:
                    marked = await items(library["id"], token, **asked)
                except Unreachable:
                    raise
                except ConnectorError:          # not every library is shared with everyone
                    continue
                views += [view(who, x, x.get("lastViewedAt", 0)) for x in marked if x.get("viewCount")]
        new = self.keep_views("plex", [x for x in views if x])
        if plays:
            self.store.put("viewing_plex", {"url": url, "at": max(p.get("viewedAt", 0) for p in plays)})
        return new

    async def others(self, api: Api, config: dict) -> list[tuple]:
        """Who the server is shared with, and their access to it. Asked at plex.tv once an hour."""
        key = (config["url"], config["api_key"])
        if self.access and self.access[1] == key and time.monotonic() - self.access[0] < 3600:
            return self.access[2]
        machine = (await api.call("GET", "/identity"))["MediaContainer"]["machineIdentifier"]
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(20, connect=5), transport=self.players.transport) as plex_tv:
                r = await plex_tv.get(f"https://plex.tv/api/servers/{quote(str(machine), safe='')}/shared_servers",
                                      headers={"X-Plex-Token": config["api_key"], "X-Plex-Client-Identifier": "huisbios", "X-Plex-Product": "Thuisbios"})
            r.raise_for_status()
            found = [(int(x.get("userID")), x.get("username") or "", x.get("accessToken"))
                     for x in ElementTree.fromstring(r.content).iter("SharedServer") if x.get("accessToken") and x.get("userID")]
        except (httpx.HTTPError, ElementTree.ParseError, ValueError) as e:
            # only the kind of error: an address or answer could hold someone's access
            note.seldom("viewing plex.tv", 3600, "marks of others not read", error=type(e).__name__,
                        status=e.response.status_code if isinstance(e, httpx.HTTPStatusError) else None)
            self.refused = True
            return []
        self.refused = False
        self.access = (time.monotonic(), key, found)
        return found

    async def jellyfin(self, api: Api) -> int:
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
        return self.keep_views("jellyfin", views)

    def seen(self, place: str, ref: str | None = None) -> dict[str, dict[str, dict]]:
        """{title: {name: {(season, episode): when}}}, from the players that may be shown in that place."""
        players = self.shown(place)
        if not players:
            return {}
        rows = self.store.all(f"SELECT ref, who, season, episode, MAX(at) at FROM views WHERE player IN ({','.join('?' * len(players))})"
                              + (" AND ref=?" if ref else "") + " GROUP BY ref, season, episode, who ORDER BY who", *players, *([ref] if ref else []))
        found, spelled = {}, {}
        for r in rows:
            name = spelled.setdefault(r["who"].casefold(), r["who"])          # the same person in Plex and Jellyfin
            found.setdefault(r["ref"], {}).setdefault(name, {})[(r["season"], r["episode"])] = r["at"]
        return found

    async def on_requests(self, hub: Hub, rows: list[dict]) -> list[dict]:
        """Each request with who watched its title. "all": every episode that was asked for and has aired."""
        seen = self.seen("requests")
        series, episodes = None, {}
        for r in rows:
            r["viewers"] = []
            for name, parts in seen.get(r["ref"], {}).items():
                all_of_it = False
                if r["kind"] == "series":
                    if r["ref"] not in episodes:
                        try:
                            if series is None:
                                series = {t.ref: t.id for t in await hub.titles("series")}
                            id = series.get(r["ref"])
                            episodes[r["ref"]] = await hub.library("series").episodes(id) if id else []
                        except ConnectorError:
                            episodes[r["ref"]] = []
                    all_of_it = complete(episodes[r["ref"]], r["scope"], parts)
                r["viewers"].append({"name": name, "n": len(parts), "at": max(parts.values()), "all": all_of_it})
        return rows

    def in_window(self, ref: str, episodes: list[dict]) -> dict:
        """For the window of a title: who watched each part, and who watched all of a series."""
        seen = self.seen("library", ref).get(ref, {})
        parts: dict[str, list[str]] = {}
        for name, watched in seen.items():
            for season, episode in watched:
                parts.setdefault(f"{season}:{episode}", []).append(name)
        return {"viewers": parts, "watched_all": [name for name, watched in seen.items() if complete(episodes, "all", watched)]}


def complete(episodes: list[dict], scope: str, watched) -> bool:
    """Whether every episode that was asked for and has aired is watched. Specials don't count."""
    now = datetime.now(timezone.utc).isoformat()
    aired = [(e["season"], e["number"]) for e in episodes if e["season"] and (e["have"] or e["date"] and e["date"] <= now)]
    if aired and scope in ("first", "last"):
        season = (min if scope == "first" else max)(s for s, _ in aired)
        aired = [x for x in aired if x[0] == season]
    return bool(aired) and all(x in watched for x in aired)

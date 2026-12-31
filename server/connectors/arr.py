"""Sonarr and Radarr. They share most of their API."""
from __future__ import annotations

import asyncio
import re
from dataclasses import replace
from datetime import datetime, timezone

from .base import ConnectorError, Library, QueueItem, Title, exact, fame, own_days
from .http import Api


def poster_of(item: dict) -> str | None:
    urls = [item.get("remotePoster")]
    urls += [i.get("remoteUrl") for i in item.get("images") or [] if i.get("coverType") == "poster"]
    return next((u for u in urls if u and u.startswith("https://")), None)


def when(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        d = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


class Arr(Library):
    path: str          # "series" or "movie"
    prefix: str        # "tvdb" or "tmdb"
    queue_args: dict

    def __init__(self, config: dict, transport=None):
        super().__init__(config)
        self.api = Api(self.label, config["url"], {"X-Api-Key": config.get("api_key", "")}, transport=transport)

    async def close(self) -> None:
        await self.api.close()

    async def get(self, path: str, timeout: float | None = None, **params):
        return await self.api.call("GET", f"/api/v3/{path}", params=params, timeout=timeout)

    async def send(self, method: str, path: str, body=None, timeout: float | None = None, **params):
        return await self.api.call(method, f"/api/v3/{path}", json=body, params=params, timeout=timeout)

    async def check(self) -> str:
        info = await self.get("system/status")
        if not isinstance(info, dict) or info.get("appName") not in (None, self.label):
            other = info.get("appName") if isinstance(info, dict) else "something else"
            raise ConnectorError(f"This address belongs to {other}, not {self.label}.")
        return str(info.get("version", ""))

    async def warnings(self) -> list[str]:
        return [h["message"] for h in await self.get("health") if h.get("type") in ("warning", "error")]

    def to_title(self, item: dict) -> Title:
        raise NotImplementedError

    async def titles(self) -> list[Title]:
        return [self.to_title(i) for i in await self.get(self.path)]

    async def lookup(self, term: str) -> list[Title]:
        rows = await self.get(f"{self.path}/lookup", term=term, timeout=30)
        named = re.sub(r"\s*\(?(19|20)\d\d\)?$", "", term) or term
        found = [replace(self.to_title(i), known=self.fame(i) + exact(named, i["title"], i.get("originalTitle"))) for i in rows]
        return sorted((t for t in found if not t.ref.endswith(":0")), key=lambda t: t.known, reverse=True)

    @staticmethod
    def fame(item: dict) -> float:
        ratings = item.get("ratings") or {}
        return fame((ratings.get("tmdb") or ratings).get("votes"), item.get("popularity"))

    async def options(self) -> dict:
        profiles, folders = await asyncio.gather(self.get("qualityprofile"), self.get("rootfolder"))
        return {"profiles": [{"id": p["id"], "name": p["name"]} for p in profiles],
                "folders": [{"path": f["path"], "free": f.get("freeSpace")} for f in folders]}

    async def _placement(self, profile: int | None, folder: str | None) -> dict:
        options = await self.options()
        if not options["profiles"] or not options["folders"]:
            raise ConnectorError(f"{self.label} needs a quality profile and a root folder first.")
        ids = [p["id"] for p in options["profiles"]]
        paths = [f["path"] for f in options["folders"]]
        profile = profile or self.config.get("profile")
        folder = folder or self.config.get("folder")
        return {"qualityProfileId": profile if profile in ids else ids[0],
                "rootFolderPath": folder if folder in paths else paths[0]}

    async def _lookup_one(self, ref: str) -> dict:
        number = ref.split(":")[1]
        for item in await self.get(f"{self.path}/lookup", term=ref, timeout=30):
            if str(item.get(f"{self.prefix}Id")) == number:
                return item
        raise ConnectorError(f"{self.label} can't find this title any more.")

    async def grab(self, guid: str, indexer_id: int) -> None:
        await self.send("POST", "release", {"guid": guid, "indexerId": indexer_id}, timeout=60)

    async def watch(self, id: int, on: bool) -> None:
        """Turns monitoring of a whole title on or off, and makes sure of it. Which seasons it follows stays as it is."""
        x = await self.get(f"{self.path}/{id}")
        if bool(x.get("monitored")) == on:
            return
        failed = None
        try:
            await self.send("PUT", f"{self.path}/{id}", x | {"monitored": on})
        except ConnectorError as e:             # it can have worked all the same
            failed = e
        if bool((await self.get(f"{self.path}/{id}")).get("monitored")) != on:
            raise failed or ConnectorError(f"{self.label} didn't change whether it follows this title.")

    async def busy_with(self) -> set[int]:
        return {q.title_id for q in await self.queue() if q.title_id}

    async def rescan(self, id: int) -> None:
        """Looks at the files on disk again."""
        if self.kind == "series":
            await self.command("RescanSeries", seriesId=id)
        else:
            await self.command("RescanMovie", movieId=id)

    async def lift(self, id: int) -> None:
        key = "seriesId" if self.kind == "series" else "movieId"
        try:
            page = await self.get("blocklist", page=1, pageSize=1000, **{key + "s": id})
            # older versions ignore the filter, so look again: nothing of another title may go
            mine = [b["id"] for b in page.get("records", []) if b.get(key) == id]
            if mine:
                await self.send("DELETE", "blocklist/bulk", {"ids": mine})
        except ConnectorError:
            pass            # searching goes on without it

    async def command(self, name: str, **body) -> None:
        await self.send("POST", "command", {"name": name, **body})

    async def _releases(self, **params) -> list[dict]:
        found = await self.get("release", timeout=180, **params)
        rows = [{"guid": r["guid"], "indexer_id": r["indexerId"], "indexer": r.get("indexer"),
                 "title": r["title"], "size": r.get("size") or 0, "age": r.get("age") or 0,
                 "quality": ((r.get("quality") or {}).get("quality") or {}).get("name", ""),
                 "languages": [x["name"] for x in r.get("languages") or []],
                 "protocol": r.get("protocol"), "seeders": r.get("seeders"),
                 "score": r.get("customFormatScore") or 0,
                 "ok": not r.get("rejected"), "why": r.get("rejections") or []} for r in found]
        return sorted(rows, key=lambda r: not r["ok"])   # keeps the app's own ranking

    def queue_label(self, q: dict) -> tuple[int | None, str]:
        raise NotImplementedError

    async def queue(self) -> list[QueueItem]:
        page = await self.get("queue", page=1, pageSize=500, **self.queue_args)
        out = []
        for q in page.get("records", []):
            title_id, label = self.queue_label(q)
            problems = []
            if q.get("trackedDownloadStatus") in ("warning", "error") or q.get("status") in ("warning", "failed"):
                for m in q.get("statusMessages") or []:
                    problems += m.get("messages") or ([m["title"]] if m.get("title") else [])
                if q.get("errorMessage"):
                    problems.append(q["errorMessage"])
                problems = list(dict.fromkeys(problems)) or [f"{self.label} reports a problem without details."]
            tracked = q.get("trackedDownloadState")
            state = {"importPending": "import waiting", "importBlocked": "import blocked",
                     "importing": "importing", "failedPending": "failed"}.get(tracked, q.get("status") or "queued")
            out.append(QueueItem(q["id"], q.get("downloadId"), title_id, label, q.get("title") or label,
                                 q.get("size") or 0, q.get("sizeleft") or 0, state,
                                 q.get("downloadClient"), q.get("protocol"), problems))
        return out

    async def drop(self, queue_id: int, retry: bool) -> None:
        # blocklisting makes the app search for a different release
        await self.send("DELETE", f"queue/{queue_id}", removeFromClient="true",
                        blocklist=str(retry).lower(), skipRedownload=str(not retry).lower())


class Sonarr(Arr):
    label, kind, path, prefix = "Sonarr", "series", "series", "tvdb"
    queue_args = {"includeSeries": "true", "includeEpisode": "true"}

    def to_title(self, s: dict) -> Title:
        stats = s.get("statistics") or {}
        have, total = stats.get("episodeFileCount") or 0, stats.get("episodeCount") or 0
        seasons, gaps = [], False
        for x in s.get("seasons") or []:
            st = x.get("statistics") or {}
            row = {"number": x["seasonNumber"], "monitored": bool(x.get("monitored")),
                   "have": st.get("episodeFileCount") or 0, "total": st.get("totalEpisodeCount") or 0}
            seasons.append(row)
            gaps |= row["number"] > 0 and not row["monitored"] and row["have"] < row["total"]
        state = None
        if s.get("id"):
            if have and have >= total:
                state = "partial" if gaps else "available"
            elif have:
                state = "partial"
            else:
                state = "unreleased" if s.get("status") == "upcoming" else "wanted"
        return Title("series", f"tvdb:{s.get('tvdbId') or 0}", s["title"], s.get("year") or None,
                     s.get("overview") or "", poster_of(s), s.get("id") or None, state, have, total,
                     stats.get("sizeOnDisk") or 0, bool(s.get("monitored")), s.get("added"), seasons,
                     airing={"continuing": "continuing", "ended": "ended", "upcoming": "upcoming"}.get(s.get("status")))

    async def add(self, ref, scope="all", profile=None, folder=None) -> int:
        monitor = {"all": "all", "first": "firstSeason", "last": "lastSeason", "future": "future"}[scope]
        item = await self._lookup_one(ref)
        item.pop("id", None)
        item |= await self._placement(profile, folder)
        item |= {"monitored": True, "seasonFolder": True,
                 "addOptions": {"monitor": monitor, "searchForMissingEpisodes": scope != "future"}}
        return (await self.send("POST", "series", item, timeout=60))["id"]

    async def want_all(self, id: int) -> None:
        s = await self.get(f"series/{id}")
        s["monitored"] = True
        for x in s["seasons"]:
            if x["seasonNumber"] > 0:
                x["monitored"] = True
        await self.send("PUT", f"series/{id}", s)
        await self.lift(id)
        await self.search_now(id)

    async def watch_season(self, id: int, season: int, on: bool) -> None:
        s = await self.get(f"series/{id}")
        for x in s["seasons"]:
            if x["seasonNumber"] == season:
                x["monitored"] = on
            elif on and not s["monitored"]:         # only the season that was asked for, not the others that were on when the series went off
                x["monitored"] = False
        if on:
            s["monitored"] = True
        await self.send("PUT", f"series/{id}", s)
        if on:
            await self.lift(id)
            await self.search_now(id, season)

    async def remove(self, id, delete_files) -> None:
        await self.send("DELETE", f"series/{id}", deleteFiles=str(delete_files).lower())

    async def search_now(self, id, season=None) -> None:
        if season is None:
            await self.command("SeriesSearch", seriesId=id)
        else:
            await self.command("SeasonSearch", seriesId=id, seasonNumber=season)

    async def search_many(self, wanted) -> None:
        await super().search_many({id: None for id, only in wanted.items() if only is None})
        if episodes := [e for only in wanted.values() for e in only or []]:
            await self.command("EpisodeSearch", episodeIds=episodes)

    async def unfollow(self, episodes) -> None:
        await self.send("PUT", "episode/monitor", {"episodeIds": episodes, "monitored": False})

    async def releases(self, id, season=None, episode_id=None) -> list[dict]:
        if episode_id is not None:
            return await self._releases(episodeId=episode_id)
        if season is None:
            raise ConnectorError("Choose a season or episode first.")
        return await self._releases(seriesId=id, seasonNumber=season)

    async def episodes(self, id) -> list[dict]:
        return [{"id": e["id"], "season": e["seasonNumber"], "number": e["episodeNumber"],
                 "title": e.get("title") or "", "date": e.get("airDateUtc"),
                 "have": bool(e.get("hasFile")), "monitored": bool(e.get("monitored"))}
                for e in await self.get("episode", seriesId=id)]

    def queue_label(self, q):
        show, e = q.get("series") or {}, q.get("episode") or {}
        if not show:
            return None, q.get("title") or "Unknown"
        code = f" S{e['seasonNumber']:02}E{e['episodeNumber']:02}" if e else ""
        return q.get("seriesId"), show["title"] + code

    @staticmethod
    def _episode(e: dict) -> dict:
        return {"kind": "series", "title_id": e["seriesId"], "title": (e.get("series") or {}).get("title", ""),
                "detail": f"S{e['seasonNumber']:02}E{e['episodeNumber']:02} {e.get('title') or ''}".strip(),
                "date": e.get("airDateUtc"), "have": bool(e.get("hasFile"))}

    async def calendar(self, start, end) -> list[dict]:
        return [self._episode(e) for e in await self.get(
            "calendar", start=start.isoformat(), end=end.isoformat(), includeSeries="true")]

    async def missing(self, limit=50) -> dict:
        page = await self.get("wanted/missing", page=1, pageSize=limit, includeSeries="true", monitored="true",
                              sortKey="episodes.airDateUtc", sortDirection="descending")
        return {"total": page.get("totalRecords", 0),
                "items": [self._episode(e) | {"episode_id": e["id"]} for e in page.get("records", [])]}


class Radarr(Arr):
    label, kind, path, prefix = "Radarr", "film", "movie", "tmdb"
    queue_args = {"includeMovie": "true"}

    def to_title(self, m: dict) -> Title:
        have = bool(m.get("hasFile"))
        state = None
        if m.get("id"):
            state = "available" if have else ("wanted" if m.get("isAvailable") else "unreleased")
        return Title("film", f"tmdb:{m.get('tmdbId') or 0}", m["title"], m.get("year") or None,
                     m.get("overview") or "", poster_of(m), m.get("id") or None, state, int(have), 1,
                     m.get("sizeOnDisk") or (m.get("statistics") or {}).get("sizeOnDisk") or 0,
                     bool(m.get("monitored")), m.get("added"),
                     dates={k: m[v] for k, v in (("cinema", "inCinemas"), ("digital", "digitalRelease"), ("disc", "physicalRelease")) if m.get(v)})

    async def add(self, ref, scope="all", profile=None, folder=None) -> int:
        item = await self._lookup_one(ref)
        item.pop("id", None)
        item |= await self._placement(profile, folder)
        item |= {"monitored": True, "minimumAvailability": "released",
                 "addOptions": {"monitor": "movieOnly", "searchForMovie": True}}
        return (await self.send("POST", "movie", item, timeout=60))["id"]

    async def want_all(self, id) -> None:
        m = await self.get(f"movie/{id}")
        if not m.get("monitored"):
            await self.send("PUT", f"movie/{id}", m | {"monitored": True})
        await self.lift(id)
        await self.search_now(id)

    async def remove(self, id, delete_files) -> None:
        await self.send("DELETE", f"movie/{id}", deleteFiles=str(delete_files).lower())

    async def search_now(self, id, season=None) -> None:
        await self.command("MoviesSearch", movieIds=[id])

    async def releases(self, id, season=None, episode_id=None) -> list[dict]:
        return await self._releases(movieId=id)

    def queue_label(self, q):
        m = q.get("movie")
        if not m:
            return None, q.get("title") or "Unknown"
        return q.get("movieId"), f"{m['title']} ({m['year']})" if m.get("year") else m["title"]

    async def calendar(self, start, end) -> list[dict]:
        out, (first, last) = [], own_days(start, end)
        for m in await self.get("calendar", start=f"{first}T00:00:00Z", end=f"{last}T23:59:59Z"):
            for key, text in (("inCinemas", "In cinemas"), ("digitalRelease", "Digital release"),
                              ("physicalRelease", "Disc release")):
                d = when(m.get(key))
                if d and first <= d.date().isoformat() <= last:
                    out.append({"kind": "film", "title_id": m["id"], "title": m["title"], "detail": text,
                                "date": m[key], "have": bool(m.get("hasFile"))})
        return out

    async def missing(self, limit=50) -> dict:
        page = await self.get("wanted/missing", page=1, pageSize=limit, monitored="true")
        return {"total": page.get("totalRecords", 0),
                "items": [{"kind": "film", "title_id": m["id"], "title": m["title"],
                           "detail": str(m.get("year") or ""), "date": m.get("digitalRelease"), "have": False}
                          for m in page.get("records", [])]}

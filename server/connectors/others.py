"""Prowlarr, NZBGet and Bazarr."""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from urllib.parse import urlsplit, urlunsplit

from .arr import when
from .base import ConnectorError, Download, Downloader, Indexers, Subtitles
from .http import Api

MB = 1024 * 1024


class Prowlarr(Indexers):
    label = "Prowlarr"

    def __init__(self, config, transport=None):
        super().__init__(config)
        self.api = Api(self.label, config["url"], {"X-Api-Key": config.get("api_key", "")}, transport=transport)

    async def close(self):
        await self.api.close()

    async def get(self, path):
        return await self.api.call("GET", f"/api/v1/{path}")

    async def check(self) -> str:
        info = await self.get("system/status")
        if info.get("appName") not in (None, "Prowlarr"):
            raise ConnectorError(f"This address belongs to {info['appName']}, not Prowlarr.")
        return str(info.get("version", ""))

    async def warnings(self) -> list[str]:
        return [h["message"] for h in await self.get("health") if h.get("type") in ("warning", "error")]

    async def indexers(self) -> list[dict]:
        rows, status, stats = await asyncio.gather(
            self.get("indexer"), self.get("indexerstatus"), self.get("indexerstats"))
        now = datetime.now(timezone.utc)
        off = {s["indexerId"]: s.get("disabledTill") for s in status
               if (when(s.get("disabledTill")) or now) > now}
        numbers = {s["indexerId"]: s for s in stats.get("indexers") or []}
        return [{"name": i["name"], "protocol": i.get("protocol"), "enabled": bool(i.get("enable")),
                 "paused_until": off.get(i["id"]),
                 "searches": numbers.get(i["id"], {}).get("numberOfQueries", 0),
                 "grabs": numbers.get(i["id"], {}).get("numberOfGrabs", 0),
                 "failed": numbers.get(i["id"], {}).get("numberOfFailedQueries", 0)} for i in rows]


    async def details(self) -> list[dict]:
        """What Huisbios needs to take an indexer over. Prowlarr hides the API keys."""
        out = []
        for i in await self.get("indexer"):
            field = {f.get("name"): f.get("value") for f in i.get("fields") or []}
            suggest = ""
            if i.get("implementation") in ("Torznab", "Newznab") and str(field.get("baseUrl") or "").startswith("http"):
                suggest = field["baseUrl"].rstrip("/") + "/" + str(field.get("apiPath") or "/api").strip("/")
            out.append({"prowlarr_id": i["id"], "name": i["name"], "protocol": "usenet" if i.get("protocol") == "usenet" else "torrent",
                        "on": bool(i.get("enable")), "suggest": suggest})
        return out

    async def search(self, query: str, category: int | None = None, only: list[int] | None = None, protocol: str = "torrent") -> list[dict]:
        """Without a query, most indexers answer with their latest."""
        params = {"query": query, "type": "search", "indexerIds": only or [-2 if protocol == "torrent" else -1], "limit": 200}
        if category:
            params["categories"] = [category]
        rows = await self.api.call("GET", "/api/v1/search", params=params, timeout=120)
        out = []
        for r in rows:
            if r.get("protocol") != protocol:
                continue
            magnet, url = r.get("magnetUrl"), r.get("downloadUrl")
            if magnet and not magnet.startswith("magnet:"):     # Prowlarr wraps magnets in a link of its own
                magnet, url = None, magnet
            if not magnet and r.get("infoHash"):
                magnet = "magnet:?xt=urn:btih:" + r["infoHash"]
            # Prowlarr's own links can carry a different host name than the one that works from here
            if url and "/download?" in url and "apikey=" in url:
                url = self.own(url)
            out.append({"title": r["title"], "source": r.get("indexer"), "size": r.get("size") or 0, "seeds": r.get("seeders"),
                        "leeches": r.get("leechers"), "date": r.get("publishDate"), "grabs": r.get("grabs"), "vpn": protocol == "torrent", "magnet": magnet, "url": url, "imdb": str(r.get("imdbId") or "")})
        return out

    def own(self, url: str) -> str:
        there, here = urlsplit(url), urlsplit(self.config["url"])
        return urlunsplit(there._replace(scheme=here.scheme, netloc=here.netloc))


class Nzbget(Downloader):
    label = "NZBGet"
    needs = ("url", "username", "password")
    ACTIONS = {"pause": "GroupPause", "resume": "GroupResume", "top": "GroupMoveTop", "delete": "GroupDelete"}

    def __init__(self, config, transport=None):
        super().__init__(config)
        self.api = Api(self.label, config["url"], auth=(config.get("username", ""), config.get("password", "")),
                       transport=transport)

    async def close(self):
        await self.api.close()

    async def rpc(self, method: str, *params):
        body = await self.api.call("POST", "/jsonrpc", json={"method": method, "params": list(params), "id": 1})
        if not isinstance(body, dict):
            raise ConnectorError("NZBGet sent an unexpected answer. Check the address.")
        if body.get("error"):
            raise ConnectorError(f"NZBGet: {body['error'].get('message', 'unknown error')}")
        return body.get("result")

    async def done(self, method: str, *params) -> None:
        if await self.rpc(method, *params) is False:
            raise ConnectorError("NZBGet refused. The download may already be finished.")

    async def check(self) -> str:
        return str(await self.rpc("version"))

    async def status(self) -> dict:
        s = await self.rpc("status")
        return {"speed": s.get("DownloadRate", 0), "left": s.get("RemainingSizeMB", 0) * MB,
                "paused": bool(s.get("DownloadPaused")), "limit": s.get("DownloadLimit", 0) // 1024,
                "free": s.get("FreeDiskSpaceMB", 0) * MB}

    async def downloads(self) -> list[Download]:
        out = []
        for g in await self.rpc("listgroups", 0):
            raw = g.get("Status", "")
            state = {"QUEUED": "queued", "PAUSED": "paused", "DOWNLOADING": "downloading",
                     "FETCHING": "downloading"}.get(raw, "unpacking")
            detail = ""
            if state == "unpacking":
                detail = raw.replace("_", " ").capitalize()
            elif g.get("Health", 1000) < 1000:
                detail = f"Health {g['Health'] / 10:.1f}%"
            link = next((str(p["Value"]) for p in g.get("Parameters") or [] if p.get("Name") == "drone"), None)
            out.append(Download(g["NZBID"], g["NZBName"], g.get("FileSizeMB", 0) * MB,
                                g.get("RemainingSizeMB", 0) * MB, state, detail, link or str(g["NZBID"])))
        return out

    async def history(self, limit=30) -> list[dict]:
        return [{"name": h.get("Name") or h.get("NZBName"), "size": h.get("FileSizeMB", 0) * MB,
                 "ok": h.get("Status", "").startswith("SUCCESS"), "status": h.get("Status", ""),
                 "date": datetime.fromtimestamp(h.get("HistoryTime", 0), timezone.utc).isoformat()}
                for h in (await self.rpc("history", False))[:limit]]

    async def pause(self):
        await self.done("pausedownload")

    async def resume(self):
        await self.done("resumedownload")

    async def limit(self, kb_per_second):
        await self.done("rate", kb_per_second)

    async def act(self, id, action):
        await self.done("editqueue", self.ACTIONS[action], "", [id])


class Bazarr(Subtitles):
    label = "Bazarr"

    def __init__(self, config, transport=None):
        super().__init__(config)
        self.api = Api(self.label, config["url"], {"X-API-KEY": config.get("api_key", "")}, transport=transport)

    async def close(self):
        await self.api.close()

    async def check(self) -> str:
        info = await self.api.call("GET", "/api/system/status")
        return str((info.get("data") or {}).get("bazarr_version", ""))

    async def wanted(self, limit=50) -> dict:
        eps, films = await asyncio.gather(*(
            self.api.call("GET", f"/api/{x}/wanted", params={"start": 0, "length": limit})
            for x in ("episodes", "movies")))

        def langs(x):
            return [{"name": s["name"], "code": s["code2"], "forced": bool(s.get("forced")), "hi": bool(s.get("hi"))}
                    for s in x.get("missing_subtitles") or []]
        items = [{"kind": "series", "title": e["seriesTitle"], "series_id": e["sonarrSeriesId"],
                  "id": e["sonarrEpisodeId"], "detail": f"{e['episode_number']} {e.get('episodeTitle') or ''}".strip(),
                  "languages": langs(e)} for e in eps["data"]]
        items += [{"kind": "film", "title": m["title"], "id": m["radarrId"], "detail": "", "languages": langs(m)}
                  for m in films["data"]]
        return {"total": eps["total"] + films["total"], "items": items}

    async def fetch(self, item) -> None:
        params = {"language": item["code"], "forced": str(item["forced"]).capitalize(),
                  "hi": str(item["hi"]).capitalize()}
        if item["kind"] == "series":
            path, params = "episodes", params | {"seriesid": item["series_id"], "episodeid": item["id"]}
        else:
            path, params = "movies", params | {"radarrid": item["id"]}
        await self.api.call("PATCH", f"/api/{path}/subtitles", params=params, timeout=120)

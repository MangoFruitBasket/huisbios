"""Stand-ins for Sonarr, Radarr, Prowlarr, NZBGet and Bazarr, with invented titles.

Run `python -m tests.fakes` to try the app without touching your real setup.
Every call is recorded, so tests can compare it with the official API descriptions.
"""
import asyncio
import os
import copy
from datetime import datetime, timedelta, timezone

import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, Response

KEY = "test-key"
NOW = datetime.now(timezone.utc)
PORTS = {"sonarr": 18989, "radarr": 17878, "prowlarr": 19696, "nzbget": 16789, "bazarr": 16767, "guide": 16768}
CALLS: list[tuple[str, str, str, tuple]] = []


def iso(**kw):
    return (NOW + timedelta(**kw)).isoformat().replace("+00:00", "Z")


def make(name):
    app = FastAPI()

    @app.middleware("http")
    async def key(request: Request, call_next):
        if request.url.path.startswith("/_"):
            return await call_next(request)
        CALLS.append((name, request.method.lower(), request.url.path, tuple(request.query_params)))
        if name == "nzbget":
            import base64
            if request.headers.get("authorization") != "Basic " + base64.b64encode(b"nzbget:secret").decode():
                return JSONResponse({}, 401)
        elif request.headers.get("x-api-key") != KEY:
            return JSONResponse({"error": "Unauthorized"}, 401)
        return await call_next(request)

    @app.get("/_calls")
    async def calls():
        return CALLS
    return app


def season(n, mon, have, total):
    return {"seasonNumber": n, "monitored": mon, "statistics": {"episodeFileCount": have, "totalEpisodeCount": total}}


def show(id, tvdb, title, year, seasons, status="continuing", **kw):
    have = sum(s["statistics"]["episodeFileCount"] for s in seasons)
    count = sum(s["statistics"]["totalEpisodeCount"] for s in seasons if s["monitored"])
    return {"id": id, "tvdbId": tvdb, "title": title, "year": year, "status": status, "monitored": True, "images": [],
            "overview": f"An invented series called {title}, used for testing.", "seasons": seasons, "added": iso(days=-id),
            "qualityProfileId": 4, "path": f"/tv/{title}",
            "statistics": {"episodeFileCount": have, "episodeCount": count, "sizeOnDisk": have * 2_100_000_000}} | kw


SERIES = {s["id"]: s for s in [
    show(1, 1001, "Lighthouse North", 2021, [season(0, False, 0, 2), season(1, True, 8, 8), season(2, True, 8, 8)]),
    show(2, 1002, "The Tide Tables", 2019, [season(1, True, 10, 10), season(2, True, 6, 10)]),
    show(3, 1003, "Polder", 2024, [season(1, True, 6, 6), season(2, False, 0, 6)]),
    show(4, 1004, "Night Ferry", 2026, [season(1, True, 0, 0)], "upcoming"),
    show(5, 1005, "103 Doors", 2022, [season(1, True, 0, 9)]),
]}
NEW_SERIES = [show(0, 2001, "Tidewater Kitchen", 2023, [season(1, False, 0, 8), season(2, False, 0, 8)]),
              show(0, 2002, "Signal Box", 2020, [season(1, False, 0, 6)]),
              show(0, 2003, "Broken Upstream", 2020, [season(1, False, 0, 6)])]


def movie(id, tmdb, title, year, has, available=True):
    return {"id": id, "tmdbId": tmdb, "title": title, "year": year, "hasFile": has, "isAvailable": available, "monitored": True,
            "images": [], "overview": f"An invented film called {title}, used for testing.", "added": iso(days=-id, hours=-5),
            "sizeOnDisk": 9_400_000_000 if has else 0, "status": "released" if available else "announced", "minimumAvailability": "released", "qualityProfileId": 4} | ({"path": f"/data/movie/{title} ({year})"} if id else {})


MOVIES = {m["id"]: m for m in [movie(1, 501, "The Long Low Tide", 2018, True), movie(2, 502, "Paper Harbour", 2025, False),
                               movie(3, 503, "Winter Timetable", 2026, False, False), movie(4, 504, "Copper Sky", 2011, True)]}
MOVIES[3]["digitalRelease"] = iso(days=4)
NEW_MOVIES = [movie(0, 601, "Tide and Tin", 2022, False), movie(0, 602, "Tidal Post", 2017, False)]


def episode(id, sid, s, e, title, have=False, **t):
    return {"id": id, "seriesId": sid, "seasonNumber": s, "episodeNumber": e, "title": title, "airDateUtc": iso(**t),
            "hasFile": have, "monitored": True}


EPISODES = [episode(11, 1, 2, 9, "Fog Signal", hours=3), episode(12, 2, 2, 7, "Spring Tide", days=-9), episode(13, 2, 2, 8, "Neap", days=-2),
            episode(14, 2, 2, 11, "Slack Water", days=2), episode(15, 4, 1, 1, "Departure", days=5), episode(16, 2, 1, 1, "High Water", True, days=-700)]


def arr(name, plural, table, new, key):
    app = make(name)
    label = name.capitalize()
    app.state.log = []
    app.state.queue = []

    @app.get("/_log")
    async def log():
        return app.state.log

    @app.get("/api/v3/system/status")
    async def status():
        return {"appName": label, "version": "4.0.0-test"}

    @app.get("/api/v3/health")
    async def health():
        return [{"source": "RootFolderCheck", "type": "warning", "message": "Downloads folder is almost full"}] if name == "sonarr" else []

    @app.get("/api/v3/qualityprofile")
    async def profiles():
        return [{"id": 4, "name": "HD-1080p"}, {"id": 7, "name": "Ultra-HD"}]

    @app.get("/api/v3/rootfolder")
    async def folders():
        return [{"id": 1, "path": f"/data/{plural}", "freeSpace": 2_400_000_000_000}]

    @app.get(f"/api/v3/{plural}")
    async def titles():
        return list(table.values())

    @app.get(f"/api/v3/{plural}/lookup")
    async def lookup(term: str):
        pool = [{k: v for k, v in x.items() if k != "id"} for x in [*table.values(), *new]]
        if ":" in term:
            return [x for x in pool if str(x[key]) == term.split(":")[1]]
        return [x for x in pool if term.lower() in x["title"].lower()]

    id_name = "seriesId" if plural == "series" else "movieId"
    app.state.blocked = [{"id": n, id_name: n % 2 + 1, "sourceTitle": f"Broken {n}"} for n in range(1, 5)]

    @app.get("/api/v3/blocklist")
    async def blocklist():          # like an older version: takes no notice of the filter
        return {"totalRecords": len(app.state.blocked), "records": app.state.blocked}

    @app.delete("/api/v3/blocklist/bulk")
    async def lift(request: Request):
        ids = (await request.json())["ids"]
        app.state.blocked = [b for b in app.state.blocked if b["id"] not in ids]
        app.state.log.append(["LIFT", ids])

    @app.get(f"/api/v3/{plural}/{{id}}")
    async def one(id: int):
        return table[id]

    @app.put(f"/api/v3/{plural}/{{id}}")
    async def put(id: int, request: Request):
        table[id] = await request.json()
        app.state.log.append(["PUT", id])
        return table[id]

    @app.post(f"/api/v3/{plural}")
    async def add(request: Request):
        await asyncio.sleep(.2)
        x = await request.json()
        if x["title"] == "Broken Upstream":
            return JSONResponse([{"propertyName": "Path", "errorMessage": "Path is already configured for an existing series"}], 400)
        if any(t[key] == x[key] for t in table.values()):
            return JSONResponse([{"errorMessage": "This has already been added"}], 400)
        assert x["qualityProfileId"] and x["rootFolderPath"] and "id" not in x
        x["id"] = max(table) + 1
        x["added"] = iso()
        table[x["id"]] = x
        app.state.log.append(["ADD", x["title"], x["addOptions"], x["qualityProfileId"], x["rootFolderPath"]])
        return JSONResponse(x, 201)

    @app.delete(f"/api/v3/{plural}/{{id}}")
    async def delete(id: int, deleteFiles: bool = False):
        if not table.pop(id, None):
            return JSONResponse({"message": "NotFound"}, 404)
        app.state.log.append(["DELETE", id, deleteFiles])

    @app.post("/api/v3/command")
    async def command(request: Request):
        app.state.log.append(["COMMAND", await request.json()])
        return JSONResponse({"id": 1}, 201)

    @app.get("/api/v3/release")
    async def releases():
        q = {"quality": {"name": "WEBDL-1080p"}}
        base = {"indexerId": 3, "indexer": "Example Indexer", "quality": q, "languages": [{"name": "English"}], "protocol": "usenet"}
        return [base | {"guid": "g1", "title": "Example.Release.1080p.WEB.h264-TEST", "size": 3_200_000_000, "age": 12, "rejected": False, "rejections": []},
                base | {"guid": "g2", "title": "Example.Release.480p.x264-TEST", "size": 400_000_000, "age": 1, "rejected": True, "rejections": ["Quality is not wanted in profile"]}]

    @app.post("/api/v3/release")
    async def grab(request: Request):
        app.state.log.append(["GRAB", await request.json()])
        return {}

    @app.get("/api/v3/queue")
    async def queue():
        return {"totalRecords": len(app.state.queue), "records": app.state.queue}

    @app.delete("/api/v3/queue/{id}")
    async def drop(id: int, request: Request):
        app.state.queue[:] = [q for q in app.state.queue if q["id"] != id]
        app.state.log.append(["DROP", id, dict(request.query_params)])
    return app


sonarr = arr("sonarr", "series", SERIES, NEW_SERIES, "tvdbId")
radarr = arr("radarr", "movie", MOVIES, NEW_MOVIES, "tmdbId")


def queued(id, ep, did, **kw):
    return {"id": id, "seriesId": ep["seriesId"], "episodeId": ep["id"], "series": {"title": SERIES[ep["seriesId"]]["title"]}, "episode": ep,
            "downloadId": did, "title": "The.Tide.Tables.S02.1080p.WEB.h264-TEST", "size": 8e9, "sizeleft": 5e9, "status": "downloading",
            "trackedDownloadStatus": "ok", "trackedDownloadState": "downloading", "downloadClient": "NZBGet", "protocol": "usenet"} | kw


sonarr.state.queue = [queued(71, EPISODES[1], "ABCDEF01"), queued(72, EPISODES[2], "ABCDEF01"),
                      queued(73, episode(19, 5, 1, 1, "Door One"), "TORRENT9", title="103.Doors.S01E01.720p.x264-TEST", size=9e8, sizeleft=0, status="completed",
                             trackedDownloadStatus="warning", trackedDownloadState="importPending", downloadClient="Transmission", protocol="torrent",
                             statusMessages=[{"title": "103.Doors", "messages": ["No files found are eligible for import"]}])]


@sonarr.get("/api/v3/episode")
async def episodes(seriesId: int):
    return [e for e in EPISODES if e["seriesId"] == seriesId]


@sonarr.put("/api/v3/episode/monitor")
async def monitor(request: Request):
    sonarr.state.log.append(["MONITOR", await request.json()])
    return []


@sonarr.get("/api/v3/episodefile")
async def episode_files(seriesId: int):
    return []


@sonarr.get("/api/v3/calendar")
async def s_calendar(start: datetime, end: datetime):
    return [e | {"series": {"title": SERIES[e["seriesId"]]["title"]}} for e in EPISODES
            if start <= datetime.fromisoformat(e["airDateUtc"]) <= end and e["seriesId"] in SERIES]


@sonarr.get("/api/v3/wanted/missing")
async def s_missing():
    rows = [e | {"series": {"title": SERIES[e["seriesId"]]["title"]}} for e in EPISODES[1:3]]
    return {"totalRecords": len(rows), "records": rows}


@sonarr.get("/api/v3/history/since")
async def s_since(date: datetime, eventType: str = ""):
    h = {"seriesId": 1, "sourceTitle": "Lighthouse.North.S01.1080p.WEB-DL-GRP", "downloadId": "ABC"}
    return [] if eventType else [h | {"id": n, "eventType": "grabbed", "date": iso(days=-9), "data": {"indexer": "Example Indexer (Prowlarr)", "size": "4000", "protocol": "1"}} for n in (1, 2)] + [
        h | {"id": n, "eventType": "downloadFolderImported", "date": iso(days=-8), "data": {}} for n in (3, 4)]


@radarr.get("/api/v3/calendar")
async def r_calendar():
    return [MOVIES[3]]


@radarr.get("/api/v3/wanted/missing")
async def r_missing():
    return {"totalRecords": 1, "records": [MOVIES[2]]}


@radarr.get("/api/v3/config/naming")
async def r_naming():
    return {"renameMovies": True, "standardMovieFormat": "{Movie Title} ({Release Year}) {Quality Full}", "movieFolderFormat": "{Movie Title} ({Release Year})"}


@radarr.get("/api/v3/collection")
async def r_collections():
    return []


@radarr.get("/api/v3/history/since")
async def r_history(eventType: str = ""):
    return [] if eventType else [{"id": 1, "movieId": 1, "sourceTitle": "Copper.Sky.2011.1080p", "downloadId": "X", "eventType": "downloadFailed", "date": iso(days=-3), "data": {"message": "Unpacking failed"}}]


prowlarr = make("prowlarr")


@prowlarr.get("/api/v1/{what}")
async def p(what: str):
    return {"health": [], "indexer": [{"id": 1, "name": "Example Indexer", "protocol": "usenet", "enable": True, "implementation": "Newznab",
                                       "fields": [{"name": "baseUrl", "value": f"http://127.0.0.1:{PORTS['bazarr']}/_nzb"}, {"name": "apiPath", "value": "/api"}, {"name": "apiKey", "value": "********"}]},
                                      {"id": 2, "name": "Second Indexer", "protocol": "torrent", "enable": True, "implementation": "Cardigann", "fields": []}],
            "indexerstatus": [{"id": 1, "indexerId": 2, "disabledTill": iso(hours=2)}],
            "search": [{"title": "Open Island 1.4 amd64", "indexer": "Second Indexer", "protocol": "torrent", "size": 2_600_000_000, "seeders": 210, "leechers": 4, "publishDate": iso(days=-3),
                        "downloadUrl": "http://prowlarr.local:9696/2/download?apikey=secret-key&link=abc&file=x"},
                       {"title": "Harbour Sounds field recordings", "indexer": "Second Indexer", "protocol": "torrent", "size": 740_000_000, "seeders": 38, "leechers": 1, "publishDate": iso(days=-40), "infoHash": "a" * 40},
                       {"title": "A usenet result", "indexer": "Example Indexer", "protocol": "usenet", "size": 5}],
            "indexerstats": {"indexers": [{"indexerId": 1, "indexerName": "Example Indexer", "numberOfQueries": 412, "numberOfGrabs": 37, "numberOfFailedQueries": 2}]}}[what]


@prowlarr.get("/api/v1/system/status")
async def p_status():
    return {"appName": "Prowlarr", "version": "2.0.0-test"}

nzbget = make("nzbget")
NZB = {"DownloadPaused": False, "DownloadLimit": 0}
GROUPS = [{"NZBID": 5, "NZBName": "The.Tide.Tables.S02.1080p.WEB.h264-TEST", "Status": "DOWNLOADING", "FileSizeMB": 7629, "RemainingSizeMB": 4700, "Health": 1000,
           "Parameters": [{"Name": "drone", "Value": "abcdef01"}]},
          {"NZBID": 6, "NZBName": "Something.Added.By.Hand", "Status": "QUEUED", "FileSizeMB": 1200, "RemainingSizeMB": 1200, "Health": 987, "Parameters": []}]


@nzbget.post("/jsonrpc")
async def rpc(request: Request):
    b = await request.json()
    m, a = b["method"], b["params"]
    if m == "version":
        r = "25.0-test"
    elif m == "status":
        r = NZB | {"DownloadRate": 0 if NZB["DownloadPaused"] else 38_000_000, "RemainingSizeMB": 5900, "FreeDiskSpaceMB": 812_000}
    elif m == "listgroups":
        r = GROUPS
    elif m == "history":
        r = [{"NZBID": 3, "Name": "Copper.Sky.2011.1080p", "Status": "SUCCESS/ALL", "FileSizeMB": 9000, "HistoryTime": int(NOW.timestamp()) - 9000},
             {"NZBID": 2, "Name": "Old.Release", "Status": "FAILURE/HEALTH", "FileSizeMB": 900, "HistoryTime": int(NOW.timestamp()) - 99000}]
    elif m in ("pausedownload", "resumedownload"):
        NZB["DownloadPaused"], r = m == "pausedownload", True
    elif m == "rate":
        NZB["DownloadLimit"], r = a[0] * 1024, True
    elif m == "editqueue":
        cmd, _, ids = a
        hit = [g for g in GROUPS if g["NZBID"] in ids]
        r = bool(hit)
        for g in hit:
            if cmd == "GroupPause": g["Status"] = "PAUSED"
            if cmd == "GroupResume": g["Status"] = "QUEUED"
            if cmd == "GroupDelete": GROUPS.remove(g)
    else:
        return {"error": {"code": 1, "message": "Invalid procedure"}}
    return {"version": "1.1", "result": r}

bazarr = make("bazarr")
SUB = [{"name": "Dutch", "code2": "nl", "code3": "nld", "forced": False, "hi": False}]


@bazarr.get("/api/system/status")
async def b_status():
    return {"data": {"bazarr_version": "1.5-test"}}


@bazarr.get("/api/episodes/wanted")
async def b_eps():
    return {"total": 1, "data": [{"seriesTitle": "Polder", "episode_number": "1x02", "episodeTitle": "Dike", "missing_subtitles": SUB, "sonarrSeriesId": 3, "sonarrEpisodeId": 31}]}


@bazarr.get("/api/movies/wanted")
async def b_mov():
    return {"total": 1, "data": [{"title": "Copper Sky", "radarrId": 4, "missing_subtitles": SUB}]}


@bazarr.patch("/api/episodes/subtitles", status_code=204)
async def b_fetch(seriesid: int, episodeid: int, language: str, forced: str, hi: str):
    if (language, forced, hi) != ("nl", "False", "False"):
        raise HTTPException(400)


@bazarr.get("/_nzb/api")       # an indexer that talks Newznab itself, on whatever port was free
async def newznab(t: str, apikey: str = "", q: str = ""):
    from fastapi import Response
    if t == "caps":
        return Response("<caps/>", media_type="text/xml")
    if apikey != "own-key":
        return Response('<error code="100" description="Incorrect user credentials"/>', media_type="text/xml")
    return Response('<rss xmlns:torznab="http://torznab.com/schemas/2015/feed"><channel><item><title>Quiet Canal photo set</title><link>magnet:?xt=urn:btih:' + "b" * 40 +
                    '</link><torznab:attr name="seeders" value="900"/></item></channel></rss>', media_type="text/xml")


# DuckDNS, and a page that tells your own address
HOME = {"ip": "203.0.113.7", "told": []}


@prowlarr.get("/_ip")
async def my_ip(become: str = ""):
    from fastapi.responses import PlainTextResponse
    HOME["ip"] = become or HOME["ip"]
    return PlainTextResponse(HOME["ip"])


@prowlarr.get("/_duck")
async def duck(domains: str, token: str, ip: str):
    from fastapi.responses import PlainTextResponse
    good = (domains, token) == ("sieb-test", "1234abcd-token")
    if good:
        HOME["told"].append(ip)
    return PlainTextResponse("OK" if good else "KO")


# a torrent site without a feed, and the list that describes it
@prowlarr.get("/_sites.zip")
async def site_list():
    import io
    import zipfile
    from fastapi import Response
    from tests.sites import HARBOUR, PRIVATE
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        z.writestr("Indexers/definitions/v11/harbour.yml", HARBOUR.replace("https://harbour.example/", f"http://127.0.0.1:{PORTS['prowlarr']}/_harbour/"))
        z.writestr("Indexers/definitions/v11/private.yml", PRIVATE)
    return Response(b.getvalue(), media_type="application/zip")


@prowlarr.get("/_harbour/{path:path}")
async def harbour(path: str, request: Request):
    from fastapi.responses import HTMLResponse
    from tests.sites import DETAIL, page
    return HTMLResponse(DETAIL if path.startswith("t/") else page(request.query_params.get("q", "")))


# TVmaze and TheXEM in one, for the series engine
guide = FastAPI()
GUIDE = {s["tvdbId"]: s for s in [*SERIES.values(), *NEW_SERIES]}


def maze(s):
    return {"id": s["tvdbId"], "name": s["title"], "premiered": f"{s['year']}-01-01", "status": "Running", "type": "Scripted", "genres": [], "language": "English", "averageRuntime": 45,
            "externals": {"thetvdb": s["tvdbId"]}, "summary": f"<p>{s['overview']}</p>", "image": None, "schedule": {"days": []}}


@guide.get("/_calls")
async def guide_calls():
    return []


@guide.get("/search/shows")
async def maze_search(q: str):
    return [{"show": maze(s)} for s in GUIDE.values() if q.lower() in s["title"].lower()]


@guide.get("/lookup/shows")
async def maze_lookup(thetvdb: int):
    return maze(GUIDE[thetvdb]) if thetvdb in GUIDE else JSONResponse({}, 404)


@guide.get("/shows/{id}")
async def maze_show(id: int):
    return maze(GUIDE[id])


@guide.get("/shows/{id}/akas")
async def maze_akas(id: int):
    return []


@guide.get("/shows/{id}/episodes")
async def maze_episodes(id: int):
    out = []
    for x in GUIDE[id]["seasons"]:
        for n in range(1, x["statistics"]["totalEpisodeCount"] + 1) if x["seasonNumber"] else ():
            when = NOW - timedelta(days=700 - 180 * x["seasonNumber"] - 7 * n)
            out.append({"season": x["seasonNumber"], "number": n, "name": f"Chapter {n}", "airdate": when.strftime("%Y-%m-%d"), "airstamp": when.isoformat(), "runtime": 45})
    return out


@guide.get("/map/{what}")
async def xem(what: str):
    return {"result": "success", "data": {} if what == "allNames" else []}


# TMDB: the same films as in Radarr, and a collection
TMDB_KEY = "tmdb-test-key-0123456789"
PARTS = {601, 602}


@guide.get("/tmdb/{path:path}")
async def tmdb(path: str, request: Request, api_key: str = "", query: str = ""):
    if api_key != TMDB_KEY:
        return JSONResponse({"status_code": 7}, 401)
    known = {}
    for m in [*MOVIES.values(), *NEW_MOVIES]:
        out = f"{m['year']}-03-01"
        known[m["tmdbId"]] = {"id": m["tmdbId"], "title": m["title"], "original_title": m["title"], "release_date": out, "overview": m["overview"], "poster_path": "/x.jpg", "original_language": "en", "imdb_id": f"tt{m['tmdbId']:07}", "runtime": 110,
                              "belongs_to_collection": {"id": 9, "name": "Tidal Collection"} if m["tmdbId"] in PARTS else None,
                              "release_dates": {"results": [{"iso_3166_1": "US", "release_dates": [{"type": 3, "release_date": out + "T00:00:00.000Z"}, {"type": 4, "release_date": f"{m['year']}-06-01T00:00:00.000Z"}]}]}}
    if path == "configuration":
        return {}
    if path == "search/movie":
        return {"results": [m for m in known.values() if query.lower() in m["title"].lower()]}
    if path == "trending/movie/week":
        return {"results": list(known.values())}
    if path == "trending/tv/week":
        return {"results": [{"id": x["tvdbId"], "genre_ids": [18]} for x in GUIDE.values()]}
    if path.startswith("tv/"):
        return {"tvdb_id": int(path.split("/")[1])}
    if path == "collection/9":
        return {"id": 9, "name": "Tidal Collection", "parts": [known[k] for k in sorted(PARTS)]}
    found = known.get(int(path.split("/")[1]))
    return found or JSONResponse({}, 404)


@guide.get("/images/{size}/{name}")
async def image(size: str, name: str):
    return Response(b"\x89PNG\r\n\x1a\n" + b"x" * 50, media_type="image/png")


@guide.get("/plex/library/sections")
async def plex(request: Request):
    if request.headers.get("x-plex-token") != "plex-token":
        return JSONResponse({}, 401)
    return {"MediaContainer": {"Directory": [{"key": "1", "type": "movie"}, {"key": "2", "type": "show"}, {"key": "3", "type": "artist"}]}}


# OpenSubtitles and SubDL
SUBS = {"en": "you and the {} of it", "nl": "ik en de {} van het"}


def subtitle(language: str, late: float) -> str:
    from server.series.align import invented
    from server.series.lines import to_srt
    return to_srt([(a + late, b + late, SUBS[language].format(f"w{i}")) for i, (a, b) in enumerate(invented(5)[language == "nl"])])


@guide.api_route("/open/{path:path}", methods=["GET", "POST"])
async def opensubtitles(path: str, request: Request):
    if request.headers.get("api-key") != "open-key":
        return JSONResponse({}, 403)
    body = await request.json() if request.method == "POST" else {}
    if path == "api/v1/login":
        return {"token": "t", "base_url": "api.opensubtitles.com", "user": {"allowed_downloads": 20}} if body["password"] == "secret" else JSONResponse({}, 401)
    if path == "api/v1/download":
        return {"link": f"http://127.0.0.1:{PORTS['guide']}/subdl/files/en.srt", "remaining": 19}
    await asyncio.sleep(float(os.environ.get("SLOW", 0)))
    return {"data": [{"attributes": {"language": "en", "release": "Copper.Sky.2011.1080p.BluRay.x264-GRP", "moviehash_match": True, "files": [{"file_id": 1, "file_name": "x.srt"}], "feature_details": {}}}]}


@guide.get("/subdl/api/v1/subtitles")
async def subdl(api_key: str, languages: str, season_number: int = 0, episode_number: int = 0):
    if api_key != "subdl-key":
        return JSONResponse({"status": False, "error": "invalid api key"}, 403)
    await asyncio.sleep(float(os.environ.get("SLOW", 0)))
    return {"status": True, "subtitles": [{"language": "NL", "release_name": "Copper.Sky.2011.1080p.WEB.H264-OTHER", "name": "1", "url": "/subdl/files/nl.srt", "season": season_number, "episode": episode_number}]}


@guide.get("/subdl/files/{name}")
async def subtitle_file(name: str):
    return Response(subtitle(name[:2], 4.2 if name.startswith("nl") else 0))


async def main():
    apps = {"guide": guide, "sonarr": sonarr, "radarr": radarr, "prowlarr": prowlarr, "nzbget": nzbget, "bazarr": bazarr}
    await asyncio.gather(*(uvicorn.Server(uvicorn.Config(a, port=PORTS[n], log_level="error"))._serve() for n, a in apps.items()))

if __name__ == "__main__":
    print("Stand-ins running. API key: test-key. NZBGet: nzbget / secret. Ports:", PORTS, flush=True)
    asyncio.run(main())

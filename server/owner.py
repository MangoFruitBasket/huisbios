"""Your own interface. Keep this port inside your home network."""
from __future__ import annotations

import asyncio
import json
import os
import secrets
import time
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import parse_qs, urlsplit

from fastapi import Depends, HTTPException, Request, Response
from fastapi import Path as PathParam
from pydantic import BaseModel, Field

from .address import HomeAddress
from .connectors import ENGINES, ConnectorError
from .diary import about, measure, note, scrub, secrets_of
from .films import choose as film_choose
from .films.engine import FIRST
from .hub import KINDS, Hub, outcome
from .inbox import Inbox
from .players import Players
from .popular import Popular
from .push import Push, private
from .requests import RequestError, Requests
from .series import hints
from .series.choose import CHOICES, ORDER
from .series.engine import SHARE_DAYS, STALLED
from .stats import Stats, record
from .store import Store, hash_password
from .subtitles import REASONS as BAD_SUBTITLE
from .subtitles import LABELS as SUBTITLE_ORDER
from .viewing import Viewing
from .subtitles import Subtitles
from .torrent.browse import CATEGORIES, Browser
from .torrent.routine import Routine
from .torrent.vpn import Pia, Vpn, parse_config
from .usenet.client import Usenet
from .web import NAME, Door, Ref, base_app
from .week import WeekLink

Kind = Literal["series", "film"]
Scope = Literal["all", "first", "last", "future"]
Name = Annotated[str, Field(min_length=2, max_length=40, pattern=r"^\S(.*\S)?$")]
Password = Annotated[str, Field(min_length=10, max_length=200)]
SECRETS = ("api_key", "password")


class Login(BaseModel):
    name: str = Field(max_length=100)
    password: str = Field(max_length=200)


class Setup(BaseModel):
    name: Name
    password: Password


class NewPassword(BaseModel):
    current: str = Field(max_length=200)
    new: Password


class Quiet(BaseModel):
    on: bool


class Connection(BaseModel):
    engine: str
    url: str = Field(max_length=300)
    api_key: str = Field("", max_length=300)
    username: str = Field("", max_length=100)
    password: str = Field("", max_length=300)
    profile: int | None = None
    folder: str | None = None


class Add(BaseModel):
    ref: str = Field(pattern=r"^(tvdb|tmdb):[1-9]\d{0,9}$")
    scope: Scope = "all"
    profile: int | None = None
    folder: str | None = None
    start: Literal[*film_choose.STARTS] = "digital"         # of a film: from when to look for it
    edition: Literal[*film_choose.EDITIONS] = ""


class Move(BaseModel):
    refs: list[Annotated[str, Field(pattern=r"^(tvdb|tmdb):[1-9]\d{0,9}$")]] = Field(min_length=1, max_length=10_000)
    action: Literal["over", "back", "keep", "drop"] = "over"


class Hidden(BaseModel):
    key: str = Field(max_length=300)


class Finished(BaseModel):
    remove: bool            # otherwise it stays


class Removing(BaseModel):
    ids: list[int] = Field(min_length=1, max_length=10_000)
    files: bool = False


class SearchMany(BaseModel):
    wanted: dict[int, list[int] | None] = Field(min_length=1, max_length=10_000)          # title → episodes, or everything that is missing


class Unfollow(BaseModel):
    episodes: list[int] = Field(min_length=1, max_length=10_000)


class SearchNow(BaseModel):
    season: int | None = None


class Watch(BaseModel):
    on: bool


class Follow(Watch):
    missing: bool = False           # also look for what is missing now, instead of only for what is still to come


class Grab(BaseModel):
    guid: str
    indexer_id: int


class Limit(BaseModel):
    kb: int = Field(ge=0, le=10_000_000)


class Drop(BaseModel):
    retry: bool


class Subtitle(BaseModel):
    kind: Kind
    id: int
    series_id: int | None = None
    code: str
    forced: bool = False
    hi: bool = False


class OtherSubtitle(BaseModel):
    text: str = Field(max_length=2_000_000)


class Approve(BaseModel):
    scope: Scope | None = None
    profile: int | None = None
    folder: str | None = None


class Decline(BaseModel):
    reason: str = Field("", max_length=300)


class Invite(BaseModel):
    note: str = Field("", max_length=60)
    auto_approve: bool = False
    weekly_limit: int = Field(5, ge=0, le=100)


class Friend(BaseModel):
    active: bool | None = None
    auto_approve: bool | None = None
    weekly_limit: int | None = Field(None, ge=0, le=100)
    admin: bool | None = None       # may do here what you may, and sees the admin part in the Android app
    password: Password | None = None


class Address(BaseModel):
    url: str = Field(max_length=300)


class Addresses(BaseModel):
    urls: list[Annotated[str, Field(max_length=300)]] = Field(max_length=4)


class AppCode(BaseModel):
    code: str = Field(max_length=100)


JobId = Annotated[str, PathParam(pattern=r"^[0-9a-f]{12}$")]
Hash = Annotated[str, PathParam(pattern=r"^[0-9a-f]{40}$")]


class VpnSetup(BaseModel):
    provider: Literal["pia", "wireguard"]
    username: str = Field("", max_length=100)
    password: str = Field("", max_length=200)
    region: str = Field("", max_length=60)
    config: str = Field("", max_length=10_000)
    keep_port: int | None = Field(None, ge=1024, le=65535)


class Switch(BaseModel):
    on: bool


class NewTorrent(BaseModel):
    ticket: str | None = None
    magnet: str | None = Field(None, max_length=20_000)
    file: str | None = Field(None, max_length=30_000_000)


class NewNzb(BaseModel):
    ticket: str | None = None
    file: str | None = Field(None, max_length=150_000_000)
    name: str = Field("", max_length=400)
    password: str = Field("", max_length=200)


class NewsServer(BaseModel):
    host: str = Field(pattern=r"^[A-Za-z0-9.-]{1,200}$")
    port: int = Field(563, ge=1, le=65535)
    username: str = Field("", max_length=200)
    password: str = Field("", max_length=200)
    connections: int = Field(20, ge=1, le=100)


class NzbSettings(BaseModel):
    limit_kb: int | None = Field(None, ge=0, le=10_000_000)
    precheck: bool | None = None
    paused: bool | None = None


class TorrentFiles(BaseModel):
    wanted: list[int] = Field(max_length=100_000)


class TorrentSettings(BaseModel):
    down_kb: int = Field(ge=0, le=10_000_000)
    up_kb: int = Field(ge=0, le=10_000_000)
    ratio: float = Field(ge=0, le=1000)
    active: int = Field(ge=1, le=100)
    sharing: int = Field(ge=1, le=200)


class SlowTorrents(BaseModel):
    on: bool
    start: str = Field(pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    end: str = Field(pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    down_kb: int = Field(ge=0, le=10_000_000)
    up_kb: int = Field(ge=0, le=10_000_000)


class OwnTorrents(BaseModel):
    days: int = Field(ge=0, le=3650)            # 0 keeps them on the list


class TorrentCleaning(BaseModel):
    stalled: int = Field(ge=1, le=720)          # hours
    share_days: int = Field(ge=1, le=365)


class Indexer(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    kind: Literal["torznab", "rss", "newznab"]
    url: str = Field(max_length=1000)
    api_key: str = Field("", max_length=300)
    vpn: bool = True


class NewSite(BaseModel):
    site: str = Field(max_length=100)
    url: str = Field(max_length=300)
    vpn: bool = True


class IndexerSwitch(BaseModel):
    on: bool | None = None
    vpn: bool | None = None


class HomeName(BaseModel):
    provider: str = Field(max_length=30)
    values: dict[str, Annotated[str, Field(max_length=300)]] = Field(max_length=10)


class SeriesProfile(BaseModel):
    profile: int | None = Field(None, ge=1, le=6)
    language: Literal["", "any", *CHOICES] | None = None        # empty is the original version


class Paths(BaseModel):
    paths: list[str] = Field(min_length=1, max_length=20_000)


class BinPaths(Paths):
    kind: Kind = "series"


class FilmChange(BaseModel):
    profile: Literal[*film_choose.PROFILES] | None = None
    language: Literal["", "any", *CHOICES] | None = None        # empty is the original version
    start: Literal[*film_choose.STARTS] | None = None
    edition: Literal[*film_choose.EDITIONS] | None = None


class FilmSetup(BaseModel):
    mode: Literal["off", "trial", "on"] | None = None
    profile: Literal[*film_choose.PROFILES] | None = None
    order: list[Literal[*film_choose.ORDER]] | None = Field(None, min_length=len(film_choose.ORDER), max_length=len(film_choose.ORDER))
    bluray_first: bool | None = None
    wait: int | None = Field(None, ge=1, le=730)         # days after the cinema release
    sizes: dict[Literal[*film_choose.LARGEST], Annotated[float, Field(ge=.2, le=200)]] | None = None         # GB per hour
    tmdb_key: str | None = Field(None, min_length=20, max_length=500, pattern=r"^[A-Za-z0-9._-]+$")


class Player(BaseModel):
    url: str = Field(max_length=300)
    api_key: str = Field("", max_length=300)


class Viewers(BaseModel):
    requests: bool | None = None
    library: bool | None = None


class SubtitleSite(BaseModel):
    api_key: str = Field("", max_length=300)
    username: str = Field("", max_length=100)
    password: str = Field("", max_length=200)
    vpn: bool | None = None


class SubtitleOrder(BaseModel):
    order: list[Literal[*SUBTITLE_ORDER]] = Field(min_length=len(SUBTITLE_ORDER), max_length=len(SUBTITLE_ORDER))


class SubtitleSearch(BaseModel):
    season: int | None = Field(None, ge=0)
    episode: int | None = Field(None, ge=1)
    timing: bool = False        # only aligns the Dutch ones that are there again
    speech: bool = False        # only tries whether the sound of the video can check timing


class SubtitleRelease(BaseModel):
    on: bool | None = None
    most: float | None = Field(None, ge=.1, le=200)         # GB


class SubtitleLibrary(BaseModel):
    radarr: bool = False                # also the films that Radarr takes care of
    automatic: bool = True              # turn on looking by itself for new downloads


class BadSubtitle(BaseModel):
    reason: Literal[*BAD_SUBTITLE]
    episode: int | None = Field(None, ge=1)
    file: str | None = Field(None, min_length=1, max_length=500)       # one beside the video, or
    track: int | None = Field(None, ge=0)                               # the place of one that is built in


class ScoresSetup(BaseModel):
    key: str = Field(max_length=200, pattern=r"^[A-Za-z0-9._-]*$")


class SeriesSetup(BaseModel):
    mode: Literal["off", "trial", "on"] | None = None
    profile: int | None = Field(None, ge=1, le=6)
    order: list[Literal[*ORDER]] | None = Field(None, min_length=len(ORDER), max_length=len(ORDER))
    bluray_first: bool | None = None


def clean_url(url: str) -> str:
    url = url.strip().rstrip("/")
    if url and "://" not in url:
        url = "http://" + url
    try:
        parts = urlsplit(url)
        ok = parts.scheme in ("http", "https") and parts.hostname and (parts.port or True)
    except ValueError:
        ok = False
    if not ok:
        raise HTTPException(422, "Enter an address like http://192.168.1.10:8989")
    return url


def build(store: Store, hub: Hub, requests: Requests, vpn: Vpn, browser: Browser, usenet: Usenet, home: HomeAddress, push: Push, players: Players, subtitles: Subtitles, routine: Routine, week: WeekLink, stats: Stats, popular: Popular, viewing: Viewing, inbox: Inbox):
    testing = asyncio.Lock()
    asked: set[asyncio.Task] = set()            # work that goes on after the answer
    app = base_app("owner")
    door = Door(store, "owner", days=30)
    me = Depends(door.user)

    def has_owner() -> bool:
        return store.one("SELECT 1 FROM users WHERE role='owner'") is not None

    @app.get("/api/state")
    async def state(request: Request):
        u = store.session_user(request.cookies.get(door.cookie), "owner")
        return {"name": NAME, "setup": not has_owner(), "user": u and u["name"], "lang": u["lang"] if u else ""} | ({"version": os.environ.get("HUISBIOS_VERSION", "unknown")} if u else {})

    door.language(app)
    door.posters(app)

    @app.post("/api/setup")
    async def setup(body: Setup, request: Request, response: Response):
        if has_owner():
            raise HTTPException(409, "Setup is already done. Log in instead.")
        door.enter(request, response, store.add_user(body.name, body.password, "owner"))

    @app.post("/api/login")
    def login(body: Login, request: Request, response: Response):
        door.login(request, response, body.name, body.password)

    @app.post("/api/logout")
    async def logout(request: Request, response: Response):
        door.leave(request, response)

    @app.put("/api/password")
    def change_password(body: NewPassword, request: Request, response: Response, user: dict = me):
        door.confirm(user, body.current)
        store.run("UPDATE users SET password=? WHERE id=?", hash_password(body.new), user["id"])
        store.run("DELETE FROM sessions WHERE user_id=?", user["id"])      # logs out every other device
        door.enter(request, response, user["id"])

    @app.get("/api/statistics", dependencies=[me])
    async def statistics(first: date | None = None, last: date | None = None):
        return await stats.page(first, last)

    @app.get("/api/history", dependencies=[me])
    async def download_history(kind: Literal["", "film", "series", "other"] = "", q: str = "", before: int = 0):
        await stats.fresh()
        return stats.downloads(kind, q[:100], before)

    @app.get("/api/history/{id}/why", dependencies=[me])
    async def why_taken(id: int):
        if not (out := stats.why(id)):
            raise HTTPException(404, "This download is no longer in the history.")
        return out

    # home
    @app.get("/api/overview", dependencies=[me])
    async def overview():
        health, down, cal, *libs = await asyncio.gather(
            hub.health(), hub.downloads(), hub.calendar(7), *(outcome(lambda k=k: hub.titles(k)) for k in KINDS))
        return {"health": health, "downloads": down, "calendar": cal,
                "libraries": {k: {"count": len(r["data"]), "size": sum(t.size for t in r["data"])} if r["ok"] else None
                              for k, r in zip(KINDS, libs)},
                "connected": [r for r in ENGINES if hub.config(r) or hub.built_in(r)]}

    @app.get("/api/pending", dependencies=[me])
    async def pending():
        """n: the number on Requests, what waits for your answer. inbox: the number on the bell, which has those too."""
        n = store.one("SELECT COUNT(*) n FROM requests WHERE status='pending'")["n"] + len(await requests.done_titles())
        other = inbox.count()
        return {"n": n, "inbox": n + other["n"], "urgent": other["urgent"]}

    # the inbox
    @app.get("/api/inbox", dependencies=[me])
    async def in_inbox():
        await inbox.look()
        return {"lines": inbox.lines()}

    @app.post("/api/inbox/hide", dependencies=[me])
    async def hide_line(body: Hidden):
        inbox.hide([x["key"] for x in inbox.lines() if x["what"] == "warning"] if body.key == "warnings" else [body.key])

    @app.put("/api/alerts", dependencies=[me])
    async def switch_alerts(body: Switch):
        store.put("alerts", body.on)
        note("alerts on the phone: on" if body.on else "alerts on the phone: off")

    @app.get("/api/activity", dependencies=[me])
    async def activity():
        """For the lights in the menu. Nothing about downloads when an app takes too long to answer."""
        try:
            downloads = await asyncio.wait_for(hub.downloading(), 6)
        except TimeoutError:
            downloads = None
        return {"downloads": downloads, "subtitles": subtitles.working()}

    # library
    def has_bin(kind: str, id: int) -> bool:
        """Whether removed files can be put back. Sonarr and Radarr delete them for good."""
        return hub.built_in(kind) and (kind == "series" or id >= FIRST)

    @app.get("/api/library/{kind}", dependencies=[me])
    async def library(kind: Kind):
        titles, busy = await asyncio.gather(hub.titles(kind), hub.busy(kind))
        return [{k: v for k, v in t.dict().items() if k not in ("overview", "seasons", "dates")} | {"busy": t.id in busy, "bin": has_bin(kind, t.id)}
                for t in titles]

    @app.get("/api/search", dependencies=[me])
    async def search(q: str):
        return await hub.search(q[:100])

    @app.get("/api/popular", dependencies=[me])
    async def popular_titles():
        """For the search screen before anything is typed."""
        return await popular.listing()

    @app.get("/api/scores", dependencies=[me])
    async def scores_setup():
        return {"key": bool(popular.scores.key)}

    @app.put("/api/scores", dependencies=[me])
    async def save_scores_key(body: ScoresSetup):
        await popular.scores.save_key(body.key.strip())
        popular.scores_wait = 0
        if body.key:            # the posters don't have to wait for the next round
            task = asyncio.create_task(popular.score(now=True))
            asked.add(task)
            task.add_done_callback(asked.discard)
        return {"key": bool(popular.scores.key)}

    @app.get("/api/trailer/{ref}", dependencies=[me])
    async def trailer(ref: Ref):
        return {"url": await popular.films.trailer(ref) if popular.films.key else None}

    @app.get("/api/title/{ref}", dependencies=[me])
    async def more_about(ref: Ref):
        """One title with its episodes, also when it isn't in the library."""
        t = await hub.about("series" if ref.startswith("tvdb") else "film", ref)
        if not t:
            raise HTTPException(404, "This title can't be found.")
        return t

    @app.get("/api/options/{kind}", dependencies=[me])
    async def options(kind: Kind):
        if hub.built_in("film") and kind == "film":
            return await hub.own_films.options()
        if hub.built_in(kind):
            return await hub.library(kind).options() | {"profile": store.get("series_profile", 5), "folder": str(hub.own_series.root)}
        chosen = hub.config(kind) or {}
        return await hub.library(kind).options() | {"profile": chosen.get("profile"), "folder": chosen.get("folder")}

    @app.post("/api/library/{kind}", dependencies=[me])
    async def add(kind: Kind, body: Add, user: dict = Depends(door.user)):
        more = {"start": body.start, "edition": body.edition} if kind == "film" and hub.built_in(kind) else {}
        id = await hub.add(kind, body.ref, body.scope, body.profile, body.folder, **more)
        push.added(user, kind, body.ref)
        return {"id": id}

    @app.get("/api/library/{kind}/{id}", dependencies=[me])
    async def title(kind: Kind, id: int):
        t = next((t for t in await hub.titles(kind) if t.id == id), None)
        if not t:
            raise HTTPException(404, "This title is no longer in the library.")
        own_film = hub.own_films.about(id) if kind == "film" and hub.built_in(kind) else None
        viewing.fresh()
        episodes = await hub.library(kind).episodes(id)
        return t.dict() | {"looked": hub.own(kind).looked(id) if hub.built_in(kind) else None} | viewing.in_window(t.ref, episodes) | {"episodes": episodes, "busy": id in await hub.busy(kind)} | ({"own": own_film} if own_film else {}) | \
            ({"own": {k: hub.own_series.one(id)[k] for k in ("profile", "language", "wanted_language")} | {"languages": CHOICES, "profiles": (await hub.own_series.options())["profiles"]}} if kind == "series" and hub.built_in(kind) else {})

    @app.get("/api/library/{kind}/{id}/searches", dependencies=[me])
    async def searches(kind: Kind, id: int, episode: int | None = None):
        """Earlier searches, newest first."""
        return hub.own(kind).past.of(id if kind == "film" else episode or 0) if hub.built_in(kind) else []

    @app.delete("/api/library/{kind}/{id}", dependencies=[me])
    async def remove(kind: Kind, id: int, files: bool = False):
        await hub.library(kind).remove(id, files)
        hub.forget(kind)

    @app.post("/api/library/{kind}/remove", dependencies=[me])
    async def remove_many(kind: Kind, body: Removing):
        """What can't be removed doesn't stop the rest."""
        names, done, left = {t.id: t.title for t in await hub.titles(kind)}, [], []
        note("removing several titles", kind=kind, count=len(body.ids), files=body.files)
        try:
            for id in dict.fromkeys(body.ids):
                try:
                    await hub.library(kind).remove(id, body.files)
                    done.append(id)
                except (ConnectorError, OSError) as e:
                    note("not removed", kind=kind, id=id, why=str(e))
                    left.append({"id": id, "title": names.get(id, "?"), "why": str(e)})
        finally:
            hub.forget(kind)
        return {"done": done, "left": left}

    @app.post("/api/library/{kind}/search", dependencies=[me])
    async def search_many(kind: Kind, body: SearchMany):
        note("searching for several titles", kind=kind, count=len(body.wanted))
        await hub.library(kind).search_many(body.wanted)

    @app.post("/api/library/series/unfollow", dependencies=[me])
    async def unfollow(body: Unfollow):
        await hub.library("series").unfollow(body.episodes)
        hub.forget("series")

    @app.post("/api/library/{kind}/{id}/search", dependencies=[me])
    async def search_now(kind: Kind, id: int, body: SearchNow):
        if body.season is None:         # "I want this": earlier refusals don't count any more
            await hub.library(kind).lift(id)
        await hub.library(kind).search_now(id, body.season)

    @app.put("/api/library/{kind}/{id}/follow", dependencies=[me])
    async def follow(kind: Kind, id: int, body: Follow):
        library, now = hub.library(kind), datetime.now(timezone.utc).isoformat()
        try:
            if kind == "series" and body.on and not body.missing:
                if old := [e["id"] for e in await library.episodes(id) if e["season"] and e["monitored"] and not e["have"] and e["date"] and e["date"] <= now]:
                    await library.unfollow(old)
            await library.watch(id, body.on)
            if body.on and body.missing:
                await library.lift(id)
                await library.search_now(id)
        finally:
            hub.forget(kind)

    @app.put("/api/library/series/{id}/season/{season}", dependencies=[me])
    async def watch(id: int, season: int, body: Watch):
        await hub.library("series").watch_season(id, season, body.on)
        hub.forget("series")

    @app.get("/api/library/series/{id}/season/{season}/subtitles", dependencies=[me])
    async def season_subtitles(id: int, season: int):
        if not hub.built_in("series"):          # only then the files are here
            raise HTTPException(404, "This title is no longer in the library.")
        paths = {e["id"]: hub.own_series.root / e["file"]["path"] for e in hub.own_series.parts(id) if e["file"]}
        return {e: subtitles.mark("series", e, paths[e], x) if e in paths else x for e, x in (await hub.own_series.subtitles(id, season)).items()}

    @app.post("/api/library/series/{id}/season/{season}/preview", dependencies=[me])
    async def preview_season(id: int, season: int):
        if not hub.built_in("series"):
            raise HTTPException(404, "This title is no longer in the library.")
        return await hub.own_series.would_pick(id, season)

    @app.post("/api/library/series/{id}/episode/{episode}/align-test", dependencies=[me])
    async def align_test(id: int, episode: int, body: OtherSubtitle | None = None):
        if not hub.built_in("series"):
            raise HTTPException(404, "This title is no longer in the library.")
        return await hub.own_series.try_align(id, episode, body.text if body else None)

    @app.get("/api/library/{kind}/{id}/releases", dependencies=[me])
    async def releases(kind: Kind, id: int, season: int | None = None, episode: int | None = None):
        if hub.built_in(kind):
            rows, errors = await hub.own(kind).by_hand(id, season, episode)
        else:
            rows, errors = await hub.library(kind).releases(id, season, episode), []
            rows = [r | {"subs": hints.read({"title": r["title"]})} for r in rows]          # Sonarr and Radarr don't pass on what the indexer lists
        return {"rows": rows, "errors": errors}

    @app.post("/api/library/{kind}/grab", dependencies=[me])
    async def grab(kind: Kind, body: Grab):
        await hub.library(kind).grab(body.guid, body.indexer_id)
        hub.forget(kind)

    @app.get("/api/missing", dependencies=[me])
    async def missing():
        async def subtitles():
            return await hub.use("subtitles").wanted() if hub.config("subtitles") else None
        found = await asyncio.gather(*(outcome(lambda k=k: hub.library(k).missing()) for k in KINDS), outcome(subtitles))
        for k, r in zip(KINDS, found):
            for i in r["data"]["items"] if r["ok"] else []:
                i["bin"] = has_bin(k, i["title_id"])
        return dict(zip((*KINDS, "subtitles"), found))

    @app.post("/api/subtitles", dependencies=[me])
    async def subtitle(body: Subtitle):
        await hub.use("subtitles").fetch(body.model_dump())

    # downloads
    @app.get("/api/downloads", dependencies=[me])
    async def downloads():
        return await hub.downloads()

    @app.get("/api/downloads/history", dependencies=[me])
    async def history():
        return await hub.use("downloader").history()

    @app.post("/api/downloads/limit", dependencies=[me])
    async def limit(body: Limit):
        await hub.every_downloader(lambda d: d.limit(body.kb))

    @app.post("/api/downloads/{action}", dependencies=[me])
    async def all_downloads(action: Literal["pause", "resume"]):
        await hub.every_downloader(lambda d: getattr(d, action)())

    @app.post("/api/downloads/item/{id}/{action}", dependencies=[me])
    async def one_download(id: int, action: Literal["pause", "resume", "top", "delete"]):
        await hub.use("downloader").act(id, action)
        for k in KINDS:
            hub.forget(k)

    @app.post("/api/queue/{kind}/{id}/drop", dependencies=[me])
    async def drop(kind: Kind, id: int, body: Drop):
        await hub.library(kind).drop(id, body.retry)
        hub.forget(kind)

    # torrents
    @app.get("/api/vpn", dependencies=[me])
    async def vpn_status():
        return await vpn.status()

    @app.get("/api/vpn/regions", dependencies=[me])
    async def regions():
        async def names():
            return [{k: r[k] for k in ("id", "name", "ports")} for r in await Pia().regions()]
        return await hub.cached("regions", 3600, names)

    @app.put("/api/vpn", dependencies=[me])
    async def vpn_setup(body: VpnSetup):
        old = vpn.config()
        if body.provider == "pia":
            password = body.password or (old.get("password", "") if old.get("username") == body.username.strip() else "")
            if not (body.username.strip() and password and body.region):
                raise HTTPException(422, "Fill in your username, password and location.")
            await Pia(body.username.strip(), password).token()
            new = {"provider": "pia", "username": body.username.strip(), "password": password, "region": body.region}
        else:
            tunnel = parse_config(body.config) if body.config.strip() else old.get("tunnel")
            if not tunnel:
                raise HTTPException(422, "Paste the WireGuard file of your VPN provider.")
            new = {"provider": "wireguard", "tunnel": tunnel, "keep_port": body.keep_port}
        await vpn.save(new | {"on": True})

    @app.post("/api/vpn", dependencies=[me])
    async def vpn_switch(body: Switch):
        await vpn.switch(body.on)

    @app.delete("/api/vpn", dependencies=[me])
    async def vpn_forget():
        await vpn.save({})

    @app.get("/api/torrents", dependencies=[me])
    async def torrents():
        rows, own = await vpn.ask("GET", "/torrents"), set().union(*(e.torrents() for e in hub.engines()))
        return {"rows": [r | {"own": r["hash"] in own} for r in rows], "status": await vpn.ask("GET", "/status"), "slow_until": routine.slow()["end"] if routine.slow_now() else None}

    def picked(r: dict, protocol: str) -> None:
        record(store, "grab", "other", r["title"], size=r.get("size"), source=r.get("source"), protocol=protocol, release=r["title"])

    @app.post("/api/torrents", dependencies=[me])
    async def add_torrent(body: NewTorrent):
        if body.ticket:
            row = browser.result(body.ticket, "torrent")
            done = {"hash": await browser.add(body.ticket)}
            picked(row, "torrent")
            return done
        if not body.magnet and not body.file:
            raise HTTPException(422, "Paste a magnet link or choose a torrent file.")
        magnet = body.magnet and body.magnet.strip()
        hash = await browser.start(magnet, body.file)
        name = parse_qs(urlsplit(magnet or "").query).get("dn", [""])[0]
        if not name:                # the torrent client read it from the file
            status = await outcome(lambda: vpn.ask("GET", "/torrents"))
            name = next((r["name"] for r in status["data"] if r["hash"] == hash), "") if status["ok"] else ""
        record(store, "own", "other", name or "Torrent", protocol="torrent", release=name)
        return {"hash": hash}

    @app.get("/api/torrents/settings", dependencies=[me])
    async def all_torrent_settings():
        """The torrent client keeps its own limits, so those can only be read while it runs. The rest is for series, films and borrowed subtitles."""
        status = await outcome(lambda: vpn.ask("GET", "/status"))
        return {"limits": status["data"]["settings"] if status["ok"] else None, "stalled": store.get("series_stalled", STALLED), "share_days": store.get("series_share_days", SHARE_DAYS),
                "slow": routine.slow(), "slow_now": routine.slow_now(), "clock": time.strftime("%H:%M"), "own_days": routine.days(), "let_go": routine.gone()}

    @app.put("/api/torrents/cleaning", dependencies=[me])
    async def torrent_cleaning(body: TorrentCleaning):
        store.put("series_stalled", body.stalled)
        store.put("series_share_days", body.share_days)

    @app.put("/api/torrents/slow", dependencies=[me])
    async def slow_torrents(body: SlowTorrents):
        if body.on and body.start == body.end:
            raise HTTPException(422, "The start and the end can't be the same time.")
        if body.on and not (body.down_kb or body.up_kb):
            raise HTTPException(422, "Fill in a download or upload speed for these hours.")
        store.put("torrent_slow", body.model_dump())
        await outcome(routine.pace)         # right away when the torrent client runs, otherwise as soon as it does

    @app.put("/api/torrents/own", dependencies=[me])
    async def own_torrents(body: OwnTorrents):
        store.put("torrent_own_days", body.days)
        note("torrents: days before your own ones go off the list", days=body.days)

    @app.put("/api/torrents/settings", dependencies=[me])
    async def torrent_settings(body: TorrentSettings):
        await vpn.ask("PUT", "/settings", json=body.model_dump())

    @app.post("/api/torrents/{hash}/{action}", dependencies=[me])
    async def torrent_action(hash: Hash, action: Literal["pause", "resume", "top", "check"]):
        await vpn.ask("POST", f"/torrents/{hash}/{action}")

    @app.delete("/api/torrents/{hash}", dependencies=[me])
    async def remove_torrent(hash: Hash, files: bool = False):
        ours = any([e.removed("torrent", hash) for e in hub.engines()])
        await vpn.ask("DELETE", f"/torrents/{hash}", params={"files": files or ours})

    @app.get("/api/torrents/{hash}/files", dependencies=[me])
    async def torrent_files(hash: Hash):
        return await vpn.ask("GET", f"/torrents/{hash}/files")

    @app.put("/api/torrents/{hash}/files", dependencies=[me])
    async def choose_files(hash: Hash, body: TorrentFiles):
        await vpn.ask("PUT", f"/torrents/{hash}/files", json=body.model_dump())

    @app.get("/api/browse/sources", dependencies=[me])
    async def sources():
        await browser.first_time()
        return {"categories": list(CATEGORIES)} | {p: [{"id": x["id"], "name": x["name"]} for x in browser.indexers() if x["protocol"] == p and x["on"]]
                                                   for p in ("torrent", "usenet")}

    @app.get("/api/browse", dependencies=[me])
    async def browse(source: str = "all", q: str = "", category: str = "", protocol: Literal["torrent", "usenet"] = "torrent"):
        return await browser.browse(source, q.strip()[:200], category, protocol)

    # NZB files
    async def nzb_file(body: NewNzb) -> dict:
        if body.ticket:
            data, title = await browser.nzb(body.ticket)
            return {"file": data, "name": title, "password": body.password}
        if not body.file:
            raise HTTPException(422, "Choose an NZB file.")
        return {"file": body.file, "name": body.name, "password": body.password}

    @app.get("/api/nzb", dependencies=[me])
    async def nzb_list():
        rows, status, elsewhere = await asyncio.gather(usenet.ask("GET", "/jobs"), usenet.ask("GET", "/status"), hub.elsewhere())
        filing = set().union(*(e.filing() for e in hub.engines()))
        return {"rows": [r | {"filing": r["id"] in filing} for r in rows], "status": status, "elsewhere": elsewhere}

    @app.post("/api/nzb", dependencies=[me])
    async def nzb_add(body: NewNzb):
        if not usenet.servers():
            raise HTTPException(409, "Add your Usenet provider first.")
        row = body.ticket and browser.result(body.ticket, "usenet")
        done = await usenet.ask("POST", "/jobs", json=await nzb_file(body) | {"place": "manual"})      # chosen by hand
        if row:
            picked(row, "usenet")
        else:
            name = body.name.removesuffix(".nzb")
            record(store, "own", "other", name or "NZB", protocol="usenet", release=name)
        return done

    @app.post("/api/nzb/check", dependencies=[me])
    async def nzb_check(body: NewNzb):
        return await usenet.ask("POST", "/check", json=await nzb_file(body))

    @app.put("/api/nzb/settings", dependencies=[me])
    async def nzb_settings(body: NzbSettings):
        await usenet.change(**body.model_dump(exclude_none=True))

    @app.get("/api/nzb/servers", dependencies=[me])
    async def news_servers():
        return [{k: v for k, v in s.items() if k != "password"} for s in usenet.servers()]

    @app.post("/api/nzb/servers", dependencies=[me])
    async def add_news_server(body: NewsServer):
        await usenet.save_server(body.model_dump(), None)

    @app.put("/api/nzb/servers/{index}", dependencies=[me])
    async def change_news_server(index: int, body: NewsServer):
        await usenet.save_server(body.model_dump(), index)

    @app.delete("/api/nzb/servers/{index}", dependencies=[me])
    async def remove_news_server(index: int):
        await usenet.remove_server(index)

    @app.post("/api/nzb/{id}/{action}", dependencies=[me])
    async def nzb_action(id: JobId, action: Literal["pause", "resume", "top", "retry", "force"]):
        await usenet.ask("POST", f"/jobs/{id}/{action}")

    @app.delete("/api/nzb/{id}", dependencies=[me])
    async def nzb_remove(id: JobId):
        ours = any([e.removed("usenet", id) for e in hub.engines()])
        await usenet.ask("DELETE", f"/jobs/{id}", params={"files": ours})

    @app.get("/api/log", dependencies=[me])
    async def log(test: bool = False):
        """Everything that is needed to find out why something is slow or goes wrong. Without keys, logins or addresses."""
        own = hub.own_series
        lines = [f"Thuisbios log, version {os.environ.get('HUISBIOS_VERSION', 'unknown')} (commit {os.environ.get('HUISBIOS_COMMIT', 'unknown')}), made {time.strftime('%Y-%m-%d %H:%M:%S %Z')}", "", "== This computer"]
        folders = {"settings": Path(os.environ.get("CONFIG_DIR", "/config")), "downloads": own.downloads, "series": own.root} if own else {}
        if (films := hub.own_films) and films.root.is_dir():
            folders["films"] = films.root
        if (manual := Path(os.environ.get("MANUAL_DIR", "/manual"))).is_dir():
            folders["manual downloads"] = manual
        lines += await asyncio.to_thread(about, folders)
        if test and own:
            if testing.locked():
                raise ConnectorError("A disk test is already running.")
            async with testing:
                lines += ["", "== Disk test, while everything else went on", *await asyncio.to_thread(measure, {k: folders[k] for k in ("downloads", "series", "films") if k in folders})]
        async def part(title: str, ask):
            try:
                got = await ask
            except ConnectorError as e:
                got = str(e)
            rows = got if isinstance(got, list) else [got]
            lines.extend(["", f"== {title}", *(json.dumps(r, ensure_ascii=False, default=str) for r in rows)])
        await part("NZB downloader", usenet.ask("GET", "/status"))
        await part("NZB downloads", usenet.ask("GET", "/jobs"))
        await part("Downloads of the other apps", hub.downloads())
        if (await vpn.status())["state"] == "on":
            await part("Torrent client", vpn.ask("GET", "/status"))
            await part("Torrents", vpn.ask("GET", "/torrents"))
        lines += ["", "== Settings", f"NZB servers: {[{'connections': s['connections'], 'port': s['port']} for s in usenet.servers()]}, series: {own.mode if own else 'off'}, stand-still hours: {store.get('series_stalled', STALLED)}, share days: {store.get('series_share_days', SHARE_DAYS)}, order: {own.order() if own else ''}"]
        lines += ["", "== Series downloads", *(json.dumps(g, ensure_ascii=False) for g in store.all("SELECT * FROM grabs WHERE state NOT IN ('cleared','trial') ORDER BY id DESC LIMIT 100"))]
        lines += [json.dumps(g) for g in store.all("SELECT * FROM leftovers")]
        if films:
            lines += ["", f"== Films: {films.mode}, order: {films.order()}, largest: {films.largest()}, names: {store.get('film_names')}, own: {len(films.every(mine=True))}", *(json.dumps(g, ensure_ascii=False) for g in store.all("SELECT * FROM film_grabs WHERE state NOT IN ('cleared','trial') ORDER BY id DESC LIMIT 100"))]
        try:
            other = (await usenet.ask("GET", "/log"))["text"]
        except ConnectorError as e:
            other = f"(no log from the NZB downloader: {e})"
        # one story, in order of time
        story = sorted((x for x in (note.read() + other).splitlines() if x.strip()), key=lambda x: x[:23])
        text = "\n".join(story)
        if len(text) > 1_500_000:
            text = "(older lines left out)\n" + text[-1_500_000:].split("\n", 1)[-1]
        hide = secrets_of({r["key"]: json.loads(r["value"]) for r in store.all("SELECT * FROM settings")}) | {u["name"] for u in store.all("SELECT name FROM users") if len(u["name"]) > 2}
        whole = await asyncio.to_thread(scrub, "\n".join([*lines, "", "== What happened", text, ""]), hide)
        return Response(whole, media_type="text/plain; charset=utf-8", headers={"Content-Disposition": "attachment; filename=huisbios-log.txt"})

    # indexers
    @app.get("/api/indexers", dependencies=[me])
    async def indexers():
        problem = await browser.first_time()
        return {"rows": sorted(map(browser.public, browser.indexers()), key=lambda x: x["name"].casefold()),
                "prowlarr": hub.config("indexers") is not None, "problem": problem}

    @app.post("/api/indexers", dependencies=[me])
    async def add_indexer(body: Indexer):
        await browser.put(body.model_dump() | {"url": clean_url(body.url)})

    @app.get("/api/sites", dependencies=[me])
    async def site_list():
        return await browser.sites.listing()

    @app.post("/api/sites", dependencies=[me])
    async def add_site(body: NewSite):
        await browser.put_site(body.site, body.url, body.vpn)

    @app.post("/api/indexers/prowlarr", dependencies=[me])
    async def from_prowlarr():
        return {"added": await browser.bring_in()}

    @app.put("/api/indexers/{id}", dependencies=[me])
    async def replace_indexer(id: str, body: Indexer):
        await browser.put(body.model_dump() | {"url": clean_url(body.url)}, id)

    @app.patch("/api/indexers/{id}", dependencies=[me])
    async def change_indexer(id: str, body: IndexerSwitch):
        browser.change(id, **body.model_dump(exclude_none=True))

    @app.delete("/api/indexers/{id}", dependencies=[me])
    async def remove_indexer(id: str):
        browser.remove(id)

    # requests and friends
    async def finished_titles() -> list[dict]:
        found = await requests.done_titles()
        for x in found:
            try:
                there = next((t for t in await hub.titles(x["kind"]) if t.ref == x["ref"]), None)
            except ConnectorError:
                there = None
            x["library_id"] = there.id if there else None           # None: not ours to remove
            x["bin"] = bool(there) and has_bin(x["kind"], there.id)
        return found

    @app.get("/api/finished", dependencies=[me])
    async def finished():
        return await finished_titles()

    @app.post("/api/finished/{ref}", dependencies=[me])
    async def finished_answer(ref: Ref, body: Finished):
        x = next((x for x in await finished_titles() if x["ref"] == ref), None)
        if not x:
            raise RequestError("decided", "This request was already handled.")
        if body.remove:
            if x["library_id"] is None:
                raise HTTPException(404, "This title is no longer in the library.")
            note("removing a finished title", kind=x["kind"], title=x["title"], files=True)
            await hub.library(x["kind"]).remove(x["library_id"], True)
            hub.forget(x["kind"])
        requests.decide(ref)

    @app.get("/api/requests", dependencies=[me])
    async def request_list():
        viewing.fresh()
        return await viewing.on_requests(hub, await requests.listing())

    @app.get("/api/requests/{id}/title", dependencies=[me])
    async def request_title(id: int):
        """What was asked for. With an id when it is in the library."""
        r = store.one("SELECT kind, ref FROM requests WHERE id=?", id)
        if not r:
            raise HTTPException(404, "This request is no longer there.")
        return await hub.about(r["kind"], r["ref"])

    @app.post("/api/requests/{id}/approve", dependencies=[me])
    async def approve(id: int, body: Approve):
        await requests.approve(id, body.scope, body.profile, body.folder)

    @app.post("/api/requests/{id}/decline", dependencies=[me])
    async def decline(id: int, body: Decline):
        requests.decline(id, body.reason.strip())

    def alerts() -> dict:
        """Where the alerts about the server go."""
        one = push.main_admin()
        return {"on": store.get("alerts", True), "to": one and store.one("SELECT name FROM users WHERE id=?", one)["name"], "phone": bool(push.own_phones())}

    @app.get("/api/friends", dependencies=[me])
    async def friends():
        store.run("DELETE FROM invites WHERE expires<?", time.time())
        people = store.all("SELECT id,name,active,auto_approve,weekly_limit,id IN (SELECT user_id FROM admins) admin FROM users WHERE role='friend' ORDER BY name")
        return {"people": [p | {"used": requests.used(p["id"])} for p in people],
                "invites": store.all("SELECT * FROM invites ORDER BY expires DESC"),
                "url": store.get("friends_url", ""), "admin_addresses": store.get("admin_addresses", []),
                "app": {"there": push.app.there(), "version": (push.app.about() or {}).get("name")},
                "alerts": alerts()}

    @app.post("/api/friends/invite", dependencies=[me])
    async def invite(body: Invite):
        code = secrets.token_urlsafe(16)
        store.run("INSERT INTO invites VALUES (?,?,?,?,?)", code, body.note.strip(), int(body.auto_approve),
                  body.weekly_limit, time.time() + 7 * 86400)
        return {"code": code}

    @app.delete("/api/friends/invite/{code}", dependencies=[me])
    async def cancel_invite(code: str):
        store.run("DELETE FROM invites WHERE code=?", code)

    @app.put("/api/friends/address", dependencies=[me])
    async def address(body: Address):
        store.put("friends_url", clean_url(body.url) if body.url.strip() else "")

    @app.get("/api/week", dependencies=[me])
    async def week_link():
        return week.about()

    @app.put("/api/week", dependencies=[me])
    async def week_switch(body: Watch):
        store.put("week_on", body.on)
        note("calendar link: turned on" if body.on else "calendar link: turned off")

    @app.post("/api/week/new", dependencies=[me])
    async def week_renew():
        week.renew()
        note("calendar link: new code")

    @app.put("/api/friends/admin", dependencies=[me])
    async def admin_addresses(body: Addresses):
        urls = [clean_url(u) for u in body.urls if u.strip()]
        # without a port this would be another page of the server, such as the one of Unraid
        urls = [f"{p.scheme}://{p.hostname}" + (f":{p.port}" if p.port else ":8700" if p.scheme == "http" else "") for p in map(urlsplit, urls)]
        if not all(map(private, urls)):
            raise HTTPException(422, "Enter an address inside your home or of Tailscale, like http://192.168.1.10:8700. The admin part must not be on the internet.")
        store.put("admin_addresses", urls)

    @app.put("/api/friends/app", dependencies=[me])
    async def app_code(body: AppCode):
        if not push.app.there():
            raise HTTPException(422, "This version of the server has no app update in it. Update the server first.")
        try:
            push.app.use(body.code)
        except ValueError:
            raise HTTPException(422, "This isn't the right code. Copy it again, without anything around it.") from None

    @app.get("/api/here/{nonce}")
    async def here(nonce: Annotated[str, PathParam(pattern=r"^[0-9a-f]{32}$")]):
        return {"proof": push.prove(nonce)}

    @app.put("/api/friends/{id}", dependencies=[me])
    def friend(id: int, body: Friend):
        changes = body.model_dump(exclude_none=True)
        admin = changes.pop("admin", None)
        if admin:
            store.run("INSERT OR IGNORE INTO admins SELECT id FROM users WHERE id=? AND role='friend'", id)
        elif admin is False:
            store.run("DELETE FROM admins WHERE user_id=?", id)
        if admin is not None:
            push.main_admin()
        if "password" in changes:
            changes["password"] = hash_password(changes["password"])
        for key, value in changes.items():      # keys come from the model above
            store.run(f"UPDATE users SET {key}=? WHERE id=? AND role='friend'", value, id)
        if "password" in changes or changes.get("active") is False:
            store.run("DELETE FROM sessions WHERE user_id=? AND user_id IN (SELECT id FROM users WHERE role='friend')", id)

    @app.delete("/api/friends/{id}", dependencies=[me])
    async def remove_friend(id: int):
        with store.transaction():
            store.run("DELETE FROM users WHERE id=? AND role='friend'", id)
            store.run("DELETE FROM requests WHERE status='pending' AND id NOT IN (SELECT request_id FROM request_people)")

    # series without Sonarr
    @app.get("/api/series", dependencies=[me])
    async def own_series():
        s = hub.own_series
        folder = await outcome(lambda: s.check(s.mode == "on"))

        async def sonarr():
            return await asyncio.wait_for(hub.connected("series").check(), 5)
        try:
            app_ = await hub.cached("sonarr", 20, lambda: outcome(sonarr))
        except TimeoutError:
            app_ = {"ok": False}
        count = {r["what"]: r["n"] for r in store.all("SELECT what, COUNT(*) n FROM series_log WHERE trial=1 GROUP BY what")}
        return {"mode": s.mode, "folder": folder["ok"], "sonarr": app_["ok"], "sonarr_known": bool(hub.config("series")), "both": await hub.in_both("series"), "indexers": any(x["on"] for x in browser.indexers()),
                "series": len(s.every()), "copying": s.copying, "profile": store.get("series_profile", 5), "order": s.order(), "standard_order": ORDER, "bluray_first": s.bluray_first(), "profiles": (await s.options())["profiles"],
                "compared": {"same": count.get("Same choice as Sonarr", 0), "other": count.get("Another choice than Sonarr", 0), "only": count.get("Only Sonarr took this", 0)},
                "warnings": store.all("SELECT title, warning FROM series WHERE warning != '' ORDER BY title"),
                "stuck": store.all("SELECT g.id, g.release, g.problem, s.title FROM grabs g JOIN series s ON s.id=g.series_id WHERE g.state='attention'"), "log": s.log(),
                "doubles": s.doubles() if s.mode == "on" else []}

    @app.put("/api/series", dependencies=[me])
    async def change_series(body: SeriesSetup):
        if body.order is not None and len({*body.order}) < len(ORDER):
            raise HTTPException(422, "The order must hold every preference once.")
        if body.profile is not None:
            store.put("series_profile", body.profile)
        if body.order is not None:
            store.put("series_order", body.order)
        if body.bluray_first is not None:
            store.put("series_bluray_first", body.bluray_first)
        if body.mode is not None:
            await hub.own_series.switch(body.mode)
            hub.cache.clear()

    @app.post("/api/series/copy", dependencies=[me])
    async def copy_series():
        await hub.own_series.copy_from(hub.connected("series"))

    @app.put("/api/series/{id}", dependencies=[me])
    async def change_one_series(id: int, body: SeriesProfile):
        if body.profile is not None:
            hub.own_series.change_profile(id, body.profile)
        if body.language is not None:
            store.run("UPDATE series SET wanted_language=? WHERE id=?", body.language, id)

    @app.post("/api/series/doubles", dependencies=[me])
    async def bin_doubles(body: Paths):
        return {"moved": await hub.own_series.bin_doubles(body.paths)}

    @app.get("/api/bin", dependencies=[me])
    async def in_bin():
        """Of series and films together. Each has a folder of its own, on its own disk."""
        found = {e.kind: await outcome(e.in_bin) for e in hub.engines()}
        if not any(r["ok"] for r in found.values()):
            raise ConnectorError(found["series"]["error"])
        rows = [x | {"kind": k, "clears": hub.built_in(k)} for k, r in found.items() if r["ok"] for x in r["data"]]
        return {"rows": sorted(rows, key=lambda x: -x["since"])}

    @app.post("/api/bin/delete", dependencies=[me])
    async def delete_from_bin(body: BinPaths):
        return {"deleted": await hub.own(body.kind).delete_from_bin(body.paths)}

    @app.post("/api/series/stuck/{id}", dependencies=[me])
    async def try_filing_again(id: int):
        await hub.own_series.retry_import(id)

    # films without Radarr
    @app.get("/api/films", dependencies=[me])
    async def own_films():
        s = hub.own_films

        async def radarr():
            return await asyncio.wait_for(hub.connected("film").check(), 5)
        try:
            app_ = await hub.cached("radarr", 20, lambda: outcome(radarr))
        except TimeoutError:
            app_ = {"ok": False}
        count = {r["what"]: r["n"] for r in store.all("SELECT what, COUNT(*) n FROM film_log WHERE trial=1 GROUP BY what")}
        rows = {r["keeper"]: r["n"] for r in store.all("SELECT keeper, COUNT(*) n FROM films GROUP BY keeper")}
        return {"mode": s.mode, "folder": s.root.is_dir() and os.access(s.root, os.W_OK | os.X_OK), "key": bool(s.info.key), "radarr": app_["ok"], "radarr_known": bool(hub.config("film")), "both": await hub.in_both("film") if s.mode == "on" else [], "indexers": any(x["on"] for x in browser.indexers()),
                "own": rows.get("", 0), "copied": rows.get("radarr", 0), "copying": s.copying, "profile": store.get("film_profile", film_choose.STANDARD), "profiles": s.profiles(), "order": s.order(), "standard_order": film_choose.ORDER, "bluray_first": s.bluray_first(),
                "sizes": s.largest(), "standard_sizes": film_choose.LARGEST, "wait": s.wait(), "standard_wait": film_choose.WAIT,
                "compared": {"same": count.get("Same choice as Radarr", 0), "other": count.get("Another choice than Radarr", 0), "only": count.get("Only Radarr took this", 0)},
                "warnings": store.all("SELECT title, warning FROM films WHERE warning != '' ORDER BY title"),
                "stuck": store.all("SELECT g.id, g.release, g.problem, f.title FROM film_grabs g JOIN films f ON f.id=g.film_id WHERE g.state='attention'"), "log": s.log()}

    @app.put("/api/films", dependencies=[me])
    async def change_films(body: FilmSetup):
        if body.order is not None and len({*body.order}) < len(film_choose.ORDER):
            raise HTTPException(422, "The order must hold every preference once.")
        if body.tmdb_key is not None:
            await hub.own_films.info.save_key(body.tmdb_key)
        for key, value in (("film_profile", body.profile), ("film_order", body.order), ("film_bluray_first", body.bluray_first), ("film_wait", body.wait), ("film_sizes", body.sizes and hub.own_films.largest() | body.sizes)):
            if value is not None:
                store.put(key, value)
        if body.mode is not None:
            await hub.own_films.switch(body.mode)
            hub.cache.clear()

    @app.post("/api/films/copy", dependencies=[me])
    async def copy_films():
        await hub.own_films.copy_from(hub.connected("film"))

    @app.put("/api/films/{id}", dependencies=[me])
    async def change_film(id: int, body: FilmChange):
        await hub.own_films.change(id, **body.model_dump(exclude_none=True))
        hub.forget("film")

    @app.post("/api/films/stuck/{id}", dependencies=[me])
    async def try_filing_film_again(id: int):
        await hub.own_films.retry_import(id)

    @app.get("/api/films/collections/{id}", dependencies=[me])
    async def film_collection(id: int):
        c, outside = await hub.own_films.collection(id), await hub.outside("film")
        return c | {"parts": [p | {"app": hub.connected("film").label if p["ref"] in outside else None} for p in c["parts"]]}

    @app.put("/api/films/collections/{id}", dependencies=[me])
    async def follow_collection(id: int, body: Switch):
        await hub.own_films.follow(id, body.on)
        hub.forget("film")

    # one by one, from Sonarr or Radarr and back
    @app.get("/api/move/{kind}", dependencies=[me])
    async def to_move(kind: Kind):
        own = hub.own(kind)
        rows = await outcome(own.mover.listed) if own.mode != "trial" else {"ok": True, "data": {"rows": [], "both": []}}
        return {"mode": own.mode, "rows": rows, "moved": own.mover.here(), "job": own.mover.job}

    @app.get("/api/move/{kind}/job", dependencies=[me])
    async def moving_now(kind: Kind):
        return hub.own(kind).mover.job

    @app.post("/api/move/{kind}", dependencies=[me])
    async def move(kind: Kind, body: Move):
        await hub.own(kind).mover.start(body.refs, body.action)

    # Plex and Jellyfin
    @app.get("/api/players", dependencies=[me])
    async def all_players():
        return viewing.public()

    @app.put("/api/players/{player}/viewers", dependencies=[me])
    async def show_viewers(player: Literal["plex", "jellyfin"], body: Viewers):
        viewing.switch(player, {k: v for k, v in body.model_dump().items() if v is not None})
        viewing.fresh()

    @app.put("/api/players/{player}", dependencies=[me])
    async def save_player(player: Literal["plex", "jellyfin"], body: Player):
        libraries = await players.save(player, body.model_dump() | {"url": clean_url(body.url)})
        viewing.fresh(age=0)
        return {"libraries": libraries}

    @app.delete("/api/players/{player}", dependencies=[me])
    async def forget_player(player: Literal["plex", "jellyfin"]):
        players.forget(player)

    # subtitles
    @app.get("/api/subtitles", dependencies=[me])
    async def subtitle_setup():
        return subtitles.public()

    @app.get("/api/subtitles/history", dependencies=[me])
    async def subtitle_history(before: int):
        return subtitles.history(before)

    @app.get("/api/subtitles/posters/{kind}", dependencies=[me])
    async def subtitle_posters(kind: Kind):
        return {"busy": subtitles.busy(kind), "have": subtitles.have(kind)} if hub.built_in(kind) else {"busy": {}, "have": {}}

    @app.put("/api/subtitles/sites/{site}", dependencies=[me])
    async def save_subtitle_site(site: Literal["opensubtitles", "subdl"], body: SubtitleSite):
        await subtitles.sites.save(site, body.model_dump(exclude={"vpn"}), body.vpn)

    @app.put("/api/subtitles/sites/{site}/vpn", dependencies=[me])
    async def subtitle_site_through_vpn(site: Literal["opensubtitles", "subdl"], body: Switch):
        await subtitles.sites.through_vpn(site, body.on)

    @app.delete("/api/subtitles/sites/{site}", dependencies=[me])
    async def forget_subtitle_site(site: Literal["opensubtitles", "subdl"]):
        subtitles.sites.forget(site)

    @app.put("/api/subtitles/order", dependencies=[me])
    async def subtitle_order(body: SubtitleOrder):
        if len({*body.order}) < len(SUBTITLE_ORDER):
            raise HTTPException(422, "The order must hold every site once.")
        store.put("subtitle_order", body.order)

    @app.put("/api/subtitles/release", dependencies=[me])
    async def subtitle_release(body: SubtitleRelease):
        store.put("subtitle_release", subtitles.borrow.setup() | body.model_dump(exclude_none=True))

    @app.get("/api/subtitles/library/missing", dependencies=[me])
    async def subtitle_library_missing():
        return await subtitles.missing()

    @app.post("/api/subtitles/library", dependencies=[me])
    async def complete_subtitle_library(body: SubtitleLibrary):
        return {"titles": await subtitles.complete(body.radarr, body.automatic)}

    @app.put("/api/subtitles/library", dependencies=[me])
    async def pause_subtitle_library(body: Switch):
        subtitles.pause(body.on)

    @app.put("/api/subtitles/automatic/{kind}", dependencies=[me])
    async def automatic_subtitles(kind: Kind, body: Switch):
        subtitles.switch(kind, body.on)

    @app.post("/api/library/{kind}/{id}/subtitles", dependencies=[me])
    async def find_subtitles(kind: Kind, id: int, body: SubtitleSearch):
        if kind == "series" and not hub.built_in("series"):         # only then the files are here
            raise HTTPException(404, "This title is no longer in the library.")
        await subtitles.by_hand(kind, id, body.season, body.episode, body.timing, body.speech)

    @app.post("/api/library/{kind}/{id}/subtitles/bad", dependencies=[me])
    async def bad_subtitle(kind: Kind, id: int, body: BadSubtitle):
        if kind == "series" and not hub.built_in("series"):
            raise HTTPException(404, "This title is no longer in the library.")
        return {"searching": await subtitles.bad(kind, id, body.episode, body.reason, body.file, body.track)}

    @app.get("/api/subtitles/reports", dependencies=[me])
    async def timing_reports(kind: Kind | None = None, id: int | None = None):
        """How the last subtitles were aligned, line by line. Of everything, or of one title."""
        if kind and (id is None or kind == "series" and not hub.built_in("series")):
            raise HTTPException(404, "This title is no longer in the library.")
        return Response(await asyncio.to_thread(subtitles.reports, kind, id), media_type="text/plain; charset=utf-8", headers={"Content-Disposition": "attachment; filename=thuisbios-timing.txt"})

    @app.delete("/api/subtitles/changed/{id}", dependencies=[me])
    async def put_changed_subtitle_back(id: int):
        await subtitles.put_back(id)

    @app.delete("/api/subtitles/bad/{id}", dependencies=[me])
    async def not_bad_subtitle(id: int):
        await subtitles.not_bad(id)

    @app.get("/api/library/{kind}/{id}/subtitles", dependencies=[me])
    async def subtitle_state(kind: Kind, id: int, files: bool = False):
        return subtitles.now(kind, id) | ({"files": await subtitles.look_at(id)} if files and kind == "film" else {})

    # the name on the internet for your home
    @app.get("/api/home", dependencies=[me])
    async def home_name():
        return await home.status()

    @app.put("/api/home", dependencies=[me])
    async def save_home_name(body: HomeName):
        await home.save(body.provider, body.values)

    @app.delete("/api/home", dependencies=[me])
    async def forget_home_name():
        home.forget()

    # settings
    @app.get("/api/connections", dependencies=[me])
    async def connections():
        out = []
        for role, engines in ENGINES.items():
            config = dict(hub.config(role) or {})
            saved = [s for s in SECRETS if config.pop(s, "")]
            out.append({"role": role, "engines": [{"id": k, "label": c.label, "needs": c.needs}
                                                  for k, c in engines.items()], "config": config, "saved": saved, "quiet": hub.quiet(role)})
        return out

    @app.put("/api/connections/{role}", dependencies=[me])
    async def connect(role: str, body: Connection):
        if role not in ENGINES or body.engine not in ENGINES[role]:
            raise HTTPException(404, "Unknown app.")
        config = body.model_dump() | {"url": clean_url(body.url)}
        old = hub.config(role) or {}
        # an empty key keeps the saved one, but never sends it to a different address
        for s in SECRETS:
            if not config[s] and old.get("url") == config["url"]:
                config[s] = old.get(s, "")
        trial = hub.make(role, config)
        try:
            version = await trial.check()
        finally:
            await trial.close()
        await hub.reconnect(role, config)
        inbox.again()
        return {"version": version}

    @app.put("/api/connections/{role}/quiet", dependencies=[me])
    async def quiet(role: str, body: Quiet):
        if role not in KINDS or not hub.config(role):
            raise HTTPException(404, "Unknown app.")
        hub.hush(role, body.on)
        inbox.again()
        note("connected apps: no warning when it is off" if body.on else "connected apps: warning again when it is off", role=role)

    @app.delete("/api/connections/{role}", dependencies=[me])
    async def disconnect(role: str):
        if role in ENGINES:
            await hub.reconnect(role, None)
            inbox.again()

    return app

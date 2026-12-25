"""Your own interface. Keep this port inside your home network."""
from __future__ import annotations

import asyncio
import secrets
import time
from typing import Annotated, Literal
from urllib.parse import urlsplit

from fastapi import Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field

from .connectors import ENGINES
from .hub import KINDS, Hub, outcome
from .requests import Requests
from .store import Store, hash_password
from .web import NAME, Door, base_app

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


class SearchNow(BaseModel):
    season: int | None = None


class Watch(BaseModel):
    on: bool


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
    password: Password | None = None


class Address(BaseModel):
    url: str = Field(max_length=300)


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


def build(store: Store, hub: Hub, requests: Requests):
    app = base_app("owner")
    door = Door(store, "owner", days=30)
    me = Depends(door.user)

    def has_owner() -> bool:
        return store.one("SELECT 1 FROM users WHERE role='owner'") is not None

    @app.get("/api/state")
    async def state(request: Request):
        u = store.session_user(request.cookies.get(door.cookie), "owner")
        return {"name": NAME, "setup": not has_owner(), "user": u and u["name"]}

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

    # home
    @app.get("/api/overview", dependencies=[me])
    async def overview():
        health, down, cal, *libs = await asyncio.gather(
            hub.health(), hub.downloads(), hub.calendar(7), *(outcome(lambda k=k: hub.titles(k)) for k in KINDS))
        return {"health": health, "downloads": down, "calendar": cal,
                "libraries": {k: {"count": len(r["data"]), "size": sum(t.size for t in r["data"])} if r["ok"] else None
                              for k, r in zip(KINDS, libs)},
                "connected": [r for r in ENGINES if hub.config(r)]}

    @app.get("/api/pending", dependencies=[me])
    async def pending():
        return store.one("SELECT COUNT(*) n FROM requests WHERE status='pending'")

    # library
    @app.get("/api/library/{kind}", dependencies=[me])
    async def library(kind: Kind):
        titles, busy = await asyncio.gather(hub.titles(kind), hub.busy(kind))
        return [{k: v for k, v in t.dict().items() if k not in ("overview", "seasons")} | {"busy": t.id in busy}
                for t in titles]

    @app.get("/api/search", dependencies=[me])
    async def search(q: str):
        return await hub.search(q[:100])

    @app.get("/api/options/{kind}", dependencies=[me])
    async def options(kind: Kind):
        chosen = hub.config(kind) or {}
        return await hub.library(kind).options() | {"profile": chosen.get("profile"), "folder": chosen.get("folder")}

    @app.post("/api/library/{kind}", dependencies=[me])
    async def add(kind: Kind, body: Add):
        try:
            return {"id": await hub.library(kind).add(body.ref, body.scope, body.profile, body.folder)}
        finally:
            hub.forget(kind)

    @app.get("/api/library/{kind}/{id}", dependencies=[me])
    async def title(kind: Kind, id: int):
        t = next((t for t in await hub.titles(kind) if t.id == id), None)
        if not t:
            raise HTTPException(404, "This title is no longer in the library.")
        return t.dict() | {"episodes": await hub.library(kind).episodes(id), "busy": id in await hub.busy(kind)}

    @app.delete("/api/library/{kind}/{id}", dependencies=[me])
    async def remove(kind: Kind, id: int, files: bool = False):
        await hub.library(kind).remove(id, files)
        hub.forget(kind)

    @app.post("/api/library/{kind}/{id}/search", dependencies=[me])
    async def search_now(kind: Kind, id: int, body: SearchNow):
        await hub.library(kind).search_now(id, body.season)

    @app.put("/api/library/series/{id}/season/{season}", dependencies=[me])
    async def watch(id: int, season: int, body: Watch):
        await hub.library("series").watch_season(id, season, body.on)
        hub.forget("series")

    @app.get("/api/library/{kind}/{id}/releases", dependencies=[me])
    async def releases(kind: Kind, id: int, season: int | None = None, episode: int | None = None):
        return await hub.library(kind).releases(id, season, episode)

    @app.post("/api/library/{kind}/grab", dependencies=[me])
    async def grab(kind: Kind, body: Grab):
        await hub.library(kind).grab(body.guid, body.indexer_id)
        hub.forget(kind)

    @app.get("/api/missing", dependencies=[me])
    async def missing():
        async def subtitles():
            return await hub.use("subtitles").wanted() if hub.config("subtitles") else None
        found = await asyncio.gather(*(outcome(lambda k=k: hub.library(k).missing()) for k in KINDS), outcome(subtitles))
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
        await hub.use("downloader").limit(body.kb)

    @app.post("/api/downloads/{action}", dependencies=[me])
    async def all_downloads(action: Literal["pause", "resume"]):
        await getattr(hub.use("downloader"), action)()

    @app.post("/api/downloads/item/{id}/{action}", dependencies=[me])
    async def one_download(id: int, action: Literal["pause", "resume", "top", "delete"]):
        await hub.use("downloader").act(id, action)
        for k in KINDS:
            hub.forget(k)

    @app.post("/api/queue/{kind}/{id}/drop", dependencies=[me])
    async def drop(kind: Kind, id: int, body: Drop):
        await hub.library(kind).drop(id, body.retry)
        hub.forget(kind)

    # requests and friends
    @app.get("/api/requests", dependencies=[me])
    async def request_list():
        return await requests.listing()

    @app.post("/api/requests/{id}/approve", dependencies=[me])
    async def approve(id: int, body: Approve):
        await requests.approve(id, body.scope, body.profile, body.folder)

    @app.post("/api/requests/{id}/decline", dependencies=[me])
    async def decline(id: int, body: Decline):
        requests.decline(id, body.reason.strip())

    @app.get("/api/friends", dependencies=[me])
    async def friends():
        store.run("DELETE FROM invites WHERE expires<?", time.time())
        people = store.all("SELECT id,name,active,auto_approve,weekly_limit FROM users WHERE role='friend' ORDER BY name")
        return {"people": [p | {"used": requests.used(p["id"])} for p in people],
                "invites": store.all("SELECT * FROM invites ORDER BY expires DESC"),
                "url": store.get("friends_url", "")}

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

    @app.put("/api/friends/{id}", dependencies=[me])
    def friend(id: int, body: Friend):
        changes = body.model_dump(exclude_none=True)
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

    # settings
    @app.get("/api/connections", dependencies=[me])
    async def connections():
        out = []
        for role, engines in ENGINES.items():
            config = dict(hub.config(role) or {})
            saved = [s for s in SECRETS if config.pop(s, "")]
            out.append({"role": role, "engines": [{"id": k, "label": c.label, "needs": c.needs}
                                                  for k, c in engines.items()], "config": config, "saved": saved})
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
        return {"version": version}

    @app.delete("/api/connections/{role}", dependencies=[me])
    async def disconnect(role: str):
        if role in ENGINES:
            await hub.reconnect(role, None)

    @app.get("/api/indexers", dependencies=[me])
    async def indexers():
        return await hub.use("indexers").indexers()

    return app

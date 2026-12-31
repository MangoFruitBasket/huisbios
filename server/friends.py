"""The app your friends use. The only part that may be reachable from outside.

It has its own port, its own logins and a handful of routes. Anything that isn't
in this file can't be reached from here.
"""
from __future__ import annotations

import sqlite3
import time
from typing import Literal

from fastapi import Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field

from .hub import KINDS, Hub, outcome
from .owner import Kind, Login, Name, Password
from .push import SERVICE, Push, read_key
from .requests import RequestError, Requests
from .store import Store, digest
from .web import NAME, Door, Limiter, Ref, base_app
from .week import WeekLink


# With this Android opens your invitation links in the app. The fingerprint of the key the app is signed with; it isn't secret.
APP = {"namespace": "android_app", "package_name": "nl.thuisbios.app",
       "sha256_cert_fingerprints": ["2C:D2:1C:99:AF:08:94:82:04:19:B8:DC:4D:E9:B8:15:C7:C7:D7:7A:C7:9C:82:89:4E:81:26:44:3F:C5:89:F4"]}




class Join(BaseModel):
    code: str = Field(max_length=60)
    name: Name
    password: Password


class Ask(BaseModel):
    kind: Kind
    ref: str = Field(pattern=r"^(tvdb|tmdb):[1-9]\d{0,9}$")
    scope: Literal["all", "first", "last"] = "all"


class Watched(BaseModel):
    done: bool


class Phone(BaseModel):
    endpoint: str = Field(max_length=1000, pattern="^" + SERVICE.replace(".", r"\.") + r"[A-Za-z0-9/_:.-]+$")
    p256dh: str = Field(max_length=100)
    auth: str = Field(max_length=40)


def public(t: dict) -> dict:
    """Only what a friend needs to see: no paths, sizes or internal ids."""
    state = t["state"]
    if t.get("busy"):
        state = "downloading"
    return {"kind": t["kind"], "ref": t["ref"], "title": t["title"], "year": t["year"], "poster": t["poster"],
            "overview": t["overview"], "state": state, "airing": t.get("airing"), "fixed": bool(t.get("app")),
            "seasons": len([s for s in t["seasons"] if s["number"] > 0])}


def in_full(t: dict) -> dict:
    """The same for one title, with its seasons and episodes, or the dates of a film."""
    return public(t) | {"dates": t["dates"], "per_season": [{k: s[k] for k in ("number", "have", "total")} for s in t["seasons"]],
                        "episodes": [{k: e[k] for k in ("season", "number", "title", "date", "have")} | {"wanted": (t["id"] is not None or bool(t.get("app"))) and e["monitored"]} for e in t["episodes"]]}


def build(store: Store, hub: Hub, requests: Requests, push: Push, week: WeekLink):
    app = base_app("friends")
    door = Door(store, "friend", days=90)
    searches, looks, joins = Limiter(40, 60), Limiter(40, 60), Limiter(30, 900)

    def quota(u: dict) -> dict:
        return {"limit": u["weekly_limit"], "used": requests.used(u["id"])}

    @app.get("/api/state")
    async def state(request: Request):
        u = store.session_user(request.cookies.get(door.cookie), "friend")
        return {"name": NAME, "user": u and u["name"], "quota": u and quota(u), "lang": u["lang"] if u else ""}

    door.language(app)
    door.posters(app)

    @app.post("/api/login")
    def login(body: Login, request: Request, response: Response):
        door.login(request, response, body.name, body.password)

    @app.post("/api/logout")
    async def logout(request: Request, response: Response):
        door.leave(request, response)

    @app.post("/api/join")
    def join(body: Join, request: Request, response: Response):
        if joins.full("all"):
            raise HTTPException(429, "Too many attempts. Try again in 15 minutes.")
        try:
            with store.transaction():
                i = store.one("DELETE FROM invites WHERE code=? AND expires>? RETURNING *", body.code, time.time())
                if not i:
                    joins.hit("all")
                    raise RequestError("invite", "This invitation was used or has expired.")
                uid = store.add_user(body.name, body.password, "friend", i["auto_approve"], i["weekly_limit"])
        except sqlite3.IntegrityError:
            raise RequestError("name_taken", "That name is taken.") from None
        door.enter(request, response, uid)

    week.route(app)

    # for the Android app
    @app.get("/.well-known/assetlinks.json")
    async def links():
        return [{"relation": ["delegate_permission/common.handle_all_urls"], "target": APP}]

    @app.get("/api/phone")
    async def phone(user: dict = Depends(door.user)):
        return {"key": push.public, "admin": push.admin(user["id"]), "app": push.app.about()}

    @app.get("/api/app", dependencies=[Depends(door.user)])
    async def new_version():
        """The Android app itself, for a phone that has an older one."""
        newest = push.app.newest()
        if not newest:
            raise HTTPException(404, "There is no new version.")
        return Response(newest[1], media_type="application/vnd.android.package-archive")

    @app.post("/api/phone")
    async def add_phone(body: Phone, request: Request, user: dict = Depends(door.user)):
        try:
            read_key(body.p256dh, body.auth)
        except ValueError:
            raise HTTPException(422, "Unknown key.") from None
        push.add(digest(request.cookies[door.cookie]), body.endpoint, body.p256dh, body.auth)

    @app.get("/api/search")
    async def search(q: str, user: dict = Depends(door.user)):
        q = q.strip()[:80]
        if len(q) < 2:
            return {"items": [], "failed": False}
        if searches.full(str(user["id"])):
            raise HTTPException(429, "Too many searches. Wait a minute.")
        searches.hit(str(user["id"]))
        found = await hub.search(q)
        asked = {r["ref"] for r in store.all("SELECT ref FROM requests r JOIN request_people p ON p.request_id=r.id "
                                             "WHERE p.user_id=? AND r.status='pending'", user["id"])}
        mixed = sorted((t for k in KINDS for t in found[k].get("data", [])), key=lambda t: t["known"], reverse=True)
        return {"items": [public(t) | {"asked": t["ref"] in asked} for t in mixed],
                "failed": any(not found[k]["ok"] and found[k]["connected"] for k in KINDS)}

    @app.get("/api/title/{ref}")
    async def title(ref: Ref, user: dict = Depends(door.user)):
        if looks.full(str(user["id"])):
            raise HTTPException(429, "Too many searches. Wait a minute.")
        looks.hit(str(user["id"]))
        t = await hub.about("series" if ref.startswith("tvdb") else "film", ref)
        if not t:
            raise RequestError("not_found", "This title can't be found.")
        return in_full(t)

    @app.get("/api/new")
    async def new(user: dict = Depends(door.user)):
        titles = []
        for k in KINDS:
            r = await outcome(lambda k=k: hub.titles(k))
            titles += [t for t in r.get("data", []) if t.state in ("available", "partial")]
        titles.sort(key=lambda t: t.added or "", reverse=True)
        return [public(t.dict()) for t in titles[:24]]

    @app.get("/api/requests")
    async def mine(user: dict = Depends(door.user)):
        keys = ("id", "kind", "ref", "title", "year", "poster", "overview", "scope", "progress", "reason", "created", "done", "airing")
        return [{k: r[k] for k in keys} for r in await requests.listing(user["id"])]

    @app.post("/api/requests")
    async def ask(body: Ask, user: dict = Depends(door.user)):
        if body.ref.startswith("tvdb") != (body.kind == "series"):
            raise HTTPException(422, "Unknown title.")
        await requests.create(user, body.kind, body.ref, body.scope)
        return {"quota": quota(user)}

    @app.put("/api/requests/{id}/watched")
    async def watched(id: int, body: Watched, user: dict = Depends(door.user)):
        await requests.watched(id, user["id"], body.done)

    @app.delete("/api/requests/{id}")
    async def withdraw(id: int, user: dict = Depends(door.user)):
        requests.withdraw(id, user["id"])
        return {"quota": quota(user)}

    return app

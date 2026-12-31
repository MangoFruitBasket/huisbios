"""What the two web apps share: login, safety headers, error answers, files."""
from __future__ import annotations

import hashlib
import os
import time
from collections import defaultdict, deque
from pathlib import Path
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi import Path as PathParam
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .connectors import ConnectorError
from .diary import note
from .posters import Posters
from .requests import RequestError
from .store import Store

WEB = Path(__file__).parent.parent / "web"
NAME = os.environ.get("APP_NAME", "Thuisbios")
SLOW = 1.0          # seconds: an answer to a page that takes longer goes into the log
CSP = ("default-src 'self'; img-src 'self' https: data:; object-src 'none'; base-uri 'none'; "
       "form-action 'self'; frame-ancestors 'none'")


Ref = Annotated[str, PathParam(pattern=r"^(tvdb|tmdb):[1-9]\d{0,9}$")]           # a title, in the address of a page


class Language(BaseModel):
    lang: Literal["", "en", "nl"]           # empty: the same as the device


class Limiter:
    def __init__(self, times: int, seconds: float):
        self.times, self.seconds = times, seconds
        self.seen: dict[str, deque] = defaultdict(deque)

    def full(self, key: str) -> bool:
        now, q = time.monotonic(), self.seen[key]
        while q and q[0] < now - self.seconds:
            q.popleft()
        if not q:
            del self.seen[key]
        return len(q) >= self.times

    def hit(self, key: str) -> None:
        if len(self.seen) > 5000:
            self.seen.clear()
        self.seen[key].append(time.monotonic())


class Door:
    """Login for one web app. A session never works on the other port, also not that of a friend who is admin."""

    def __init__(self, store: Store, role: str, days: int):
        self.store, self.role, self.days = store, role, days
        self.cookie = f"huisbios_{role}"
        self.by_name, self.overall = Limiter(8, 900), Limiter(60, 900)

    def user(self, request: Request) -> dict:
        u = self.store.session_user(request.cookies.get(self.cookie), self.role)
        if not u:
            raise HTTPException(401, "Log in first.")
        return u

    def enter(self, request: Request, response: Response, user_id: int) -> None:
        secure = request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https"
        response.set_cookie(self.cookie, self.store.open_session(user_id, self.days, self.role), max_age=self.days * 86400,
                            httponly=True, samesite="lax", secure=secure)

    def login(self, request: Request, response: Response, name: str, password: str) -> dict:
        key = name.casefold()
        if self.by_name.full(key) or self.overall.full("all"):
            raise HTTPException(429, "Too many attempts. Try again in 15 minutes.")
        u = self.store.login(name, password, self.role)
        if not u:
            self.by_name.hit(key)
            self.overall.hit("all")
            raise HTTPException(401, "That name and password don't match.")
        self.enter(request, response, u["id"])
        return u

    def confirm(self, user: dict, password: str) -> None:
        """Ask for the password again before something important. Not a 401: you stay logged in."""
        key = "confirm " + user["name"].casefold()
        if self.by_name.full(key):
            raise HTTPException(429, "Too many attempts. Try again in 15 minutes.")
        if not self.store.login(user["name"], password, self.role):
            self.by_name.hit(key)
            raise HTTPException(403, "Your current password isn't right.")

    def leave(self, request: Request, response: Response) -> None:
        self.store.close_session(request.cookies.get(self.cookie))
        response.delete_cookie(self.cookie)

    def posters(self, app: FastAPI) -> None:
        """The pictures that are kept here, for whoever is logged in."""
        kept = Posters(Path(os.environ.get("CONFIG_DIR", "/config")) / "posters")

        @app.get("/posters/{name}", dependencies=[Depends(self.user)])
        def poster(name: str):
            found = kept.read(name)
            if not found:
                raise HTTPException(404, "This picture is not here.")
            return Response(found[0], media_type=found[1])

    def language(self, app: FastAPI) -> None:
        """Everyone chooses their own. The pages have the texts, see web/."""
        @app.put("/api/language")
        async def choose(body: Language, user: dict = Depends(self.user)):
            self.store.run("UPDATE users SET lang=? WHERE id=?", body.lang, user["id"])


def build_of(folder: str) -> str:
    """Stands for the files of the page, so that an open page can tell that there are newer ones. See fresh in web/shared/ui.js."""
    found = hashlib.sha256()
    for p in sorted(p for part in (folder, "shared") for p in (WEB / part).iterdir() if p.is_file()):
        found.update(p.name.encode() + b"\0" + hashlib.sha256(p.read_bytes()).digest())
    return found.hexdigest()[:12]


def base_app(folder: str) -> FastAPI:
    app, build = FastAPI(docs_url=None, redoc_url=None, openapi_url=None), build_of(folder)
    page = (WEB / folder / "index.html").read_text("utf-8").replace("<html ", f'<html data-build="{build}" ', 1)

    @app.middleware("http")
    async def guard(request: Request, call_next):
        # other websites can't send this header, so they can't act on your behalf
        if request.method not in ("GET", "HEAD") and request.headers.get("x-app") != "huisbios":
            return JSONResponse({"detail": "Blocked."}, 403)
        start = time.monotonic()
        response = await call_next(request)
        if request.method == "GET" and (seconds := time.monotonic() - start) >= SLOW:
            # the address as it is written in the code: a secret link doesn't end up in the log
            page = getattr(request.scope.get("route"), "path", "?")
            note.seldom(f"slow {page}", 60, "slow answer", page=page, took=f"{seconds:.1f}s")
        response.headers["Content-Security-Policy"] = CSP
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Build"] = build
        if request.url.path.startswith("/week/"):       # a secret link: search engines may not list or keep it
            response.headers["X-Robots-Tag"] = "noindex, nofollow, noarchive"
        response.headers["Cache-Control"] = "no-store" if request.url.path.startswith(("/api/", "/week/")) else "private, max-age=604800" if request.url.path.startswith("/posters/") and response.status_code == 200 else "no-cache"
        return response

    @app.exception_handler(ConnectorError)
    async def connector_error(_, e: ConnectorError):
        return JSONResponse({"detail": str(e)}, 502)

    @app.exception_handler(RequestError)
    async def request_error(_, e: RequestError):
        return JSONResponse({"detail": str(e), "code": e.code}, 409)

    @app.get("/healthz")
    async def healthz():
        return {"ok": True}

    @app.get("/")
    async def index():
        return HTMLResponse(page)

    @app.get("/api/build")
    async def which():
        return {"build": build}

    @app.get("/sw.js")
    async def worker():
        return FileResponse(WEB / folder / "sw.js", media_type="text/javascript")

    @app.get("/manifest.webmanifest")
    async def manifest():
        return JSONResponse({
            "name": NAME, "short_name": NAME, "start_url": "/", "display": "standalone",
            "background_color": "#14262b", "theme_color": "#14262b",
            "icons": [{"src": f"/shared/icon-{s}.png", "sizes": f"{s}x{s}", "type": "image/png",
                       "purpose": "any maskable"} for s in (192, 512)]}, media_type="application/manifest+json")

    app.mount("/shared", StaticFiles(directory=WEB / "shared"))
    app.mount("/app", StaticFiles(directory=WEB / folder))
    return app

"""The NZB downloader as its own process. Huisbios talks to it through a socket file."""
from __future__ import annotations

import asyncio
import base64
import os
import signal
import sys
from pathlib import Path
from typing import Literal

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from ..diary import note
from .engine import Engine, LoginRefused, Server, Trouble
from .nzb import BadNzb, parse, summary

MAPPED = Path(os.environ.get("DOWNLOADS", "/downloads"))
ROOT = MAPPED / "NzbDownloads"


class OneServer(BaseModel):
    host: str = Field(pattern=r"^[A-Za-z0-9.-]{1,200}$")
    port: int = Field(563, ge=1, le=65535)
    username: str = Field("", max_length=200)
    password: str = Field("", max_length=200)
    connections: int = Field(20, ge=1, le=100)


class Servers(BaseModel):
    servers: list[OneServer] = Field(max_length=10)


class New(BaseModel):
    file: str = Field(max_length=150_000_000)
    name: str = Field("", max_length=400)
    place: Literal["film", "series", "manual"] = "manual"
    password: str = Field("", max_length=200)


class Settings(BaseModel):
    limit_kb: int | None = Field(None, ge=0)
    precheck: bool | None = None
    paused: bool | None = None


def content(text: str) -> bytes:
    try:
        return base64.b64decode(text, validate=True)
    except ValueError:
        raise BadNzb("This is not an NZB file.") from None


def build(engine: Engine | None, key: str) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware("http")
    async def guard(request: Request, call_next):
        if request.headers.get("x-key") != key:
            return JSONResponse({"detail": "Blocked."}, 403)
        if not engine:
            return JSONResponse({"detail": "The Downloads folder is missing or can't be written to. See Install in the README for the folder line and the commands."}, 503)
        return await call_next(request)

    @app.exception_handler(Trouble)
    @app.exception_handler(BadNzb)
    async def trouble(_, e):
        return JSONResponse({"detail": str(e)}, 422)

    @app.exception_handler(KeyError)
    async def unknown(_, e):
        return JSONResponse({"detail": "This download is no longer in the list."}, 404)

    @app.get("/status")
    def status():
        return engine.status()

    @app.get("/jobs")
    def jobs():
        return engine.listing()

    @app.get("/log")
    def log():
        return {"text": note.read()}

    @app.put("/servers")
    def servers(body: Servers):
        engine.set_servers([s.model_dump() for s in body.servers])

    @app.post("/servers/test")
    def test(body: OneServer):
        try:
            Server(body.model_dump(), 0).connect().close()
        except (OSError, LoginRefused, ValueError) as e:
            raise Trouble(Server.explain(e)) from None

    @app.put("/settings")
    def settings(body: Settings):
        with engine.work:
            if body.limit_kb is not None:
                engine.limit, engine.budget = body.limit_kb, 0
            if body.precheck is not None:
                engine.precheck = body.precheck
            if body.paused is not None:
                engine.paused = body.paused
                engine.problem = ""
            engine.work.notify_all()

    @app.post("/jobs")
    def add(body: New):
        return {"id": engine.add(content(body.file), body.name, body.place, body.password)}

    @app.post("/sweep")
    def sweep():
        return engine.sweep()

    @app.post("/check")
    def check(body: New):
        data = content(body.file)
        return summary(parse(data)) | engine.check(data)

    @app.post("/jobs/{id}/{action}")
    def act(id: str, action: Literal["pause", "resume", "top", "retry", "force"]):
        engine.act(id, action)

    @app.delete("/jobs/{id}")
    def remove(id: str, files: bool = False):
        engine.remove(id, files)

    return app


async def main():
    os.umask(0o002)
    note.who = "nzb"
    try:
        ROOT.mkdir(mode=0o775, exist_ok=True)
        engine = Engine(ROOT, Path(os.environ.get("SERIES_DIR", "/series")), Path(os.environ.get("MANUAL_DIR", "/manual")), Path(os.environ.get("FILMS_DIR", "/films")))
        note.open(engine.store)
        note("started", jobs=len(engine.jobs), user=f"{os.getuid()}:{os.getgid()}")
    except OSError as e:
        print(f"NZB downloads are off: {e}", flush=True)
        engine = None
    path = Path(os.environ["USENET_SOCKET"])
    path.unlink(missing_ok=True)
    server = uvicorn.Server(uvicorn.Config(build(engine, os.environ["USENET_KEY"]), uds=str(path), access_log=False, log_level="warning"))
    task = asyncio.create_task(server._serve())
    while not server.started and not task.done():
        await asyncio.sleep(.05)
    os.chmod(path, 0o660)
    loop = asyncio.get_running_loop()
    for s in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(s, lambda: setattr(server, "should_exit", True))
    await task
    if engine:
        await asyncio.to_thread(engine.close)
        note("stopped")


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))

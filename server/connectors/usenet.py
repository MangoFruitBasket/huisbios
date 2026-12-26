"""The built-in NZB downloader, seen as a downloader. Route 2 can use it like any other."""
from __future__ import annotations

import base64

from .base import ConnectorError, Download, Downloader


class BuiltinUsenet(Downloader):
    label, needs = "NZB", ()

    def __init__(self, usenet):
        super().__init__({})
        self.usenet = usenet

    @property
    def ready(self) -> bool:
        return bool(self.usenet.servers())

    async def check(self) -> str:
        await self.usenet.ask("GET", "/status")
        return "built in"

    async def add(self, kind: str, data: bytes, name: str) -> str:
        """For the Sonarr and Radarr replacement: films go to Movie Downloads, series to TV Downloads."""
        if kind not in ("film", "series"):
            raise ConnectorError("Unknown kind.")
        return (await self.usenet.ask("POST", "/jobs", json={"file": base64.b64encode(data).decode(), "name": name, "place": kind}))["id"]

    async def status(self) -> dict:
        s = await self.usenet.ask("GET", "/status")
        return {"speed": s["speed"], "left": s["left"], "paused": s["paused"], "limit": s["limit_kb"], "free": s["free"]}

    async def downloads(self) -> list[Download]:
        return [Download(j["id"], j["name"], j["size"], j["size"] - j["done"], j["state"], j["message"], j["id"])
                for j in await self.usenet.ask("GET", "/jobs") if j["state"] not in ("done", "failed")]

    async def history(self, limit=30) -> list[dict]:
        rows = [j for j in await self.usenet.ask("GET", "/jobs") if j["state"] in ("done", "failed")]
        return [{"name": j["name"], "size": j["size"], "ok": j["state"] == "done", "status": j["message"] or j["result"], "date": None} for j in rows[:limit]]

    async def pause(self):
        await self.usenet.change(paused=True)

    async def resume(self):
        await self.usenet.change(paused=False)

    async def limit(self, kb_per_second):
        await self.usenet.change(limit_kb=kb_per_second)

    async def act(self, id, action):
        if action == "delete":
            await self.usenet.ask("DELETE", f"/jobs/{id}")
        elif action in ("pause", "resume", "top"):
            await self.usenet.ask("POST", f"/jobs/{id}/{action}")
        else:
            raise ConnectorError("Unknown action.")

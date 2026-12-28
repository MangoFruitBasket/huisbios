"""The built-in torrent client, seen as a downloader. Route 2 can use it like any other."""
from __future__ import annotations

from .base import ConnectorError, Download, Downloader


COMPLETE = ("seeding", "waiting to share", "done")


class BuiltinTorrents(Downloader):
    label, needs = "Torrents", ()

    def __init__(self, vpn):
        super().__init__({})
        self.vpn = vpn

    @property
    def ready(self) -> bool:
        return self.vpn.state == "on"

    async def check(self) -> str:
        await self.vpn.ask("GET", "/status")
        return "built in"

    async def status(self) -> dict:
        s = await self.vpn.ask("GET", "/status")
        rows = await self.vpn.ask("GET", "/torrents")
        busy = [t for t in rows if t["state"] not in COMPLETE]
        # it has no switch for everything, so it counts as paused when every download is
        return {"speed": s["down"], "left": sum(t["size"] - t["done"] for t in busy), "paused": bool(busy) and all(t["state"] == "paused" for t in busy), "limit": s["settings"]["down_kb"], "free": 0}

    async def downloads(self) -> list[Download]:
        return [Download(t["hash"], t["name"], t["size"], t["size"] - t["done"], t["state"], t["error"], t["hash"])
                for t in await self.vpn.ask("GET", "/torrents") if t["state"] not in COMPLETE]

    async def history(self, limit=30) -> list[dict]:
        return [{"name": t["name"], "size": t["size"], "ok": True, "status": t["state"], "date": None}
                for t in await self.vpn.ask("GET", "/torrents") if t["state"] in COMPLETE][:limit]

    async def add(self, kind: str, magnet: str | None = None, file: str | None = None) -> str:
        """For the Sonarr and Radarr replacement: films go to Movie Downloads, series to TV Downloads."""
        if kind not in ("film", "series"):
            raise ConnectorError("Unknown kind.")
        return (await self.vpn.ask("POST", "/torrents", json={"place": kind, "magnet": magnet, "file": file}))["hash"]

    async def _all(self, action):
        """Only what isn't finished: sharing goes on, and what stopped sharing doesn't start again."""
        for t in await self.vpn.ask("GET", "/torrents"):
            if t["state"] not in COMPLETE and (t["state"] == "paused") == (action == "resume"):
                await self.act(t["hash"], action)

    async def pause(self):
        await self._all("pause")

    async def resume(self):
        await self._all("resume")

    async def limit(self, kb_per_second):
        s = (await self.vpn.ask("GET", "/status"))["settings"]
        await self.vpn.ask("PUT", "/settings", json=s | {"down_kb": kb_per_second})

    async def act(self, id, action):
        if action == "delete":
            await self.vpn.ask("DELETE", f"/torrents/{id}")
        elif action in ("pause", "resume", "top"):
            await self.vpn.ask("POST", f"/torrents/{id}/{action}")
        else:
            raise ConnectorError("Unknown action.")

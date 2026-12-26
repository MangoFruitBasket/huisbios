"""How the web app reaches the NZB downloader."""
from __future__ import annotations

import asyncio
import os
import secrets
import sys
from pathlib import Path

import httpx

from ..connectors import ConnectorError
from ..store import Store


class Usenet:
    def __init__(self, store: Store):
        self.store = store
        self.own = "USENET_KEY" not in os.environ        # boot.py starts it when it can, as a separate user
        self.key = os.environ.get("USENET_KEY") or secrets.token_hex(16)
        self.socket = Path(os.environ.get("USENET_SOCKET") or f"/tmp/huisbios-usenet-{os.getpid()}.sock")
        self.http = httpx.AsyncClient(transport=httpx.AsyncHTTPTransport(uds=str(self.socket)), base_url="http://usenet", timeout=200, headers={"x-key": self.key})
        # the check beforehand is off since a bad download stops by itself; once, also for who saved the old setting
        if not store.get("usenet_precheck_off"):
            if (saved := store.get("usenet_settings")) and saved.get("precheck"):
                store.put("usenet_settings", saved | {"precheck": False})
            store.put("usenet_precheck_off", True)

    def servers(self) -> list[dict]:
        return self.store.get("usenet_servers", [])

    def settings(self) -> dict:
        return {"limit_kb": 0, "precheck": False, "paused": False} | self.store.get("usenet_settings", {})

    async def send(self, method: str, path: str, **kw):
        try:
            r = await self.http.request(method, path, **kw)
        except httpx.HTTPError:
            raise ConnectorError("The NZB downloader doesn't answer. It may still be starting.") from None
        body = r.json() if r.content else None
        if r.status_code >= 400:
            detail = body.get("detail") if isinstance(body, dict) else None
            raise ConnectorError(detail if isinstance(detail, str) else "The NZB downloader refused this.")
        return body

    async def ask(self, method: str, path: str, **kw):
        # it keeps no passwords, so after a restart it gets the settings again
        if not (await self.send("GET", "/status"))["configured"]:
            await self.push()
        return await self.send(method, path, **kw)

    async def push(self) -> None:
        await self.send("PUT", "/settings", json=self.settings())
        await self.send("PUT", "/servers", json={"servers": self.servers()})

    async def save_server(self, row: dict, index: int | None) -> None:
        rows = self.servers()
        if index is not None:
            if not 0 <= index < len(rows):
                raise ConnectorError("This server no longer exists.")
            old = rows[index]
            # the saved password only goes to the server it belongs to
            if not row["password"] and (old["host"], old["username"]) == (row["host"], row["username"]):
                row["password"] = old["password"]
        await self.send("POST", "/servers/test", json=row)
        rows = [*rows, row] if index is None else [row if i == index else r for i, r in enumerate(rows)]
        self.store.put("usenet_servers", rows)
        await self.push()

    async def remove_server(self, index: int) -> None:
        self.store.put("usenet_servers", [r for i, r in enumerate(self.servers()) if i != index])
        await self.push()

    async def change(self, **what) -> None:
        self.store.put("usenet_settings", self.settings() | what)
        await self.ask("PUT", "/settings", json=what)

    async def keep(self) -> None:
        """Resumes downloads after a restart, and runs the downloader itself where boot.py can't."""
        process = None
        try:
            while True:
                if self.own and (process is None or process.returncode is not None):
                    env = os.environ | {"USENET_KEY": self.key, "USENET_SOCKET": str(self.socket)}
                    process = await asyncio.create_subprocess_exec(sys.executable, "-m", "server.usenet.agent", env=env)
                    await asyncio.sleep(1)
                try:
                    if not (await self.send("GET", "/status"))["configured"]:
                        await self.push()
                except ConnectorError:
                    pass
                await asyncio.sleep(3)
        finally:
            if process and process.returncode is None:
                process.terminate()
                try:
                    await asyncio.wait_for(process.wait(), 8)
                except TimeoutError:
                    process.kill()
            self.socket.unlink(missing_ok=True) if self.own else None

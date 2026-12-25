"""Keeps a name on the internet pointing at your home, also when your address changes.

A provider is a class with the fields it needs and an update(). To support another one: write it
and add it to PROVIDERS. The screen, the saving and the checking work for all of them.
"""
from __future__ import annotations

import asyncio
import ipaddress
import os
import re
import socket
import time
from urllib.parse import urlsplit

import httpx

from .connectors import ConnectorError
from .store import Store

MY_IP = os.environ.get("IP_CHECK") or "https://api.ipify.org"
EVERY, AGAIN = 300, 86400           # look every five minutes; tell the provider at least once a day


class DuckDns:
    label = "DuckDNS"
    help = "Log in on duckdns.org, choose a name there, and copy the token at the top of that page."
    # secret: never leaves the server again
    fields = ({"id": "name", "label": "Name", "after": ".duckdns.org"}, {"id": "token", "label": "Token", "secret": True})
    api = os.environ.get("DUCKDNS_URL", "https://www.duckdns.org/update")

    @staticmethod
    def clean(values: dict) -> dict:
        name = values["name"].strip().lower().removeprefix("https://").removeprefix("http://").rstrip("/").removesuffix(".duckdns.org")
        if not re.fullmatch(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?", name):
            raise ConnectorError("This isn't a DuckDNS name. Fill in only the part before .duckdns.org.")
        if not re.fullmatch(r"[A-Za-z0-9-]{10,100}", values["token"].strip()):
            raise ConnectorError("This isn't a DuckDNS token. Copy it from the top of duckdns.org after logging in.")
        return {"name": name, "token": values["token"].strip()}

    @staticmethod
    def host(values: dict) -> str:
        return values["name"] + ".duckdns.org"

    @classmethod
    async def update(cls, web: httpx.AsyncClient, values: dict, ip: str) -> None:
        r = await web.get(cls.api, params={"domains": values["name"], "token": values["token"], "ip": ip})
        if r.status_code != 200 or r.text.strip()[:2] not in ("OK", "KO"):
            raise ConnectorError("DuckDNS isn't answering normally.")
        if not r.text.startswith("OK"):
            raise ConnectorError("DuckDNS doesn't accept this name and token together. Check both.")


PROVIDERS = {"duckdns": DuckDns}


async def lookup(host: str) -> set[str]:
    try:
        rows = await asyncio.wait_for(asyncio.get_running_loop().getaddrinfo(host, None, family=socket.AF_INET), 8)
        return {r[4][0] for r in rows}
    except (OSError, TimeoutError, UnicodeError):
        return set()


class HomeAddress:
    def __init__(self, store: Store):
        self.store, self.lock = store, asyncio.Lock()
        self.seen = {"ip": None, "checked": 0.0, "told": 0.0, "problem": ""}
        self.names: dict[str, bool | None] = {}

    def setup(self) -> dict | None:
        return self.store.get("home_address")

    async def own(self, web: httpx.AsyncClient) -> str:
        """Over your normal connection. The VPN is only there for the torrent client, so this is really home."""
        ip = ipaddress.ip_address((await web.get(MY_IP)).text.strip())
        if ip.version != 4 or not ip.is_global and not os.environ.get("IP_CHECK"):
            raise ValueError
        return str(ip)

    async def tell(self, setup: dict, force: bool = False) -> None:
        async with self.lock, httpx.AsyncClient(timeout=20, trust_env=False, headers={"user-agent": "Huisbios"}) as web:
            try:
                ip = await self.own(web)
            except (httpx.HTTPError, ValueError):
                raise ConnectorError("Your own internet address can't be found right now.") from None
            self.seen["checked"] = time.time()
            if force or ip != self.seen["ip"] or time.time() - self.seen["told"] > AGAIN:
                p = PROVIDERS[setup["provider"]]
                try:
                    await p.update(web, setup["values"], ip)
                except httpx.HTTPError:         # without details: the address of the request holds the token
                    raise ConnectorError(f"{p.label} can't be reached right now.") from None
                self.seen |= {"ip": ip, "told": time.time()}
            self.seen["problem"] = ""

    async def save(self, provider: str, values: dict) -> None:
        """Tries it first, and only keeps what works."""
        p, old = PROVIDERS.get(provider), self.setup()
        if not p:
            raise ConnectorError("This provider isn't known.")
        filled = {f["id"]: values.get(f["id"], "") for f in p.fields}
        for f in p.fields:
            if f.get("secret") and not filled[f["id"]] and old and old["provider"] == provider:
                filled[f["id"]] = old["values"][f["id"]]
        setup = {"provider": provider, "values": p.clean(filled)}
        await self.tell(setup, force=True)
        self.store.put("home_address", setup)
        self.names.clear()

    def forget(self) -> None:
        self.store.run("DELETE FROM settings WHERE key='home_address'")
        self.seen = {"ip": None, "checked": 0.0, "told": 0.0, "problem": ""}

    async def status(self) -> dict:
        setup = self.setup()
        out = {"providers": [{"id": k, "label": p.label, "help": p.help, "fields": list(p.fields)} for k, p in PROVIDERS.items()], "setup": None}
        if setup:
            p = PROVIDERS[setup["provider"]]
            secret = {f["id"] for f in p.fields if f.get("secret")}
            out |= {"setup": {"provider": setup["provider"], "values": {k: "" if k in secret else v for k, v in setup["values"].items()}}, "host": p.host(setup["values"]), **self.seen}
            # the name your friends use should end up at the same place
            theirs = urlsplit(self.store.get("friends_url", "")).hostname
            out["friends"] = {"host": theirs, "same": self.seen["ip"] in await lookup(theirs)} if theirs and self.seen["ip"] else None
        return out

    async def keep(self) -> None:
        while True:
            if setup := self.setup():
                try:
                    await self.tell(setup)
                except ConnectorError as e:
                    self.seen["problem"] = str(e)
                except Exception as e:          # must go on, and may not show what was asked
                    print("Home address:", type(e).__name__, flush=True)
            await asyncio.sleep(EVERY)

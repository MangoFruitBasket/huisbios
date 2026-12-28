"""What the torrent client gets told from time to time: slower at set hours, and off the list what you added yourself long ago.

This runs in the web app and not in the torrent client, because only the web app knows your time zone and what belongs to a series or film.
"""
from __future__ import annotations

import asyncio
import time
from datetime import datetime

from ..connectors.base import ConnectorError
from ..diary import note
from ..store import Store

SLOW = {"on": False, "start": "18:00", "end": "23:00", "down_kb": 0, "up_kb": 0}
REMEMBER = 30           # torrents that were taken off the list, shown in Settings


def within(start: str, end: str, now: str) -> bool:
    """Times as 18:00. A period can go past midnight."""
    return start <= now < end if start < end else now >= start or now < end


class Routine:
    def __init__(self, store: Store, vpn, engines):
        self.store, self.vpn, self.engines = store, vpn, engines
        self.told = None

    # slower at set hours
    def slow(self) -> dict:
        return SLOW | self.store.get("torrent_slow", {})

    def slow_now(self) -> bool:
        s = self.slow()
        return s["on"] and within(s["start"], s["end"], datetime.now().strftime("%H:%M"))

    async def pace(self) -> None:
        """Said again every time, because the client forgets it when it restarts."""
        s, now = self.slow(), self.slow_now()
        limits = {k: s[k] if now else 0 for k in ("down_kb", "up_kb")}
        await self.vpn.ask("PUT", "/slow", json=limits)
        if limits != self.told and (now or self.told):
            note("torrents: slower speed on" if now else "torrents: normal speed again", **limits)
        self.told = limits

    # what you added yourself
    def days(self) -> int:
        """0 keeps them on the list until you remove them."""
        return self.store.get("torrent_own_days", 0)

    async def let_go(self) -> None:
        """Only the torrent goes. Its files are never deleted here."""
        if not (days := self.days()):
            return
        rows, ours = await self.vpn.ask("GET", "/torrents"), set().union(*(e.torrents() for e in self.engines()))
        for t in rows:
            if not t["finished"] or t["hash"] in ours or time.time() - t["finished"] < days * 86400:
                continue
            try:
                await self.vpn.ask("DELETE", f"/torrents/{t['hash']}", params={"files": False})
            except ConnectorError as e:
                note("torrents: could not be taken off the list", name=t["name"], error=str(e))
                continue
            note("torrents: taken off the list, files kept", name=t["name"], hash=t["hash"], after_days=days, ratio=t["ratio"], size=f"{t['size'] // 1048576}MB", own_folder=t["kept"])
            self.store.put("torrents_let_go", [{"name": t["name"], "at": time.time(), "size": t["size"], "kept": t["kept"]}, *self.gone()][:REMEMBER])

    def gone(self) -> list[dict]:
        return self.store.get("torrents_let_go", [])

    async def keep(self) -> None:
        while True:
            if self.vpn.state == "on":
                try:
                    await self.pace()
                    await self.let_go()
                except ConnectorError:
                    pass            # starting, or the connection was just lost
                except Exception as e:
                    note.failed("torrents", e)
            await asyncio.sleep(30)

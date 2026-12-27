"""Tells Plex and Jellyfin that there is something new, so it shows up right away."""
from __future__ import annotations

import asyncio

from .connectors import ConnectorError
from .connectors.http import Api
from .diary import note
from .store import Store

WAIT = 20           # seconds: a season comes in as several files, and one signal is enough
KINDS = {"plex": "Plex", "jellyfin": "Jellyfin"}


class Players:
    def __init__(self, store: Store, transport=None):
        self.store, self.transport = store, transport
        self.waiting: dict[str, asyncio.Task] = {}

    def saved(self) -> dict[str, dict]:
        return self.store.get("players", {})

    def public(self) -> list[dict]:
        now = self.saved()
        return [{"id": k, "label": label, "url": now.get(k, {}).get("url", ""), "on": k in now} for k, label in KINDS.items()]

    def api(self, player: str, config: dict) -> Api:
        key = config["api_key"]
        headers = {"X-Plex-Token": key} if player == "plex" else {"Authorization": f'MediaBrowser Client="Thuisbios", Device="Server", DeviceId="huisbios", Version="1", Token="{key}"'}
        return Api(KINDS[player], config["url"], headers | {"Accept": "application/json"}, transport=self.transport)

    async def libraries(self, player: str, api: Api) -> list[dict]:
        """The libraries that hold films or series."""
        if player == "plex":
            found = await api.call("GET", "/library/sections")
            rows = ((found or {}).get("MediaContainer") or {}).get("Directory") or []
            return [{"id": str(x["key"]), "kind": {"movie": "film", "show": "series"}.get(x.get("type"))} for x in rows]
        found = await api.call("GET", "/Library/VirtualFolders")
        # one without a type can hold both
        return [{"id": x["ItemId"], "kind": {"movies": "film", "tvshows": "series"}.get(x.get("CollectionType") or "", "both" if (x.get("CollectionType") or "mixed") == "mixed" else None)}
                for x in found or [] if x.get("ItemId")]

    async def save(self, player: str, config: dict) -> int:
        """Tries it first. Gives how many libraries with films or series there are."""
        old = self.saved().get(player, {})
        if not config["api_key"] and old.get("url") == config["url"]:           # never sent to another address
            config = config | {"api_key": old["api_key"]}
        api = self.api(player, config)
        try:
            count = sum(bool(x["kind"]) for x in await self.libraries(player, api))
        finally:
            await api.close()
        self.store.put("players", self.saved() | {player: config})
        return count

    def forget(self, player: str) -> None:
        self.store.put("players", {k: v for k, v in self.saved().items() if k != player})

    def ready(self, kind: str) -> None:
        """Something was filed. The signal goes out a little later."""
        if self.saved() and kind not in self.waiting:
            self.waiting[kind] = t = asyncio.create_task(self._later(kind))
            t.add_done_callback(lambda _: self.waiting.pop(kind, None))

    async def _later(self, kind: str) -> None:
        await asyncio.sleep(WAIT)
        self.waiting.pop(kind, None)            # what comes in from now on needs a signal of its own
        await self.tell(kind)

    async def tell(self, kind: str) -> None:
        for player, config in self.saved().items():
            api = self.api(player, config)
            try:
                mine = [x["id"] for x in await self.libraries(player, api) if x["kind"] in (kind, "both")]
                for id in mine:
                    if player == "plex":
                        (await api.client.get(f"/library/sections/{id}/refresh")).raise_for_status()
                    else:
                        await api.call("POST", f"/Items/{id}/Refresh", params={"Recursive": "true", "ImageRefreshMode": "Default", "MetadataRefreshMode": "Default"})
                note("player told", player=player, kind=kind, libraries=len(mine))
            except ConnectorError as e:
                note("player not told", player=player, kind=kind, error=str(e))
            except Exception as e:          # filing went well, and that is what counts
                note("player not told", player=player, kind=kind, error=repr(e))
            finally:
                await api.close()

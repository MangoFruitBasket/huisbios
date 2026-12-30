"""The IMDb, Metacritic and Rotten Tomatoes scores on the posters of the popular titles, from MDBList (mdblist.com).

Neither of the two gives its scores to an app like this itself. MDBList does, with a free key of your own that allows
1,000 questions a day, one per title. What it answers is kept for a day.
"""
from __future__ import annotations

import os
import time

import httpx

from .connectors import ConnectorError
from .diary import note
from .store import Store

MDBLIST = os.environ.get("MDBLIST_URL", "https://api.mdblist.com")
FRESH = 24 * 3600           # a film that just came out gets its scores, and a new number of votes, bit by bit
FORGET = 7 * 24 * 3600      # MDBList allows keeping them this long
KEY, KEPT = "mdblist", "scores"


class Scores:
    def __init__(self, store: Store):
        self.store = store
        self.web = httpx.AsyncClient(timeout=20, follow_redirects=True, headers={"user-agent": "Huisbios (home media server)"})

    @property
    def key(self) -> str:
        return self.store.get(KEY, {}).get("api_key", "")

    async def save_key(self, key: str) -> None:
        """Only a key that works is kept. An empty one takes the scores away."""
        if key:
            if await self.ask("/user", key) is None:
                raise ConnectorError("MDBList, where the scores come from, is not answering normally.")
            self.store.put(KEY, {"api_key": key})
        else:
            self.store.put(KEY, {})
            self.store.put(KEPT, {})

    async def ask(self, path: str, key: str) -> dict | None:
        try:
            r = await self.web.get(MDBLIST + path, params={"apikey": key})
        except httpx.HTTPError:
            raise ConnectorError("MDBList, where the scores come from, can't be reached.") from None
        if r.status_code == 404:
            return None
        if r.status_code in (401, 403):
            raise ConnectorError("MDBList doesn't accept this key. Copy it again from your MDBList account.")
        if r.status_code == 429:
            raise ConnectorError("MDBList has had all the questions your key allows for now.")
        try:
            body = r.json() if r.status_code < 400 else None
        except ValueError:
            body = None
        if not isinstance(body, dict):
            raise ConnectorError("MDBList, where the scores come from, is not answering normally.")
        return body

    @staticmethod
    def read(body: dict | None) -> dict:
        """IMDb is out of 10, Metacritic, and the critics (the Tomatometer) and audience of Rotten Tomatoes, out of 100. A title without one has nothing or a 0."""
        found = {}
        for x in (body or {}).get("ratings") or []:
            name = {"imdb": "imdb", "metacritic": "meta", "tomatoes": "rt", "popcorn": "audience", "tomatoesaudience": "audience"}.get(x.get("source")) if isinstance(x, dict) else None
            value = x.get("value") if name else None
            if isinstance(value, (int, float)) and 0 < value <= (10 if name == "imdb" else 100):
                found[name] = round(value, 1) if name == "imdb" else round(value)
        return found

    def kept(self) -> dict:
        return self.store.get(KEPT, {})

    def of(self, ref: str, kept: dict | None = None) -> dict:
        x = (self.kept() if kept is None else kept).get(ref) or {}
        return {k: x[k] for k in ("imdb", "meta", "rt", "audience") if k in x}

    async def fill(self, refs: list[str]) -> None:
        """Asks for what isn't known yet, or is a day old. When MDBList stops answering, what came in before it is kept."""
        key, now = self.key, time.time()
        if not key:
            return
        kept = {ref: x for ref, x in self.kept().items() if x["at"] > now - FORGET}
        todo = [ref for ref in dict.fromkeys(refs) if kept.get(ref, {}).get("at", 0) <= now - FRESH]
        if not todo:
            return
        done = found = 0
        try:
            for ref in todo:
                source, number = ref.split(":")
                body = await self.ask(f"/{source}/{'movie' if source == 'tmdb' else 'show'}/{number}/", key)
                kept[ref] = {"at": now} | self.read(body)
                done, found = done + 1, found + bool(self.read(body))
        finally:
            if self.key == key:         # not when the key was taken away in the meantime
                self.store.put(KEPT, kept)
            note("scores asked", asked=done, of=len(todo), with_a_score=found)

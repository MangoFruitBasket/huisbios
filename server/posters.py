"""Posters on your own server, so the library also shows them when the site they come from is down."""
from __future__ import annotations

import asyncio
import hashlib
import re
from pathlib import Path

import httpx

NAME = re.compile(r"^(film|series)-\d{1,10}-[0-9a-f]{8}\.img$")
MOST = 5 * 1024 * 1024
KINDS = {b"\xff\xd8\xff": "image/jpeg", b"\x89PNG": "image/png", b"RIFF": "image/webp"}


def kind_of(data: bytes) -> str | None:
    return next((k for start, k in KINDS.items() if data.startswith(start)), None)


class Posters:
    def __init__(self, folder: Path):
        self.folder = folder
        self.web = httpx.AsyncClient(timeout=30, follow_redirects=True)

    @staticmethod
    def name(kind: str, number: int, source: str) -> str:
        return f"{kind}-{number}-{hashlib.sha256(source.encode()).hexdigest()[:8]}.img"

    def names(self) -> set[str]:
        return {p.name for p in self.folder.iterdir()} if self.folder.is_dir() else set()

    def link(self, kind: str, number: int, source: str | None, there: set[str]) -> str | None:
        """Our own copy when there is one, and otherwise where it comes from. There is names()."""
        name = source and self.name(kind, number, source)
        return f"/posters/{name}" if name in there else source

    def read(self, name: str) -> tuple[bytes, str] | None:
        if not NAME.fullmatch(name):
            return None
        try:
            data = (self.folder / name).read_bytes()
        except OSError:
            return None
        return data, kind_of(data) or "application/octet-stream"

    async def keep(self, kind: str, number: int, source: str | None) -> bool:
        """Fetches it once. Says no when that didn't work; the link to the site stays in use then."""
        if not source or not source.startswith(("https://", "http://127.0.0.1")):
            return False
        target = self.folder / self.name(kind, number, source)
        if target.exists():
            return True
        try:
            r = await self.web.get(source)
        except httpx.HTTPError:
            return False
        if r.status_code != 200 or len(r.content) > MOST or not kind_of(r.content):
            return False

        def write():
            self.folder.mkdir(exist_ok=True)
            temp = target.with_suffix(".new")
            temp.write_bytes(r.content)
            temp.replace(target)
            for p in self.folder.glob(f"{kind}-{number}-*.img"):        # an older one of the same title
                if p != target:
                    p.unlink(missing_ok=True)
        try:
            await asyncio.to_thread(write)
        except OSError:
            return False
        return True

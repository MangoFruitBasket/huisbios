"""Copying to another disk, and clearing what was left behind."""
from __future__ import annotations

import shutil
import time
from collections.abc import Callable
from pathlib import Path

CHUNK = 8 * 1024 * 1024         # large pieces: on an Unraid share every small one is a trip of its own


def copy(source: Path, target: Path, progress: Callable[[int], None] = lambda n: None) -> None:
    buffer = memoryview(bytearray(CHUNK))
    with source.open("rb", buffering=0) as a, target.open("wb", buffering=0) as b:
        while n := a.readinto(buffer):
            at = 0
            while at < n:
                at += b.write(buffer[at:n])
            progress(n)


# server/torrent/agent.py has its own copy of these two, because it uses nothing else of the app
def untouched(path: Path, seconds: float = 86400) -> bool:
    try:
        return all(time.time() - max(s.st_mtime, s.st_ctime) > seconds for s in (p.lstat() for p in (path, *path.rglob("*"))))
    except OSError:
        return False


def clear(paths: list[Path]) -> list[dict]:
    gone = []
    for p in paths:
        size = sum(x.lstat().st_size for x in (p, *p.rglob("*")) if x.is_file())
        shutil.rmtree(p, ignore_errors=True) if p.is_dir() else p.unlink(missing_ok=True)
        if not p.exists():
            gone.append({"name": p.name, "size": size})
    return gone

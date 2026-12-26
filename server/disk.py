"""Copying to another disk."""
from __future__ import annotations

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

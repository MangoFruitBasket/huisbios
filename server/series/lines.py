"""The lines of a subtitle with their times, out of a video or a file beside it. Only reads.

In a Matroska video the lines are spread over the whole file, so this passes all of it: the film itself is
skipped, but a big file on a hard disk still takes a while.
"""
from __future__ import annotations

import os
import re
import zlib
from pathlib import Path

from . import tracks
from .tracks import CLUSTER, Unreadable, _content, _elements, _entries, find_tracks

TIME = r"(?:(\d+):)?(\d\d?):(\d\d)[.,](\d{1,3})"
ARROW = re.compile(TIME + r"\s*-->\s*" + TIME)
DIALOGUE = re.compile(r"^Dialogue:[^,]*,\s*" + TIME + r"\s*,\s*" + TIME, re.M)
MOST = 5_000_000            # bytes of one subtitle file
WITH_TEXT = {".srt", ".vtt", ".ass", ".ssa"}


def of_file(path: Path) -> list[tuple[float, float]]:
    try:
        with path.open("rb") as f:
            data = f.read(MOST)
    except OSError:
        raise Unreadable from None
    text = data.decode("utf-16" if data[:2] in (b"\xff\xfe", b"\xfe\xff") else "latin-1", "replace")      # only the times matter here
    seconds = lambda h, m, s, part: int(h or 0) * 3600 + int(m) * 60 + int(s) + int(part) / 10 ** len(part)
    found = [(seconds(*m.groups()[:4]), seconds(*m.groups()[4:])) for m in (DIALOGUE if path.suffix.lower() in (".ass", ".ssa") else ARROW).finditer(text)]
    return sorted((a, b) for a, b in found if b > a)


def of_video(video: Path, numbers: set[int]) -> dict[int, list[tuple[float, float]]]:
    """The lines of several tracks at once, because the way through the file is what takes time."""
    out: dict[int, list] = {n: [] for n in numbers}
    try:
        with video.open("rb") as f:
            (base, end), _, _ = find_tracks(f, os.fstat(f.fileno()).st_size)
            f.seek(base)
            scale = 1_000_000           # nanoseconds in one tick
            for id, start, size in _elements(f, end, 10_000_000):
                if id == 0x1549A966:
                    scale = next((int.from_bytes(_content(f, n)) for k, _, n in _elements(f, start + size) if k == 0x2AD7B1), scale)
                if id != CLUSTER:
                    continue
                if size < 0:
                    raise Unreadable        # a recording that was never finished
                now = 0
                for k, at, n in _elements(f, start + size, 10_000_000):
                    if k == 0xE7:
                        now = int.from_bytes(_content(f, n))
                    elif k == 0xA0:         # a line always has a length, and only a group can say that
                        block, long = b"", None
                        for kk, _, m in _elements(f, at + n):
                            if kk == 0xA1:
                                block = f.read(min(m, 12))
                            elif kk == 0x9B:
                                long = int.from_bytes(_content(f, m))
                        number, skip = (block[0] & 0x7F, 1) if block and block[0] & 0x80 else (int.from_bytes(block[:2]) & 0x3FFF, 2)
                        if number in out and long:
                            a = now + int.from_bytes(block[skip:skip + 2], signed=True)
                            out[number].append((a * scale / 1e9, (a + long) * scale / 1e9))
    except OSError:
        raise Unreadable from None
    return {n: sorted(x) for n, x in out.items()}


def pair(video: Path, first: str = "nl", second: str = "en") -> list[tuple[str, list[tuple[float, float]]]]:
    """The full subtitle in each of two languages, and where it came from. An empty list for one that isn't there as text."""
    inside = []
    if video.suffix.lower() in tracks.MATROSKA:
        try:
            with video.open("rb") as f:
                inside = [(n, t) for n, t, _ in _entries(f, *find_tracks(f, os.fstat(f.fileno()).st_size)[1:])]
        except (OSError, Unreadable):
            pass                # the files beside it can still be enough
    chosen = []
    for language in (first, second):
        fits = lambda t: t["language"].split("-")[0] == language and not t["forced"] and not t["image"]
        options = [(t["hi"], 0, n) for n, t in inside if fits(t)] + [(t["hi"], 1, video.parent / t["file"]) for t in tracks.separate(video) if fits(t) and Path(t["file"]).suffix.lower() in WITH_TEXT]
        chosen.append(min(options, key=lambda x: x[:2], default=None))
    numbers = {c[2] for c in chosen if c and not c[1]}
    read = of_video(video, numbers) if numbers and all(chosen) else {}
    return [("", []) if not c else (c[2].name, of_file(c[2])) if c[1] else ("built in", read.get(c[2], [])) for c in chosen]

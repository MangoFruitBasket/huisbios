"""The lines of a subtitle with their times, out of a video or a file beside it. Only reads.

In a Matroska video the lines are spread over the whole file, so this passes all of it: the film itself is
skipped, but a big file on a hard disk still takes a while.
"""
from __future__ import annotations

import io
import os
import re
import zlib
from pathlib import Path

from . import tracks
from .tracks import CLUSTER, Unreadable, _content, _elements, _entries, find_tracks

TIME = r"(?:(\d+):)?(\d\d?):(\d\d)[.,](\d{1,3})"
ARROW = re.compile(TIME + r"[ \t]*-->[ \t]*" + TIME + r"[^\n]*\n(.*?)(?=\n[ \t]*\n|\Z)", re.S)
DIALOGUE = re.compile(r"^Dialogue:[^,]*,\s*" + TIME + r"\s*,\s*" + TIME + r"\s*,(.*)$", re.M)
MOST = 5_000_000            # bytes of one subtitle file
WITH_TEXT = {".srt", ".vtt", ".ass", ".ssa"}
Said = list[tuple[float, float, str]]       # start, end and the words


def of_text(text: str) -> Said:
    """The lines in the text of an srt, vtt or ass file."""
    text = re.sub(r"\r\n?", "\n", text)
    seconds = lambda h, m, s, part: int(h or 0) * 3600 + int(m) * 60 + int(s) + int(part) / 10 ** len(part)
    if found := [m.groups() for m in DIALOGUE.finditer(text)]:
        found = [(*g[:8], (g[8].split(",", 6) + [""] * 7)[6]) for g in found]        # style, name, three margins and an effect come first
    else:
        found = [m.groups() for m in ARROW.finditer(text)]
    lines = [(seconds(*g[:4]), seconds(*g[4:8]), g[8].strip()) for g in found]
    return sorted(x for x in lines if x[1] > x[0])


def of_file(path: Path) -> Said:
    try:
        with path.open("rb") as f:
            data = f.read(MOST)
    except OSError:
        raise Unreadable from None
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return of_text(data.decode("utf-16", "replace"))
    try:
        return of_text(data.decode("utf-8-sig"))
    except UnicodeDecodeError:
        return of_text(data.decode("cp1252", "replace"))


def _unpack(packing: bytes):
    """How the text of a track is packed: not at all, with zlib, or with the same first bytes left out."""
    f, end = io.BytesIO(packing), len(packing)
    found = {}
    for id, start, size in _elements(f, end):
        if id == 0x6240:
            for k, at, n in _elements(f, start + size):
                if k == 0x5034:
                    found = {0x4254: b""} | {kk: f.read(min(m, 4096)) for kk, _, m in _elements(f, at + n)}
                elif k == 0x5035:
                    raise Unreadable            # encrypted
    if not found:
        return lambda data: data
    how = int.from_bytes(found[0x4254])
    if how == 3:
        return lambda data: found.get(0x4255, b"") + data
    if how:
        raise Unreadable

    def zlibbed(data):
        try:
            return zlib.decompressobj().decompress(data, 100_000)
        except zlib.error:
            return b""
    return zlibbed


def of_video(video: Path, numbers: set[int]) -> dict[int, Said]:
    """The lines of several tracks at once, because the way through the file is what takes time."""
    out: dict[int, list] = {n: [] for n in numbers}
    try:
        with video.open("rb") as f:
            (base, end), *place = find_tracks(f, os.fstat(f.fileno()).st_size)
            known = {n: (_unpack(got.get(0x6D80, b"")), got.get(0x86, b"").startswith((b"S_TEXT/ASS", b"S_TEXT/SSA"))) for n, _, got in _entries(f, *place) if n in numbers}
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
                                if (block[0] & 0x7F if block and block[0] & 0x80 else int.from_bytes(block[:2]) & 0x3FFF) in known:
                                    block += f.read(min(m, 50_000) - len(block))
                            elif kk == 0x9B:
                                long = int.from_bytes(_content(f, m))
                        number, skip = (block[0] & 0x7F, 1) if block and block[0] & 0x80 else (int.from_bytes(block[:2]) & 0x3FFF, 2)
                        if number in known and long:
                            a = now + int.from_bytes(block[skip:skip + 2], signed=True)
                            unpack, ass = known[number]
                            said = unpack(block[skip + 3:]).decode("utf-8", "replace")
                            if ass:
                                said = (said.split(",", 8) + [""] * 9)[8]
                            out[number].append((a * scale / 1e9, (a + long) * scale / 1e9, said.strip("\0 \r\n")))
    except OSError:
        raise Unreadable from None
    return {n: sorted(x) for n, x in out.items()}


def pair(video: Path, first: str = "nl", second: str = "en") -> list[tuple[str, Said]]:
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

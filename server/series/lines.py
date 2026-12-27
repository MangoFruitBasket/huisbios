"""The lines of a subtitle with their times, out of a video or a file beside it. Only reads.

In a Matroska video the lines are spread over the whole file, so this passes all of it: the film itself is
skipped, but a big file on a hard disk still takes a while. An MP4 has a list of where each line is.
"""
from __future__ import annotations

import io
import os
import re
import zlib
from pathlib import Path

from . import tracks
from .tracks import CLUSTER, Unreadable, _boxes, _content, _elements, _entries, find_tracks, inside, mp4_tracks, read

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
    return of_bytes(data)


def of_bytes(data: bytes) -> Said:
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
    if video.suffix.lower() in tracks.MP4:
        return _of_mp4(video, numbers)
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


def _of_mp4(video: Path, numbers: set[int]) -> dict[int, Said]:
    try:
        with video.open("rb") as f:
            moov, found = mp4_tracks(f, os.fstat(f.fileno()).st_size)
            ticks = _ticks(read(f, inside(f, *moov, b"mvhd")))
            return {n: _samples(f, trak, ticks) for n, _, trak in found if n in numbers}
    except (OSError, IndexError, ValueError):
        raise Unreadable from None


def _ticks(head: bytes) -> int:
    """How many there are in a second. In the header of the video and in the one of a track."""
    return int.from_bytes(head[20:24] if head[:1] == b"\1" else head[12:16]) or 1000


def _samples(f, trak: tuple[int, int], film_ticks: int) -> Said:
    """Each line is a sample. Lists tell how long each one lasts, how large it is and in which chunk it is, and where the chunks are."""
    table = inside(f, *trak, b"mdia", b"minf", b"stbl")
    if not table:
        raise Unreadable

    def rows(name: bytes, width: int, skip: int = 8) -> list[tuple[int, ...]]:
        data = read(f, inside(f, *table, name), MOST)[skip:]
        return [tuple(int.from_bytes(data[i + k:i + k + 4]) for k in range(0, width, 4)) for i in range(0, len(data) - width + 1, width)]
    codec, ticks = read(f, inside(f, *table, b"stsd"))[12:16], _ticks(read(f, inside(f, *trak, b"mdia", b"mdhd")))
    sized = read(f, inside(f, *table, b"stsz"), 12)
    same, count = int.from_bytes(sized[4:8]), min(int.from_bytes(sized[8:12]), 100_000)
    sizes = [same] * count if same else [x[0] for x in rows(b"stsz", 4, 12)][:count]
    chunks = [x[0] for x in rows(b"stco", 4)] or [a << 32 | b for a, b in rows(b"co64", 8)]
    lasts = [n for many, n in rows(b"stts", 8) for _ in range(min(many, count))][:count]
    # a track can start later than the film
    late, edit = 0.0, read(f, inside(f, *trak, b"edts", b"elst"), 4000)
    wide = 8 if edit[:1] == b"\1" else 4
    for i in range(8, len(edit) - 2 * wide - 3, 2 * wide + 4):
        long, start = int.from_bytes(edit[i:i + wide]), int.from_bytes(edit[i + wide:i + 2 * wide], signed=True)
        if start >= 0:
            late -= start / ticks
            break
        late += long / film_ticks
    runs, out, i, now = rows(b"stsc", 12), [], 0, 0
    for n, place in enumerate(chunks, 1):
        while len(runs) > 1 and runs[1][0] <= n:
            runs.pop(0)
        for _ in range(runs[0][1] if runs else 0):
            if i >= min(len(sizes), len(lasts)):
                break
            f.seek(place)
            said = _said(f, place, sizes[i], codec)
            if said:
                out.append((max(0, now / ticks + late), (now + lasts[i]) / ticks + late, said))
            place, now, i = place + sizes[i], now + lasts[i], i + 1
    return [x for x in out if x[1] > x[0]]


def _said(f, place: int, size: int, codec: bytes) -> str:
    if codec == b"wvtt":
        found = [read(f, x, 50_000) for name, *cue in _boxes(f, place, place + size) if name == b"vttc" and (x := inside(f, *cue, b"payl"))]
        return "\n".join(x.decode("utf-8", "replace") for x in found).strip()
    if codec not in (b"tx3g", b"text"):
        return ""
    data = f.read(min(size, 50_000))
    text = data[2:2 + int.from_bytes(data[:2])]           # behind it is how it looks
    return text.decode("utf-16" if text[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8", "replace").strip("\0 \r\n")


def in_video(video: Path) -> list[tuple[int, dict]]:
    """Number and description of each subtitle inside a video. An empty list when there are none, or when they can't be read."""
    kind = video.suffix.lower()
    try:
        with video.open("rb") as f:
            size = os.fstat(f.fileno()).st_size
            return [(n, t) for n, t, _ in (_entries(f, *find_tracks(f, size)[1:]) if kind in tracks.MATROSKA else mp4_tracks(f, size)[1] if kind in tracks.MP4 else [])]
    except (OSError, Unreadable):
        return []


def to_srt(said: Said) -> str:
    def clock(t: float) -> str:
        ms = max(0, round(t * 1000))
        return f"{ms // 3600000:02}:{ms // 60000 % 60:02}:{ms // 1000 % 60:02},{ms % 1000:03}"
    # an ass subtitle has its own signs for a new line and for how it looks
    words = lambda x: re.sub(r"\n\s*\n", "\n", re.sub(r"\{\\[^}]*\}", "", x).replace("\\N", "\n").replace("\\n", "\n").replace("\\h", " ")).strip()
    return "".join(f"{i}\n{clock(a)} --> {clock(b)}\n{words(x)}\n\n" for i, (a, b, x) in enumerate((x for x in said if x[1] > 0 and words(x[2])), 1))


def for_timing(video: Path, least: int = 20, skip: frozenset[int] = frozenset()) -> tuple[str, Said]:
    """A full subtitle with text that runs along with this video, to time another one with: English when there is one,
    and otherwise whatever is built in. Gives its language and lines, or nothing. Skips the built-in ones at these places."""
    full = lambda t: not t["forced"] and not t["image"]
    found = [(not t["language"].startswith("en"), t["hi"], 0, i, n, t["language"]) for i, (n, t) in enumerate(in_video(video)) if full(t) and i not in skip]
    found += [(False, t["hi"], 1, i, video.parent / t["file"], t["language"]) for i, t in enumerate(tracks.separate(video)) if full(t) and t["language"].startswith("en") and Path(t["file"]).suffix.lower() in WITH_TEXT]
    found.sort(key=lambda x: x[:4])
    numbers = {x[4] for x in found[:4] if not x[2]}
    read_ = {}
    for other, _, beside, _, at, language in found[:4]:
        if not beside and not read_:
            read_ = of_video(video, numbers)
        said = of_file(at) if beside else read_.get(at, [])
        if len(said) >= least:
            return language, said
    return "", []


def pair(video: Path, first: str = "nl", second: str = "en") -> list[tuple[str, Said]]:
    """The full subtitle in each of two languages, and where it came from. An empty list for one that isn't there as text."""
    built_in, chosen = in_video(video), []
    for language in (first, second):
        fits = lambda t: t["language"].split("-")[0] == language and not t["forced"] and not t["image"]
        options = [(t["hi"], 0, n) for n, t in built_in if fits(t)] + [(t["hi"], 1, video.parent / t["file"]) for t in tracks.separate(video) if fits(t) and Path(t["file"]).suffix.lower() in WITH_TEXT]
        chosen.append(min(options, key=lambda x: x[:2], default=None))
    numbers = {c[2] for c in chosen if c and not c[1]}
    read = of_video(video, numbers) if numbers and all(chosen) else {}
    return [("", []) if not c else (c[2].name, of_file(c[2])) if c[1] else ("built in", read.get(c[2], [])) for c in chosen]

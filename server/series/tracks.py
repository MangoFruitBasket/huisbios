"""Which subtitles an episode has: built into the video, and as separate files beside it.

Only reads, and of a video only the list of tracks: a few kilobytes, also when the file is many gigabytes.
Text that is part of the picture itself is no track, so nothing can be said about that.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

from . import files

MATROSKA, MP4 = {".mkv", ".webm"}, {".mp4", ".m4v", ".mov"}
MOST = 20_000               # parts of a file to look at, before it counts as broken

# the codes in files are of two or three letters, and some languages have two of three
CODES = {long: short for short, longs in {
    "nl": "nld dut", "en": "eng", "de": "deu ger", "fr": "fra fre", "es": "spa", "it": "ita", "pt": "por", "ja": "jpn", "ko": "kor", "zh": "zho chi", "da": "dan", "sv": "swe", "no": "nor", "nb": "nob", "nn": "nno",
    "fi": "fin", "pl": "pol", "tr": "tur", "ru": "rus", "ar": "ara", "cs": "ces cze", "sk": "slk slo", "hu": "hun", "ro": "ron rum", "el": "ell gre", "he": "heb", "hi": "hin", "id": "ind", "ms": "msa may", "th": "tha",
    "vi": "vie", "uk": "ukr", "bg": "bul", "hr": "hrv", "sr": "srp", "sl": "slv", "et": "est", "lv": "lav", "lt": "lit", "is": "isl ice", "ca": "cat", "eu": "eus baq", "gl": "glg", "ta": "tam", "te": "tel", "ml": "mal",
    "kn": "kan", "fa": "fas per", "bn": "ben", "mk": "mkd mac", "sq": "sqi alb"}.items() for long in longs.split()}
WORDS = {"dutch": "nl", "nederlands": "nl", "flemish": "nl", "vlaams": "nl", "english": "en", "engels": "en", "german": "de", "deutsch": "de", "french": "fr", "français": "fr", "francais": "fr", "spanish": "es", "español": "es",
         "italian": "it", "italiano": "it", "portuguese": "pt", "português": "pt", "japanese": "ja", "korean": "ko", "chinese": "zh", "danish": "da", "dansk": "da", "swedish": "sv", "svenska": "sv", "norwegian": "no", "norsk": "no",
         "finnish": "fi", "suomi": "fi", "polish": "pl", "polski": "pl", "turkish": "tr", "russian": "ru", "arabic": "ar",
         "greek": "el", "czech": "cs", "slovak": "sk", "hungarian": "hu", "romanian": "ro", "hebrew": "he", "hindi": "hi", "indonesian": "id", "malay": "ms", "thai": "th", "vietnamese": "vi", "ukrainian": "uk", "bulgarian": "bg",
         "croatian": "hr", "serbian": "sr", "slovenian": "sl", "estonian": "et", "latvian": "lv", "lithuanian": "lt", "icelandic": "is", "catalan": "ca", "basque": "eu", "galician": "gl", "tamil": "ta", "telugu": "te",
         "malayalam": "ml", "kannada": "kn", "persian": "fa", "farsi": "fa", "bengali": "bn", "macedonian": "mk", "albanian": "sq"}
FORCED = re.compile(r"\bforced\b", re.I)
HEARING = re.compile(r"\b(sdh|cc|hearing[ -]impaired|hard of hearing|slechthorenden)\b", re.I)


class Unreadable(Exception):
    """The file is broken, or not what its name says."""


def code(text: str) -> str:
    """nl for nl, nld and dut, pt-BR for pt-br, and nothing when it says nothing."""
    first, _, rest = text.strip().replace("_", "-").partition("-")
    first = CODES.get(first.lower(), first.lower())
    if not re.fullmatch(r"[a-z]{2,3}", first) or first in ("und", "mis", "mul", "zxx"):
        return ""
    return f"{first}-{rest.upper() if len(rest) == 2 else rest.capitalize()}" if re.fullmatch(r"[A-Za-z]{2}|[A-Za-z]{4}|\d{3}", rest) else first


def track(language: str, name: str = "", forced: bool = False, hearing: bool = False, image: bool = False) -> dict:
    """What the app shows of one subtitle. The name often tells what the maker forgot to fill in."""
    language = code(language) or next((WORDS[w] for w in re.findall(r"\w+", name.lower()) if w in WORDS), "")
    return {"language": language, "name": name[:100], "forced": forced or bool(FORCED.search(name)), "hi": hearing or bool(HEARING.search(name)), "image": image}


# ---- Matroska: elements of an id, a length and the content, inside each other
SEGMENT, CLUSTER, TRACKS, SEEK_HEAD, SEEK, ENTRY = 0x18538067, 0x1F43B675, 0x1654AE6B, 0x114D9B74, 0x4DBB, 0xAE


def _number(f, keep: bool) -> int | None:
    """A number that says its own length. Nothing at the end of the file, and -1 for a length that wasn't known yet."""
    if not (first := f.read(1)):
        return None
    size = 9 - first[0].bit_length()
    if size > 8:
        raise Unreadable
    rest = f.read(size - 1)
    if len(rest) < size - 1:
        raise Unreadable
    value = int.from_bytes(first + rest)
    if keep:
        return value
    value &= (1 << 7 * size) - 1
    return -1 if value == (1 << 7 * size) - 1 else value


def _elements(f, end: int, most: int = MOST):
    """Id, place and length of everything up to the end. The caller may read in between."""
    for _ in range(most):
        if f.tell() >= end or (id := _number(f, True)) is None or (size := _number(f, False)) is None:
            return
        start = f.tell()
        yield id, start, size
        if size < 0:
            return
        f.seek(start + size)
    raise Unreadable


def _content(f, size: int) -> bytes:
    if not 0 <= size <= 4096:
        raise Unreadable
    return f.read(size)


def matroska(f, length: int) -> list[dict]:
    return [t for _, t, _ in _entries(f, *find_tracks(f, length)[1:])]


def find_tracks(f, length: int) -> tuple[tuple[int, int], int, int]:
    """Where the segment, which is all of the content, and its list of tracks start and end."""
    if f.read(4) != b"\x1a\x45\xdf\xa3":
        raise Unreadable
    f.seek(0)
    segment = next((x for x in _elements(f, length) if x[0] == SEGMENT), None)
    if not segment:
        raise Unreadable
    _, base, size = segment
    end = length if size < 0 else min(length, base + size)
    f.seek(base)
    later = None
    for id, start, size in _elements(f, end):
        if id == TRACKS:
            return (base, end), start, start + size
        if id == SEEK_HEAD:
            for kind, at, n in _elements(f, start + size):
                if kind != SEEK:
                    continue
                f.seek(at)
                seek = {k: int.from_bytes(_content(f, m)) for k, _, m in _elements(f, at + n) if k in (0x53AB, 0x53AC)}
                if seek.get(0x53AB) == TRACKS:
                    later = base + seek.get(0x53AC, 0)
        if id == CLUSTER:           # the film itself starts here: the list is behind it, or nowhere
            break
    if later is None or later >= length:
        raise Unreadable
    f.seek(later)
    id, start, size = next(_elements(f, length), (0, 0, 0))
    if id != TRACKS:
        raise Unreadable
    return (base, end), start, start + size


def _entries(f, start: int, end: int) -> list[tuple[int, dict, dict]]:
    """Number, description and raw values of each subtitle."""
    f.seek(start)
    out = []
    for id, start, size in _elements(f, end):
        if id != ENTRY:
            continue
        f.seek(start)
        # number, kind, codec, compression, name, two ways to write the language, forced and for the hard of hearing
        got = {k: _content(f, n) for k, _, n in _elements(f, start + size) if k in (0xD7, 0x83, 0x86, 0x6D80, 0x536E, 0x22B59C, 0x22B59D, 0x55AA, 0x55AB)}
        if int.from_bytes(got.get(0x83, b"")) != 0x11:
            continue
        text = {k: v.rstrip(b"\0").decode("utf-8", "replace") for k, v in got.items()}
        # without a language it is English: that is the rule of the format
        out.append((int.from_bytes(got.get(0xD7, b"")), track(text.get(0x22B59D) or text.get(0x22B59C, "eng"), text.get(0x536E, ""), any(got.get(0x55AA, b"")), any(got.get(0x55AB, b"")), not text.get(0x86, "").startswith("S_TEXT")), got))
    return out


# ---- MP4: boxes of a length, a name and the content, inside each other
def _boxes(f, start: int, end: int):
    for _ in range(MOST):
        if start + 8 > end:
            return
        f.seek(start)
        head = f.read(16)
        if len(head) < 8:
            return
        size, skip = int.from_bytes(head[:4]), 8
        if size == 1:
            size, skip = int.from_bytes(head[8:16]), 16
        elif not size:
            size = end - start
        if size < skip:
            raise Unreadable
        yield head[4:8], start + skip, min(end, start + size)
        start += size
    raise Unreadable


def inside(f, start: int, end: int, *path: bytes) -> tuple[int, int] | None:
    """Where the content of a box starts and ends, going down by these names."""
    for want in path:
        hit = next(((a, b) for name, a, b in _boxes(f, start, end) if name == want), None)
        if not hit:
            return None
        start, end = hit
    return start, end


def read(f, place: tuple[int, int] | None, most: int = 200) -> bytes:
    if not place:
        return b""
    f.seek(place[0])
    return f.read(min(most, place[1] - place[0]))


def mp4(f, length: int) -> list[dict]:
    return [t for _, t, _ in mp4_tracks(f, length)[1]]


def mp4_tracks(f, length: int) -> tuple[tuple[int, int], list[tuple[int, dict, tuple[int, int]]]]:
    """Where the description of the video is, and of each subtitle its number, what it is and where its own description is."""
    top = {}
    for name, start, end in _boxes(f, 0, length):
        top.setdefault(name, (start, end))
        if name == b"moov":
            break
    if b"moov" not in top:
        raise Unreadable
    found, chapters = [], set()
    for name, *trak in _boxes(f, *top[b"moov"]):
        if name != b"trak":
            continue
        chap = read(f, inside(f, *trak, b"tref", b"chap"))
        chapters |= {chap[i:i + 4] for i in range(0, len(chap), 4)}
        kind = read(f, inside(f, *trak, b"mdia", b"hdlr"))[8:12]
        if kind not in (b"sbtl", b"subt", b"text", b"subp", b"clcp"):
            continue
        head, info, entry = read(f, inside(f, *trak, b"tkhd")), read(f, inside(f, *trak, b"mdia", b"mdhd")), read(f, inside(f, *trak, b"mdia", b"minf", b"stbl", b"stsd"))
        at = 32 if info[:1] == b"\1" else 20
        packed = int.from_bytes(info[at:at + 2])
        language = read(f, inside(f, *trak, b"mdia", b"elng"))[4:].rstrip(b"\0").decode("ascii", "replace") or "".join(chr((packed >> n & 31) + 96) for n in (10, 5, 0))
        title = read(f, inside(f, *trak, b"udta", b"name")).rstrip(b"\0").decode("utf-8", "replace")
        codec = entry[12:16]
        forced = codec == b"tx3g" and bool(int.from_bytes(entry[24:28]) & 0x80000000)
        found.append((head[20:24] if head[:1] == b"\1" else head[12:16], track(language, title, forced, image=kind == b"subp" or codec == b"mp4s"), tuple(trak)))
    # the names of chapters are a track of text too
    return top[b"moov"], [(int.from_bytes(id), t, trak) for id, t, trak in found if id not in chapters]


# ---- together
def built_in(video: Path) -> list[dict] | None:
    """The subtitles inside a video. None when that can't be read, which is something else than no subtitles."""
    kind = video.suffix.lower()
    if kind not in MATROSKA | MP4:
        return None
    try:
        with video.open("rb") as f:
            return (matroska if kind in MATROSKA else mp4)(f, os.fstat(f.fileno()).st_size)
    except (OSError, Unreadable):
        return None


def separate(video: Path) -> list[dict]:
    """The subtitle files beside a video. Their name tells the language: Series - S01E01.nl.forced.srt"""
    found = sorted(files.beside(video))
    out = []
    for p in found:
        if p.suffix.lower() == ".sub" and p.with_suffix(".idx") in found:
            continue                # two files that are one subtitle
        said = [x for x in re.split(r"[.\s]+", p.stem[len(video.stem):]) if x]
        language, rest = "", []
        for x in said:
            low = x.lower()
            known = WORDS.get(low) or (code(x) if re.split("[-_]", low)[0] in KNOWN else "")
            if not language and known:
                language = known
            else:
                rest.append("SDH" if low == "hi" else x)        # after a language this is no Hindi
        out.append(track(language, " ".join(rest), image=p.suffix.lower() in (".idx", ".sup")) | {"file": p.name})
    return out


KNOWN = {*CODES, *CODES.values()}


def look(video: Path) -> dict:
    return {"built_in": built_in(video), "separate": separate(video)}

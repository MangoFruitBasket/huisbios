"""Subtitles in a folder of their own in a download, like Subs/2_English.srt.

Their names often say little, so each is only taken when it is certain which video it belongs to.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

from . import files, names, tracks

FOLDER = re.compile(r"(?:subs?|subtitles?)", re.I)
BARE = re.compile(r"(?:e|ep|episode)[-_. ]?(\d{1,3})(?![0-9a-z])", re.I)        # E02, without a season
SPLIT = re.compile(r"[\s._,;+&()\[\]{}]+")
FORCED, HEARING = {"forced"}, {"sdh", "cc"}
NOISE = re.compile(r"\d+|track\d*|full|default|subs?|subtitles?|utf-?8", re.I)      # says nothing about the language


def from_folders(source: Path, found: list[Path], wanted: dict[Path, list[str]], release: str) -> dict[Path, list[tuple[Path, str]]]:
    """For each wanted video its subtitles, with what goes behind the name of the video: nl, or en.sdh.
    Found are all videos of the download, and with each wanted one come the titles of its series and episodes."""
    out: dict[Path, list[tuple[Path, str]]] = {}
    if not source.is_dir():         # a single file: what is around it belongs to other downloads
        return out
    whole = names.parse(release)
    said = {v: names.parse_path(str(v)) for v in found}
    if len(found) == 1 and not _tells(said[found[0]]):
        said[found[0]] = whole
    for at, folders, inside in os.walk(source):         # doesn't follow links
        folders[:] = [f for f in folders if not f.startswith(".")]
        parts = Path(at).relative_to(source).parts
        n = next((i for i, x in enumerate(parts) if FOLDER.fullmatch(x)), None)
        if n is None:
            continue
        home = source.joinpath(*parts[:n])
        around = [v for v in found if v.is_relative_to(home)]
        # in a season with only one video, the subtitles can be those of the episodes that are missing
        alone = len(around) == 1 and not (home == source and whole and whole.full_season)
        for name in inside:
            p = Path(at, name)
            if name.startswith(".") or p.suffix.lower() not in files.SUBS or p.is_symlink() or not p.is_file() or not p.stat().st_size:
                continue
            video = _owner([p.stem, *reversed(parts[n + 1:])], around, said, alone)
            if video in wanted:
                out.setdefault(video, []).append((p, _tag(p.stem, parts[n + 1:], video, wanted[video])))
    for subs in out.values():       # 2_English before 10_English
        subs.sort(key=lambda x: [(not t.isdigit(), int(t) if t.isdigit() else 0, t) for t in re.split(r"(\d+)", str(x[0]).lower()) if t])
    return out


def _tells(p: names.Parsed | None) -> bool:
    return bool(p and not p.full_season and (p.episodes or p.absolute or p.air_date))


def _same(a: names.Parsed, b: names.Parsed | None) -> bool:
    if not _tells(b):
        return False
    if a.episodes and b.episodes:
        return (a.seasons, a.episodes) == (b.seasons, b.episodes)
    return bool(a.absolute and a.absolute == b.absolute or a.air_date and (a.air_date, a.daily_part) == (b.air_date, b.daily_part))


def _owner(called: list[str], videos: list[Path], said: dict[Path, names.Parsed | None], alone: bool) -> Path | None:
    """The one video that a subtitle belongs to, going by its own name and then by the folders around it."""
    for text in called:
        low = text.lower()
        fits = [v for v in videos if low == v.stem.lower() or low.startswith(v.stem.lower() + ".")]
        if fits:
            longest = max(len(v.stem) for v in fits)
            fits = [v for v in fits if len(v.stem) == longest]
        elif _tells(p := names.parse(text)):
            fits = [v for v in videos if _same(p, said[v])]
        elif m := BARE.match(text):
            fits = [v for v in videos if said[v] and said[v].episodes == [int(m[1])]]
        else:
            continue
        return fits[0] if len(fits) == 1 else None
    return videos[0] if alone else None


def _tag(stem: str, folders: tuple[str, ...], video: Path, titles: list[str]) -> str:
    language, forced, hearing = _read(stem, video, titles)
    for f in reversed(folders):     # Subs/Dutch/Show.S01E02.srt; in the name of a release it is what people speak
        if not f.lower().startswith(video.stem.lower()) and not _tells(names.parse(f)):
            more = _read(f, video, titles)
            language, forced, hearing = language or more[0], forced or more[1], hearing or more[2]
    return ".".join(x for x in (language.lower(), hearing and "sdh", forced and "forced") if x)


def _read(text: str, video: Path, titles: list[str]) -> tuple[str, bool, bool]:
    """Language, forced, and for the hard of hearing."""
    if text.lower().startswith(video.stem.lower()):
        text, loose = text[len(video.stem):], True
    else:
        loose = not _tells(names.parse(text))
    words = [w for w in SPLIT.split(text) if w]
    if not loose:
        # Show.S01E02.Dutch.1080p.en: only the end is about the subtitle, and that may still be the title of the episode
        known = {w.lower() for t in titles for w in SPLIT.split(t)}
        words = [w if w.lower() not in known else "-" for w in words]
        end = len(words)
        while end and _extra(words[end - 1]):
            end -= 1
        start = end - 1 if end and _language(words[end - 1]) else end
        while start and _extra(words[start - 1]):
            start -= 1
        words = words[start:]
    low = [w.lower() for w in words for w in (w, *w.split("-")[1:])]
    left = [w for w in words if not _extra(w)]
    whole = {x.split("-")[0]: x for w in left for y in w.lower().split("-") if (x := tracks.WORDS.get(y))}
    if len(whole) == 1:
        language = next(iter(whole.values()))
    else:                           # with two languages it isn't clear which one this is
        language = _language(left[-1]) if left and not whole else ""
    if not language and "hi" in low:
        return "hi", bool(FORCED & {*low}), False       # nothing else, so it is Hindi
    return language, bool(FORCED & {*low}), bool({*low} & {*HEARING, "hi"})


def _extra(word: str) -> bool:
    low = word.lower()
    return low in FORCED | HEARING | {"hi"} or bool(NOISE.fullmatch(low))


def _language(word: str) -> str:
    low = word.lower()
    return tracks.WORDS.get(low) or (tracks.code(low) if low.split("-")[0] in tracks.KNOWN else "")

"""Episode files: finding them, giving them their place, and replacing them.

Nothing is ever deleted outright. A file that is replaced or removed goes to the hidden
.huisbios-recycle folder of the series folder, and only leaves that after thirty days, or when the owner empties it.
"""
from __future__ import annotations

import contextlib
import filecmp
import os
import re
import shutil
import time
from pathlib import Path

from .. import disk
from ..diary import note, speed
from . import names

VIDEO = {".mkv", ".mp4", ".m4v", ".avi", ".ts", ".m2ts", ".wmv", ".mpg", ".mpeg", ".mov", ".webm", ".divx", ".ogm", ".flv", ".wtv"}
SUBS = {".srt", ".ass", ".ssa", ".sub", ".idx", ".vtt", ".sup"}
RECYCLE, KEEP_DAYS = ".huisbios-recycle", 30
FRESH = re.compile(r" - (S\d{2,}E\d{2}|\d{4}-\d\d-\d\d).*\.new$")        # see place()
SAMPLE = re.compile(r"(^|[-_. /])(sample|proof)([-_. /]|$)", re.I)


class ImportProblem(Exception):
    """Why a download was left where it is, in words for the owner."""


class Unusable(ImportProblem):
    """The download itself is no good: a fake, or the wrong thing. Another one is needed."""


def safe(text: str) -> str:
    """A name that every system accepts, close to how Sonarr writes them."""
    text = re.sub(r"\s*:\s+", " - ", text).replace(":", "-").replace("/", "+").replace("\\", "+")
    text = re.sub(r'[\x00-\x1f?*<>|"]', "", text)
    return re.sub(r"\s{2,}", " ", text).strip(" .") or "Untitled"


def cut(text: str, room: int) -> str:
    while len(text.encode()) > room:
        text = text[:-1]
    return text.rstrip(" .-")


def folder_name(series: dict) -> str:
    title = series["title"]
    return cut(safe(title if not series["year"] or str(series["year"]) in title else f"{title} ({series['year']})"), 200)


def file_name(series: dict, episodes: list[dict], quality: names.Quality) -> str:
    """Series - S01E02 - Title WEBDL-1080p, or with the date for daily series."""
    eps = sorted(episodes, key=lambda e: (e["season"], e["number"]))
    if series["kind"] == "daily" and len(eps) == 1 and eps[0]["date"] and eps[0]["season"]:
        code = eps[0]["date"]
    else:
        code = f"S{eps[0]['season']:02}E" + "-E".join(f"{e['number']:02}" for e in ([eps[0], eps[-1]] if len(eps) > 1 else eps))
        if series["kind"] == "anime" and eps[0]["absolute"]:
            code += " - " + "-".join(f"{e['absolute']:03}" for e in ([eps[0], eps[-1]] if len(eps) > 1 else eps) if e["absolute"])
    titles = list(dict.fromkeys(re.sub(r"\s*\(\d+\)$", "", e["title"]) for e in eps if e["title"]))
    extra = " Proper" if quality.version > 1 else ""
    tail = f" {quality.label}{extra}"
    middle = f"{cut(safe(series['title']), 90)} - {code}"
    title = cut(safe(" + ".join(titles[:3])), 235 - len((middle + tail).encode())) if titles else ""
    return middle + (f" - {title}" if title else "") + tail


def videos(folder: Path) -> list[Path]:
    """Real video files, without samples."""
    if folder.is_file():
        return [folder] if folder.suffix.lower() in VIDEO else []
    found = [p for p in folder.rglob("*") if p.suffix.lower() in VIDEO and p.is_file() and not p.is_symlink() and not any(x.startswith(".") for x in p.relative_to(folder).parts)]
    largest = max((p.stat().st_size for p in found), default=0)
    return sorted(p for p in found if not (SAMPLE.search(str(p.relative_to(folder))) and p.stat().st_size < largest / 5))


def season_dir(folder: Path, season: int) -> Path:
    """The folder that is already used for this season, or a new one in the same style."""
    here = [p for p in folder.iterdir() if p.is_dir() and not p.name.startswith(".")] if folder.exists() else []
    for p in here:
        if p.name.lower() in ("specials", "special") and season == 0 or names.season_folder(p.name) == season:
            return p
    if not season:
        return folder / "Specials"
    two = any(re.search(r"\b0\d$", p.name) for p in here)
    return folder / (f"Season {season:02}" if two else f"Season {season}")


def scan(folder: Path) -> list[tuple[Path, names.Parsed | None]]:
    return [(p, names.parse_path(str(p))) for p in videos(folder)] if folder.exists() else []


def describe(path: Path, root: Path, q: names.Quality, group: str | None, languages: list[str], release: str = "") -> dict:
    return {"path": str(path.relative_to(root)), "size": path.stat().st_size, "quality": q.name, "version": q.version, "real": q.real, "group": group or "",
            "languages": languages, "release": release, "added": time.time()}


def make_dirs(path: Path, root: Path) -> None:
    for p in [*reversed(path.relative_to(root).parents), path.relative_to(root)]:
        full = root / p
        if not full.exists():
            full.mkdir()
            full.chmod(0o775)


def recycle(path: Path, root: Path) -> None:
    """Moves a file, with its subtitles, out of the way."""
    bin_ = root / RECYCLE / time.strftime("%Y-%m-%d")
    # another video here may have the same subtitles, or a longer name that fits them better
    others = [p.stem for p in path.parent.iterdir() if p != path and p.suffix.lower() in VIDEO and len(p.stem) >= len(path.stem)]
    for p in [path, *(x for x in beside(path) if not any(x.stem == o or x.stem.startswith(o + ".") for o in others))]:
        to_bin(p, root, bin_)


def to_bin(p: Path, root: Path, bin_: Path | None = None) -> Path:
    """Moves only this file, and says where it is now."""
    target = (bin_ or root / RECYCLE / time.strftime("%Y-%m-%d")) / p.relative_to(root)
    make_dirs(target.parent, root)
    while target.exists():
        target = target.with_name("_" + target.name)
    p.rename(target)
    os.utime(target)
    return target


def beside(video: Path) -> list[Path]:
    """Subtitles that belong to a video: the same name, with perhaps a language behind it."""
    if not video.parent.exists():
        return []
    return [p for p in video.parent.iterdir() if p.suffix.lower() in SUBS and p.is_file() and (p.stem == video.stem or p.stem.startswith(video.stem + "."))]


def left_halfway(folder: Path, root: Path) -> list[str]:
    """What a crash during filing left in the folder of a series. Only call this while nothing is being filed."""
    found = []
    for p in sorted(folder.rglob("*")) if folder.is_dir() else []:
        if p.is_symlink() or not p.is_file():
            continue
        if p.name.startswith(".") and p.name.endswith(".partial"):
            recycle(p, root)
        elif p.suffix.lower() in VIDEO and FRESH.search(p.stem):
            final = p.with_name(p.stem.removesuffix(".new") + p.suffix)
            if final.exists():
                recycle(p, root)
            else:
                p.rename(final)         # complete, only its last step was missing
        else:
            continue
        found.append(p.name)
    return found


def in_bin(root: Path, days: int = KEEP_DAYS) -> list[dict]:
    """What is in the bin, newest first. Subtitles go with the video they belong to."""
    folder, there = root / RECYCLE, {}
    for p in folder.rglob("*"):
        with contextlib.suppress(FileNotFoundError):        # deleted in the meantime
            if p.is_symlink() or p.is_file():
                there[p] = p.lstat()
    heads: dict[Path, list[Path]] = {}
    for p in there:
        if p.suffix.lower() in VIDEO:
            heads.setdefault(p.parent, []).append(p)
    groups = {p: [p] for p in there if p.suffix.lower() not in SUBS}
    for p in there:
        if p not in groups:
            # with a longer name that fits as well, that is the one
            own = [v for v in heads.get(p.parent, []) if p.stem == v.stem or p.stem.startswith(v.stem + ".")]
            groups.setdefault(max(own, key=lambda v: (len(v.stem), v.name), default=p), []).append(p)
    rows = [{"path": str(head.relative_to(folder)), "size": sum(there[p].st_size for p in parts), "since": there[head].st_mtime, "until": there[head].st_mtime + days * 86400,
             "subtitles": len(parts) - 1, "parts": parts} for head, parts in groups.items()]
    return sorted(rows, key=lambda x: (-x["since"], x["path"]))


def delete_from_bin(root: Path, paths: list[str]) -> tuple[list[dict], str]:
    """Deletes these rows of in_bin() for good, and nothing that isn't in the bin. Gives what is gone, and what went wrong.
    The empty folders stay until empty_bin(), because something may be on its way into them."""
    wanted, gone, problem = set(paths), [], ""
    for x in in_bin(root):
        if x["path"] in wanted:
            try:
                for p in reversed(x["parts"]):      # the video last, so that what is left stays one row
                    p.unlink(missing_ok=True)
                gone.append(x)
            except OSError as e:
                problem = e.strerror or str(e)
    return gone, problem


def empty_bin(root: Path, days: int = KEEP_DAYS) -> list[str]:
    """Deletes what has been in the bin for that long, and gives the names."""
    folder, gone = root / RECYCLE, []
    if not folder.exists():
        return gone
    old = time.time() - days * 86400
    for p in sorted(folder.rglob("*"), reverse=True):
        if p.is_file() and p.stat().st_mtime < old:
            p.unlink(missing_ok=True)
            gone.append(p.name)
        elif p.is_dir() and not any(p.iterdir()):
            p.rmdir()
    return gone


class Stopped(Exception):
    """The owner removed the download while it was being filed."""


def bring_in(source: Path, target: Path, root: Path, move: bool, going=lambda n=0: None) -> None:
    """Copies or moves a file to its place. It only appears there when it is complete."""
    if shutil.disk_usage(root).free < source.stat().st_size + 500 * 1024 * 1024:
        raise ImportProblem("There is not enough space on the disk it goes to.")
    make_dirs(target.parent, root)
    temp = target.with_name(f".{target.stem[:60]}.partial")
    size, start = source.stat().st_size, time.monotonic()
    try:
        try:
            temp.unlink(missing_ok=True)
            if move:
                source.rename(temp)
            else:
                os.link(source, temp)       # one file in two places: a torrent goes on sharing it, and nothing is copied
            note("filed without copying", how="rename" if move else "hard link", size=f"{size // 1048576}MB")
        except OSError as e:        # another disk or mapping
            note("copying", size=f"{size // 1048576}MB", because=repr(e), source=source, target=target.parent)
            start = time.monotonic()
            disk.copy(source, temp, going)
            note("copied", size=f"{size // 1048576}MB", seconds=round(time.monotonic() - start, 1), speed=speed(size, time.monotonic() - start))
            if temp.stat().st_size != source.stat().st_size:
                raise ImportProblem("The copy was not complete.") from None
            if move:
                source.unlink()
        with contextlib.suppress(PermissionError):      # moved, and still owned by the downloader
            temp.chmod(0o664)
        temp.replace(target)
    except OSError as e:
        temp.unlink(missing_ok=True)
        raise ImportProblem(f"The file can't be placed: {e.strerror or e}") from None
    except BaseException:
        temp.unlink(missing_ok=True)
        raise


def place(source: Path, series: dict, episodes: list[dict], q: names.Quality, root: Path, move: bool, going=lambda n=0: None, keep: frozenset[str] = frozenset(),
          more: list[tuple[Path, str]] = []) -> Path:
    """Gives a video, and its subtitles, their final place. Whatever is there goes to the bin first,
    except the files in keep: those hold another episode as well. More are subtitles from a folder of their own,
    each with what goes behind the name."""
    folder = root / series["path"]
    target = season_dir(folder, episodes[0]["season"]) / (file_name(series, episodes, q) + source.suffix.lower())
    subs = beside(source)
    fresh = target.with_name(target.stem + ".new" + target.suffix)
    bring_in(source, fresh, root, move, going)
    # only now that the new file is safely there, the old one makes room
    for e in episodes:
        if e["file"] and e["file"]["path"] not in keep and (old := root / e["file"]["path"]).exists() and old != fresh:
            recycle(old, root)
    if target.exists():
        recycle(target, root)
    fresh.rename(target)
    for p in subs:
        name = target.with_name(target.stem + p.name[len(source.stem):].lower())
        if not name.exists():
            bring_in(p, name, root, move)
    try:
        place_more(more, target, root, move)
    except (ImportProblem, OSError) as e:       # the video is there, and that is what counts
        note("subtitles from their own folder not filed", video=target.name, error=repr(e))
    return target


def place_more(subs: list[tuple[Path, str]], target: Path, root: Path, move: bool) -> None:
    """Puts subtitles beside the video: name.nl.srt, and name.2.nl.srt for a second one in the same language."""
    units: dict[tuple, list[Path]] = {}
    for p, tag in subs:             # an idx and a sub are one subtitle, and need the same name
        pair = p.suffix.lower() in (".idx", ".sub")
        units.setdefault((p.with_suffix(""), "pair" if pair else p.suffix.lower(), tag), []).append(p)
    for (_, kind, tag), parts in units.items():
        there = beside(target)
        if all(any(filecmp.cmp(p, x, shallow=False) for x in there if x.suffix == p.suffix.lower()) for p in parts):
            continue                # the same one was beside the video as well
        n, stem = 1, target.stem + (tag and f".{tag}")
        while any((target.parent / (stem + x)).exists() for x in ((".idx", ".sub") if kind == "pair" else (kind,))):
            n += 1
            stem = f"{target.stem}.{n}" + (tag and f".{tag}")
        for p in parts:
            bring_in(p, target.parent / (stem + p.suffix.lower()), root, move)

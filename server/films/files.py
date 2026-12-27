"""Film files: their names, and finding and placing them. The careful part of moving is shared with series."""
from __future__ import annotations

import re
from pathlib import Path

from ..diary import note
from ..series import names
from ..series.files import SUBS, VIDEO, ImportProblem, beside, bring_in, cut, place_more, recycle, safe, videos

KEEP_DAYS = 7               # in the bin; films are large
FOLDER, FILE = "{Movie Title} ({Release Year})", "{Movie Title} ({Release Year}) {Quality Full}"          # what Radarr does until someone changes it
EXTRA = re.compile(r"(?:^|[-_. ])(?:trailer|teaser|featurettes?|behind[-_. ]the[-_. ]scenes|deleted(?:[-_. ]scenes?)?|interviews?|scenes?|shorts?|extras?|bonus|making[-_. ]of)\d*$", re.I)
EXTRAS = {"extras", "extra", "trailers", "trailer", "featurettes", "featurette", "behind the scenes", "deleted scenes", "interviews", "scenes", "shorts", "other", "bonus", "samples", "sample"}
TOKEN = re.compile(r"\{(?P<front>[-_. \[(]*)(?P<name>[a-z]+(?:[-_. ]+[a-z]+)*)(?::[^{}]*)?(?P<back>[-_. \])]*)\}", re.I)
NESTED = re.compile(r"\{(?P<label>edition|tmdb|imdb|tmdbid|imdbid)(?P<mark>[-=])\{(?P<name>[^{}]+)\}\}", re.I)


def build(form: str, values: dict[str, str]) -> str:
    """Fills in a name the way Radarr describes them. What isn't known leaves nothing behind."""
    def value(name: str) -> tuple[str, str]:
        gap = re.search(r"[-_. ]+", name)
        return values.get(re.sub(r"[-_. ]+", " ", name).lower(), ""), gap[0] if gap else " "

    def nested(m) -> str:           # {edition-{Edition Tags}} keeps its outer braces, for Plex
        text = value(m["name"].split(":")[0])[0]
        return f"\0{m['label']}{m['mark']}{text}\1" if text else ""

    def token(m) -> str:
        text, gap = value(m["name"])
        if gap != " ":
            text = text.replace(" ", gap)
        return m["front"] + text + m["back"] if text else ""
    out = TOKEN.sub(token, NESTED.sub(nested, form))
    out = re.sub(r"\(\s*\)|\[\s*\]", "", re.sub(r"\{[^{}]*\}", "", out)).replace("\0", "{").replace("\1", "}")
    return safe(re.sub(r"([-_. ])\1+", r"\1", out)).strip(" -_.")


def the_last(title: str) -> str:
    m = re.match(r"(The|An?)\s+(.+)$", title)
    return f"{m[2]}, {m[1]}" if m else title


def values(film: dict, q: names.Quality | None = None, group: str = "", edition: str = "", source: str = "") -> dict[str, str]:
    title, year = safe(film["title"]), str(film["year"] or "")
    clean = re.sub(r"[^\w\s-]", "", title.replace("&", "and"))
    proper = " Proper" if q and q.version > 1 else ""
    return {"movie title": title, "movie cleantitle": clean, "movie titlethe": the_last(title), "movie cleantitlethe": the_last(clean), "movie originaltitle": safe(film["original"] or title),
            "movie titlefirstcharacter": title[:1].upper(), "movie collection": safe(film["collection_title"]) if film.get("collection_title") else "", "release year": year, "quality full": q.label + proper if q else "",
            "quality title": q.label if q else "", "quality proper": proper.strip(), "quality real": "REAL" if q and q.real else "", "edition tags": edition, "release group": group, "imdbid": film["imdb"], "imdb id": film["imdb"],
            "tmdbid": str(film["tmdb"]), "tmdb id": str(film["tmdb"]), "original title": source, "original filename": source}


def folder_name(film: dict, form: str = FOLDER) -> str:
    # a slash would make a folder in a folder
    return cut(build(form.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1], values(film)), 200) or cut(safe(film["title"]), 200)


def file_name(film: dict, q: names.Quality, group: str = "", edition: str = "", source: str = "", form: str = FILE) -> str:
    return cut(build(form.replace("\\", "/").rsplit("/", 1)[-1], values(film, q, group, edition, cut(safe(source), 200))), 225) or folder_name(film)


def is_extra(path: Path, folder: Path) -> bool:
    inside = path.relative_to(folder).parts[:-1] if path != folder else ()
    return any(p.lower() in EXTRAS for p in inside) or bool(EXTRA.search(path.stem))


def films_in(folder: Path) -> list[Path]:
    """The videos that can be the film itself, the largest first."""
    found = videos(folder)
    real = [p for p in found if not is_extra(p, folder)] or found
    return sorted(real, key=lambda p: -p.stat().st_size)


def left_halfway(folder: Path, root: Path) -> list[str]:
    """What a crash during filing left. Only call this while nothing is being filed."""
    found = []
    for p in sorted(folder.iterdir()) if folder.is_dir() else []:
        if p.is_symlink() or not p.is_file():
            continue
        if p.name.startswith(".") and p.name.endswith(".partial"):
            recycle(p, root)
        elif p.suffix.lower() in VIDEO and p.stem.endswith(".new"):
            final = p.with_name(p.stem.removesuffix(".new") + p.suffix)
            recycle(p, root) if final.exists() else p.rename(final)
        else:
            continue
        found.append(p.name)
    return found


def place(source: Path, film: dict, name: str, root: Path, move: bool, going=lambda n=0: None, more: list[tuple[Path, str]] = []) -> Path:
    """Gives the film and its subtitles their final place. The old file goes to the bin, once the new one is safely there."""
    folder = root / film["path"]
    target = folder / (name + source.suffix.lower())
    subs = beside(source)
    fresh = target.with_name(target.stem + ".new" + target.suffix)
    bring_in(source, fresh, root, move, going)
    if film["file"] and (old := root / film["file"]["path"]).exists() and old != fresh:
        recycle(old, root)
    if target.exists():
        recycle(target, root)
    fresh.rename(target)
    try:
        for p in subs:
            to = target.with_name(target.stem + p.name[len(source.stem):].lower())
            if not to.exists():
                bring_in(p, to, root, move)
        place_more(more, target, root, move)
    except (ImportProblem, OSError) as e:       # the film is there, and that is what counts
        note("subtitles not filed", video=target.name, error=repr(e))
    return target


def empty_folders(folder: Path, root: Path) -> None:
    for p in [*sorted(folder.rglob("*"), reverse=True), folder] if folder.is_dir() and folder != root else []:
        if p.is_dir() and not any(p.iterdir()):
            p.rmdir()


def belongings(folder: Path) -> list[Path]:
    """Everything that goes along when a film is removed: videos, also extras, and loose subtitles."""
    return [p for p in videos(folder)] + [p for p in folder.rglob("*") if p.suffix.lower() in SUBS and p.is_file()] if folder.is_dir() else []

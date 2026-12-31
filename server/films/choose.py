"""Which release of a film is wanted, and which is best."""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from ..series import hints, names
from ..series.choose import BURNED_IN, DISC, compared, level, repair_at, weight, wishes, wrong_language
from ..series.names import QUALITIES, clean_title

GB = 1024 ** 3
# id: name, and the lowest and highest picture height. A lower one is taken while the highest isn't there, and replaced later.
PROFILES = {2: ("SD", 480, 576), 3: ("720p", 480, 720), 4: ("1080p", 720, 1080), 6: ("4K", 1080, 2160)}
STANDARD = 4
ORDER = ["quality", "both", "dutch", "other", "english"]
STARTS = ["digital", "cinema", "now"]
EDITIONS = ["", "extended", "director", "imax", "theatrical"]
# GB for each hour of film: what is too small to be real, and the most that is taken until the owner chooses something else
SMALLEST = {"sd": .12, "720": .25, "1080": .4, "2160": 1.2}
LARGEST = {"sd": 1.5, "720": 3, "1080": 5, "2160": 12}

YEAR = re.compile(r"(?<!\d)((?:19|20)\d\d)(?![\dpix])", re.I)
EPISODE = re.compile(r"(?<![a-z0-9])s\d{1,2}[-_. ]?e\d{1,3}(?!\d)", re.I)
ALSO = re.compile(r"[-_. \[(]+a[.]?k[.]?a[.]?[-_. ]+", re.I)
FRONT = re.compile(r"^\s*(?:\[[^\]]*\]|www\.\S+?\.[a-z]{2,5}\s+-|\{[^}]*\})[-_. ]*", re.I)

_B, _E = r"(?<![a-z0-9])(?:", r")(?![a-z0-9])"
EDITION = {"extended": re.compile(_B + r"extended(?:[-_. ](?:cut|edition|version))?|(?-i:EE)" + _E, re.I), "director": re.compile(_B + r"director'?s?[-_. ]?(?:cut|edition|version)|(?-i:DC)" + _E, re.I),
           "imax": re.compile(_B + r"imax" + _E, re.I),
           "other": re.compile(_B + r"unrated|uncut|uncensored|final[-_. ]cut|ultimate[-_. ](?:cut|edition)|rogue[-_. ]cut|assembly[-_. ]cut|alternate[-_. ]cut|special[-_. ]edition|redux|fan[-_. ]?edit(?:ion)?|open[-_. ]matte|black[-_. ]and[-_. ]chrome" + _E, re.I)}
THEATRICAL = re.compile(_B + r"theatrical(?:[-_. ](?:cut|edition|version))?|remastered|restored|criterion" + _E, re.I)
TAGS = {"extended": "Extended", "director": "Director's Cut", "imax": "IMAX", "other": ""}
CINEMA = re.compile(r"(?<![a-z0-9-])(?:(?:hd|hq|new|dvd|clean)?[-. ]?(?:cam|camrip|telesync|telecine|tsrip|tcrip)|hd-?t[sc]|(?-i:TS|TC|PDVD|SCR|WP)|hq-?ts|p-?dvd(?:rip)?|pre-?dvd(?:rip)?|(?:dvd|bd|web|hd)?-?scr(?:eener)?|workprint|r5)(?![a-z0-9])", re.I)
THREE_D = re.compile(r"(?<![a-z0-9])(?:3d|(?:h|half|full|f)?[-_. ]?(?:sbs|tab)|(?:half|full|h)[-_. ]?ou)(?![a-z0-9])", re.I)
FULL_DISC = re.compile(r"(?<![a-z0-9])(?:complete[-_. ](?:uhd[-_. ])?blu-?ray|full[-_. ](?:uhd[-_. ])?blu-?ray|bd-?(?:25|50|66|100)|bdmv|(?:br|bd)-?disk|iso)(?![a-z0-9])", re.I)
PARTS = re.compile(r"(?<![a-z0-9])(?:cd|disc|disk|dvd)[-_. ]?[1-9](?![a-z0-9])", re.I)


@dataclass
class Choice:
    row: dict
    parsed: names.Parsed
    film: dict | None = None
    editions: set[str] = field(default_factory=set)
    why: list[str] = field(default_factory=list)            # reasons against; empty means yes
    score: tuple = ()

    @property
    def ok(self) -> bool:
        return not self.why


def height(quality: str) -> int:
    return QUALITIES[quality][2]


def group(quality: str) -> str:
    """The size of the picture, as in the settings for the maximum size."""
    h = height(quality)
    return "sd" if h < 720 else str(h)


def splits(name: str) -> list[tuple[str, int, str]]:
    """Every way to read a name as title, year and the rest. "Blade.Runner.2049.2017.1080p" has two."""
    name = names.remove_extension(name.strip())
    while m := FRONT.match(name):
        name = name[m.end():]
    return [(name[:m.start()].strip(" .-_(["), int(m[1]), name[m.end():]) for m in YEAR.finditer(name) if re.search(r"\w", name[:m.start()])]


def titles_in(text: str) -> set[str]:
    """A title as it can be compared, also of "Original AKA Translated" and without an edition at the end."""
    out = set()
    for part in (text, *ALSO.split(text)):
        out.add(clean_title(part.replace(".", " ").replace("_", " ").strip()))
        bare = part
        for r in (*EDITION.values(), THEATRICAL):
            bare = r.sub(" ", bare)
        out.add(clean_title(bare.replace(".", " ").replace("_", " ").strip(" -")))
    return out - {""}


def known_as(film: dict) -> set[str]:
    return {clean_title(n) for n in film["names"]} | {clean_title(film["title"])}


def tail_for(name: str, film: dict) -> str | None:
    """What stands behind the title and year when this is a release of the film, or nothing."""
    mine = film.get("clean") or known_as(film)
    for title, year, rest in splits(name):
        if year in (film["years"] or [film["year"]]) and titles_in(title) & mine:
            return rest
    return None


def rest_of(name: str) -> str:
    """Without knowing the film: what stands behind the last year, or everything."""
    found = splits(name)
    return found[-1][2] if found else names.remove_extension(name)


def match(row: dict, films: list[dict]) -> tuple[dict, str] | None:
    """The one film that a release is of. When it fits two, it fits none: a missed release is better than a wrong one."""
    if EPISODE.search(row["title"]):
        return None
    found = [(f, tail) for f in films if (tail := tail_for(row["title"], f)) is not None]
    if number := str(row.get("imdb") or "").removeprefix("tt").lstrip("0"):         # some indexers say which film it is
        found = [x for x in found if not x[0]["imdb"] or x[0]["imdb"].removeprefix("tt").lstrip("0") == number]
    return found[0] if len(found) == 1 else None


def editions(tail: str) -> set[str]:
    return {k for k, r in EDITION.items() if r.search(tail)}


def fits_edition(wanted: str, there) -> bool:
    if not wanted:
        return True
    return not set(there) if wanted == "theatrical" else wanted in there


def parse(name: str, tail: str) -> names.Parsed:
    return names.Parsed(release_title=tail, title=name, quality=names.quality(tail), languages=names.languages(tail), group=names.release_group(name))


WAIT = 90          # days after the cinema release, while nothing is known about a release at home


def starts(film: dict) -> datetime | None:
    """From when a film is looked for, or nothing while that isn't known."""
    at = lambda d, days=0: datetime.fromisoformat(d).replace(tzinfo=timezone.utc) + timedelta(days=days) if d else None
    if film["start"] == "now":
        return datetime(1900, 1, 1, tzinfo=timezone.utc)
    home = min((at(d) for d in (film["digital"], film["disc"]) if d), default=None)
    if film["start"] == "cinema":
        return min((d for d in (at(film["cinema"]), home) if d), default=None)
    wait = film.get("wait", WAIT)
    # a film from long ago can have nothing but the date of a new disc
    return min((d for d in (home or at(film["cinema"], wait), at(film["cinema"], max(wait, 365))) if d), default=None)


def started(film: dict) -> bool:
    when = starts(film)
    return bool(when and when <= datetime.now(timezone.utc))


def finished(film: dict) -> bool:
    """Is the file that is here all that was asked for?"""
    f = film["file"]
    if not f:
        return False
    if f.get("manual"):
        return True
    return fits_edition(film["edition"], f.get("editions", ())) and (not film["upgrade"] or height(f["quality"]) >= PROFILES[film["profile"]][2])


def judge(row: dict, film: dict | None, tail: str | None, *, blocked, busy: bool, wanted_only: bool = True, order: list[str] = ORDER, largest: dict = LARGEST, bluray_first: bool = False) -> Choice:
    sure = tail is not None
    tail = tail if sure else rest_of(row["title"])
    p = parse(row["title"], tail)
    c = Choice(row, p, film, editions(tail))
    no = c.why.append
    if not film:
        no("It belongs to another film, or it isn't clear which one.")
        return c
    if not sure:
        no("The title or year doesn't fit, so it may be another film.")
    q = p.quality
    title, low, high = PROFILES[film["profile"]]
    if CINEMA.search(tail):
        no("This is a recording from the cinema, or a copy from before the release.")
    if THREE_D.search(tail):
        no("This is in 3D.")
    if FULL_DISC.search(tail) or any(r.search(tail) for r in DISC):
        no("This is a complete disc.")
    if q.name == "Unknown":
        no("The name doesn't say what quality it is.")
    elif not low <= height(q.name) <= high:
        no(f"{q.label} doesn't fit your choice of {title} for this film.")
    if why := wrong_language(p, film, []):
        no(why)
    hours = (film["runtime"] or 120) / 60
    per = row["size"] / GB / hours if row["size"] else 0
    if per and per < SMALLEST[group(q.name)]:
        no(f"Too small to be real {q.label}.")
    if per > largest[group(q.name)]:
        no(f"Larger than the {largest[group(q.name)]:g} GB per hour that you allow for this quality.")
    elif not per and "Remux" in q.name:
        no("It doesn't say how large it is, and this kind is mostly very large.")
    if row["protocol"] == "torrent" and row.get("seeds") == 0:
        no("Nobody is sharing it.")
    if row.get("locked"):
        no("The archive has a password.")
    if BURNED_IN.search(tail):
        no("The subtitles are part of the picture, so they can't be turned off.")
    if blocked(row):
        no("It failed before.")
    if wanted_only and not film["monitored"]:
        no("This film isn't followed.")
    if wanted_only and not started(film):
        no("It is too early: the moment from which you want this film hasn't come yet.")
    f, mine = film["file"], fits_edition(film["edition"], c.editions)
    if f:
        old = fits_edition(film["edition"], f.get("editions", ()))
        if wanted_only and f.get("manual"):
            no("You chose the file you have yourself, so it stays.")
        elif old and not mine:
            no("What you have is the edition you chose, and this isn't.")
        elif old == mine:
            if not film["upgrade"] or height(f["quality"]) >= high:
                no("What you have is the quality you chose.")
            elif weight(q.name) <= weight(f["quality"]):
                no("The picture quality of what you have is as good or better.")
            elif hints.read({"title": tail, "subs": row.get("subs")})["points"] < hints.DUTCH and "nl" in f.get("subs", ()) and (
                    order.index("dutch") < order.index("quality") or not bluray_first and level(f["quality"]) == level(q.name)):
                no("What you have has Dutch subtitles, and this one may not.")
    if busy:
        no("It is already being downloaded.")
    c.score = rank(row, p, tail, mine, per, order, largest, bluray_first)
    return c


def rank(row: dict, p: names.Parsed, tail: str, edition: bool, per: float, order: list[str], largest: dict, bluray_first: bool = False) -> tuple:
    """The chosen edition, then what was set as most important, a sensible size, usenet before torrent, and seeders or age."""
    torrent, seeds = row["protocol"] == "torrent", row.get("seeds") or 0
    age = 0
    try:
        days = (datetime.now(timezone.utc) - datetime.fromisoformat((row.get("date") or "").replace("Z", "+00:00"))).total_seconds() / 86400
        age = -round(math.log10(max(days, 1)))
    except (ValueError, TypeError):
        pass
    wanted = list(wishes(row | {"title": tail}, p.quality.name, order, bluray_first=bluray_first))
    at = repair_at(compared(order, False, bluray_first))
    wanted[at:at] = [p.quality.real, p.quality.version]
    good = largest[group(p.quality.name)] * .75         # not the smallest, and not the largest either
    away = -round(abs(per - good) / good * 3) if per else -3
    return (edition, *wanted, away, not torrent, round(math.log10(seeds)) if torrent and seeds else age)

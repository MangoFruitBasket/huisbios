"""Which release is wanted, and which is best. Follows Sonarr's checks and order."""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from . import hints, names
from .names import QUALITIES, Parsed, clean_title

MB = 1024 * 1024
DISC = [re.compile(p, re.I) for p in (r"(?:dis[ck])(?:[-_. ]\d+[-_. ])(?:(?:(?:480|720|1080|2160)[ip]|)[-_. ])?(?:Blu\-?ray)",
                                      r"(?:(?:480|720|1080|2160)[ip]|)[-_. ](?:full)[-_. ](?:Blu\-?ray)", r"(?:\d?x?M?DVD-?[R59])(?:[ ._]|$)")]
# megabytes per minute, as in Sonarr's own table
SIZE = {"Unknown": (1, 199.9), "SDTV": (2, 100), "WEBRip480p": (2, 100), "WEBDL480p": (2, 100), "DVD": (2, 100), "Bluray480p": (2, 100), "Bluray576p": (2, 100), "HDTV720p": (3, 125),
        "HDTV1080p": (4, 125), "RAWHD": (4, None), "WEBRip720p": (3, 130), "WEBDL720p": (3, 130), "Bluray720p": (4, 130), "WEBRip1080p": (4, 130), "WEBDL1080p": (4, 130),
        "Bluray1080p": (4, 155), "Bluray1080pRemux": (35, None), "HDTV2160p": (35, 199.9), "WEBRip2160p": (35, None), "WEBDL2160p": (35, None), "Bluray2160p": (35, None),
        "Bluray2160pRemux": (35, None)}


def _between(low: int, high: int) -> list[str]:
    return [q for q, (_, _, r) in QUALITIES.items() if q != "Unknown" and low <= r <= high and q not in ("RAWHD",) and "Remux" not in q]


# id: name, allowed qualities, and the one after which it is good enough
PROFILES = {
    1: ("Any", [q for q in QUALITIES if q != "Unknown"], "Bluray1080p"),
    2: ("SD", _between(480, 576), "Bluray480p"),
    3: ("HD-720p", _between(720, 720), "Bluray720p"),
    4: ("HD-1080p", _between(1080, 1080), "Bluray1080p"),
    5: ("HD-720p/1080p", _between(720, 1080), "Bluray1080p"),
    6: ("Ultra-HD", _between(2160, 2160), "Bluray2160p"),
}


# What decides between releases, the most important first. The owner can change the order.
ORDER = ["quality", "both", "dutch", "other", "season", "english"]
SUBTITLE_KEYS = ("both", "dutch", "other", "english")
# Bluray, WEB and DVD of one resolution count as equally sharp. A recording from TV stays below them.
LEVEL = {"DVD": 3, "Bluray480p": 3, "Bluray576p": 3, "Bluray720p": 10, "Bluray1080p": 12, "Bluray1080pRemux": 12, "Bluray2160p": 16, "Bluray2160pRemux": 16}


def weight(quality: str) -> int:
    return QUALITIES[quality][0]


def level(quality: str) -> int:
    """The resolution, more than where the picture comes from."""
    return LEVEL.get(quality, weight(quality))


def compared(order: list[str], season: bool = True, bluray_first: bool = False) -> list[str]:
    """What is compared, the most important first.

    Unless the owner lets Bluray go first, "quality" is only the resolution, and where the picture comes from ("source")
    is looked at after everything about subtitles. A name that only says MULTi is about sound, so it comes after that.
    """
    keys = [k for k in order if k != "season" or season]
    if not bluray_first:
        at = max(i for i, k in enumerate(keys) if k == "quality" or k in SUBTITLE_KEYS) + 1
        keys[at:at] = ["source", "multi"]
    return keys


def repair_at(keys: list[str]) -> int:
    """Where a repaired version counts: right after it is clear that two are of the same quality."""
    return keys.index("source" if "source" in keys else "quality") + 1


@dataclass
class Choice:
    row: dict
    parsed: Parsed | None = None
    episodes: list[dict] = field(default_factory=list)
    why: list[str] = field(default_factory=list)            # reasons against; empty means yes
    score: tuple = ()

    @property
    def ok(self) -> bool:
        return not self.why


def match_series(p: Parsed, every: list[dict], extra_names) -> tuple[dict, int | None] | None:
    """The series a name stands for, and the season when the name belongs to one.

    extra_names(series) gives [name, season]. A year in the release must fit, and a name
    that fits two series fits none: a missed release is better than a wrong one.
    """
    wanted = {clean_title(t) for t in [p.title, *p.all_titles] if t}
    bare = clean_title(p.title_without_year) if p.year else None
    found: dict[int, tuple[dict, int | None]] = {}
    for s in every:
        season = None
        own = {clean_title(s["title"]), clean_title(f"{s['title']} {s['year']}")}
        for name, n in extra_names(s):
            c = clean_title(name)
            if c in wanted and c not in own:
                season = n if n > 0 else None
            own.add(c)
        if wanted & own or bare in own and p.year and s["year"] and abs(p.year - s["year"]) <= 1:
            found[s["id"]] = (s, season)
    if len(found) > 1 and p.year:
        found = {k: v for k, v in found.items() if v[0]["year"] == p.year}
    if len(found) > 1:              # "Title" fits both "Title" and another series that is also called that
        exact = {k: v for k, v in found.items() if clean_title(f"{v[0]['title']} {v[0]['year']}") in wanted}
        found = exact or found
    return next(iter(found.values())) if len(found) == 1 else None


def match_episodes(p: Parsed, series: dict, episodes: list[dict], season_name: int | None = None, scene: bool = True) -> list[dict]:
    """The episodes a release holds, translated from scene numbering where that is needed."""
    mapped = scene and any(e.get("scene") for e in episodes)

    def at(season: int, number: int) -> list[dict]:
        if mapped:
            hit = [e for e in episodes if any(s and s[0] == season and s[1] == number for s in (e.get("scene"), e.get("scene2")))]
            if hit:
                return hit
            if any(e.get("scene") and e["scene"][0] == season for e in episodes):
                return []               # this season is mapped, and that number isn't in it
        return [e for e in episodes if e["season"] == season and e["number"] == number]

    def whole(season: int) -> list[dict]:
        hit = [e for e in episodes if e.get("scene") and e["scene"][0] == season] if mapped else []
        return hit or [e for e in episodes if e["season"] == season]
    seasons = p.seasons
    if season_name and seasons == [1]:
        seasons = [season_name]         # "Title of season two" S01 is season two
    out: list[dict] = []
    if p.full_season:
        for s in seasons:
            out += whole(s)
    elif p.air_date:
        day = [e for e in episodes if e["date"] == p.air_date and e["season"]]
        out = day if len(day) == 1 else day[p.daily_part - 1:p.daily_part] if p.daily_part and len(day) >= p.daily_part else []
    elif p.absolute:
        for n in p.absolute:
            if season_name:
                hit = at(season_name, n)
            else:
                hit = [e for e in episodes if mapped and e.get("scene") and e["scene"][2] == n] or [e for e in episodes if e["absolute"] == n]
            out += hit[:1]
        if len(out) != len(p.absolute):
            out = []
        if not out and p.episodes and seasons != [0]:
            for n in p.episodes:
                out += at(seasons[0], n)
    elif p.special and not p.episodes or p.seasons == [0] or p.episodes == [0]:
        # numbers of specials differ from one source to the next, so only the title counts
        name = clean_title(p.release_title)
        # cleaned as part of a longer name, because "the" only stays at the start
        fits = [(e, clean_title("x " + e["title"])[1:]) for e in episodes if e["season"] == 0]
        fits = [(e, t) for e, t in fits if len(t) > 5 and t in name]
        out = [max(fits, key=lambda f: len(f[1]))[0]] if fits else []
    elif len(seasons) == 1:
        for n in p.episodes:
            hit = at(seasons[0], n)
            if not hit:
                return []
            out += hit
    return list({e["id"]: e for e in out}.values())


def better(new: names.Quality, group: str | None, old: dict) -> bool:
    """Is this an improvement on the file we have?"""
    a, b = weight(new.name), weight(old["quality"])
    if a != b:
        return a > b
    if (new.real, new.version) <= (old.get("real", 0), old.get("version", 1)):
        return False
    # a repack only repairs the release of the same group
    return not new.repack or bool(group) and (old.get("group") or "").lower() == group.lower()


# what else counts as this language
SAME = {"Dutch": {"Flemish"}, "Portuguese": {"PortugueseBrazil"}, "Spanish": {"SpanishLatino"}, "Norwegian": {"Bokmal", "Nynorsk"}}
CHOICES = ["English", "Dutch", "German", "French", "Spanish", "Italian", "Portuguese", "Japanese", "Korean", "Chinese", "Danish", "Swedish", "Norwegian", "Finnish", "Polish", "Turkish"]
DUBBED = re.compile(r"(?<![a-z])(dubbed|dub)(?![a-z])", re.I)
SEVERAL = re.compile(r"(?<![a-z])(multi|dual[-_. ]?audio|dual)(?![a-z])", re.I)
# "Dutch subs", "EN+NL subs" or "Subs.Dutch" is about reading. Only the word right beside it: in "Dutch.Eng.Subs" people speak Dutch.
LANGUAGE = (r"(?:dutch|nl|flemish|english|eng|en|danish|dk|swedish|swe|norwegian|nor|finnish|fin|icelandic|german|ger|de|french|fre|fra|fr|spanish|spa|esp|italian|ita|portuguese|por|brazilian|latino|"
            r"polish|pl|czech|cz|slovak|sk|hungarian|hun|romanian|bulgarian|bg|greek|turkish|tur|russian|rus|ukrainian|ukr|hebrew|arabic|hindi|korean|kor|japanese|jpn|chinese|thai|vietnamese|lithuanian|lt|latvian|lv)")
SUBTITLES = re.compile(rf"(?<![a-z])(?:{LANGUAGE}[-_. ]?[+&][-_. ]?)*{LANGUAGE}[-_. ]?(?:subs?|subbed|subtitles?|ondertitel(?:d|ing|s)?)(?![a-z])|(?<![a-z])(?:subs?|subtitles?)[-_. ]{LANGUAGE}(?![a-z])", re.I)

# Subtitles that are part of the picture, as far as a name tells. "Subbed" and "DKsubs" say nothing about that. HC only in capitals, and not as the group.
BURNED_IN = re.compile(r"(?<![a-z])(?:hard[-_. ]?(?:coded)?[-_. ]?(?:[a-z]{2,10}[-_. ]){0,2}sub(?:s|bed|titles?)?|kor[-_. ]?subs?|burn(?:ed|t)[-_. ]?in[-_. ]?subs?)(?![a-z])|(?-i:(?<![A-Za-z0-9-])HC(?![A-Za-z0-9]))", re.I)


def wrong_language(p: Parsed, series: dict, episodes: list[dict]) -> str:
    """Why a release is in the wrong language, or nothing. Wanted is the original version, unless another choice was made for the series.

    A release that names no language is the original version: groups only name it when it is something else.
    """
    chosen, original = series.get("wanted_language") or "", series.get("language") or "English"
    if chosen == "any":
        return ""
    wanted = chosen or original
    named = set(p.languages) - {"Unknown"}
    if (spoken := SUBTITLES.sub(" ", p.release_title)) != p.release_title:
        named &= set(names.languages(spoken))
    # "The Russian Guest" as the title of an episode says nothing about the language
    rest = p.release_title.lower()
    for e in episodes[:3]:
        for part in re.findall(r"\w+", e["title"].lower()):
            if part.capitalize() in named and len(re.findall(rf"(?<![a-z]){part}(?![a-z])", rest)) == 1:
                named.discard(part.capitalize())
    if wanted in named or SAME.get(wanted, set()) & named:
        return ""
    if wanted == original:
        if "Original" in named or named and SEVERAL.search(p.release_title):
            return ""                       # another language next to the original
        if named:
            return f"The language is {', '.join(sorted(named))}, and you want {wanted}."
        return f"This is dubbed, and you want the original version in {original}." if DUBBED.search(p.release_title) else ""
    if named - {"Original"}:
        return f"The language is {', '.join(sorted(named - {'Original'}))}, and you want {wanted}."
    return f"It doesn't say that it is in {wanted}, so it is most likely in {original}."


def wishes(row: dict, quality: str, order: list[str], season: bool | None = None, most: str = "", bluray_first: bool = False) -> tuple:
    """How well a release fits, in the order that was set. A season in one piece only counts against separate episodes,
    and a quality above most counts as most.

    "other" is about subtitles of only other languages: having those is worse than nothing known.
    """
    x = hints.read(row)
    if most and weight(quality) > weight(most):
        quality = most
    english, multi = "en" in x["listed"] or "en" in x["named"] or x["several"] == "subs", x["points"] == 1
    value = {"quality": weight(quality), "both": x["points"] >= hints.BOTH, "dutch": x["points"] >= hints.DUTCH, "other": x["points"] >= 0, "season": season,
             "english": 2 if english else int(multi)}
    if not bluray_first:
        value |= {"quality": level(quality), "source": weight(quality), "english": int(english), "multi": multi}
    return tuple(value[k] for k in compared(order, season is not None, bluray_first))


def judge(row: dict, parsed: Parsed | None, series: dict | None, found: list[dict], *, profile: int, blocked, under_way: dict[int, dict], wanted_only: bool = True, order: list[str] = ORDER, bluray_first: bool = False) -> Choice:
    c = Choice(row, parsed, found)
    no = c.why.append
    if not parsed:
        no("The name can't be read.")
        return c
    if not series:
        no("It belongs to another series, or it isn't clear which one.")
        return c
    if not found:
        no("It isn't clear which episodes this is.")
        return c
    q, now = parsed.quality, datetime.now(timezone.utc)
    title, allowed, enough = PROFILES[profile]
    if parsed.season_extra:
        no("These are extras, not episodes.")
    if parsed.partial_season or parsed.split_episode:
        no("This is only part of a season or episode.")
    if parsed.air_date and series["kind"] == "standard":
        no("It is named by date, and this isn't a daily series.")
    if any(r.search(row["title"]) for r in DISC):
        no("This is a complete disc.")
    if q.name not in allowed:
        no(f"{q.label} is not in the quality profile {title}.")
    if parsed.full_season and any(not e["aired"] for e in found):
        no("Not every episode of this season has aired.")
    elif any(not e["date"] for e in found) and not parsed.full_season:
        no("This episode has no air date yet.")
    elif any(e["date"] > (now + timedelta(days=1)).strftime("%Y-%m-%d") for e in found if e["date"]):
        no("This episode hasn't aired, so this can't be real.")
    if why := wrong_language(parsed, series, found):
        no(why)
    runtime = sum(e["runtime"] or series["runtime"] or 0 for e in found)
    if row["size"] and runtime and not parsed.special and q.name in SIZE:
        low, high = SIZE[q.name]
        per = row["size"] / MB / runtime
        if per < low:
            no(f"Too small to be real {q.label}.")
        if high and per > high:
            no(f"Larger than is sensible for {q.label}.")
    if row["protocol"] == "torrent" and row.get("seeds") == 0:
        no("Nobody is sharing it.")
    if row.get("locked"):
        no("The archive has a password.")
    if BURNED_IN.search(parsed.release_title):
        no("The subtitles are part of the picture, so they can't be turned off.")
    if blocked(row):
        no("It failed before.")
    if wanted_only and not (series["monitored"] and any(e["monitored"] for e in found)):
        no("These episodes aren't followed.")
    files = [e["file"] for e in found]
    if wanted_only and any(f and f.get("manual") for f in files):
        no("You chose the file you have yourself, so it stays.")
    if wanted_only and all(files) and any(f.get("content") for f in files):
        no("What you have came from Sonarr, which was content with it.")
    picture = weight if bluray_first else level         # what counts as the same picture quality
    if all(files):
        if not all(better(q, parsed.group, f) for f in files if f):
            no("The picture quality of what you have is as good or better.")
        elif all(weight(f["quality"]) >= weight(enough) and weight(q.name) != weight(f["quality"]) for f in files):
            no("What you have is good enough for the profile.")
        elif hints.read(row)["points"] < hints.DUTCH and any("nl" in f.get("subs", ()) and (order.index("dutch") < order.index("quality") or picture(f["quality"]) == picture(q.name)) for f in files):
            no("What you have has Dutch subtitles, and this one may not.")
    elif any(f and weight(f["quality"]) > weight(q.name) for f in files):
        no("Some of these episodes would get worse.")
    if all(e["id"] in under_way for e in found) and not all(better(q, parsed.group, under_way[e["id"]]) for e in found):
        no("It is already being downloaded.")
    c.score = rank(row, parsed, found, runtime, now, order, bluray_first)
    return c


def rank(row: dict, p: Parsed, found: list[dict], runtime: int, now: datetime, order: list[str] = ORDER, bluray_first: bool = False) -> tuple:
    """First what was set as most important, then usenet before torrent, whole seasons, few episodes, seeders or age, and a normal size."""
    torrent = row["protocol"] == "torrent"
    seeds, peers = row.get("seeds") or 0, (row.get("seeds") or 0) + (row.get("leeches") or 0)
    age = 0.0
    try:
        hours = (now - datetime.fromisoformat((row.get("date") or "").replace("Z", "+00:00"))).total_seconds() / 3600
        age = 1000 if hours < 1 else 100 if hours <= 24 else 10 if hours <= 7 * 24 else -round(math.log10(hours / 24))
    except (ValueError, TypeError):
        pass
    away = -round(abs(row["size"] - runtime * 95 * MB) / (200 * MB)) if runtime and row["size"] else 0
    wanted = list(wishes(row, p.quality.name, order, bluray_first=bluray_first))
    at = repair_at(compared(order, False, bluray_first))
    wanted[at:at] = [p.quality.real, p.quality.version]
    return (*wanted, not torrent, p.full_season, -len(found), -min((e["number"] for e in found), default=0),
            (round(math.log10(seeds)) if seeds else 0, round(math.log10(peers)) if peers else 0) if torrent else (age, 0), away)

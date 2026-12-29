"""Reads release names: which series, which episodes, what quality.

The rules and their order come from Sonarr (c) Team Sonarr, GPL-3.0, and so does the
logic around them. tools/import_sonarr.py renews the rules; tests/test_names.py holds
the outcome against Sonarr's own test names.
"""
from __future__ import annotations

import json
import re as plain
import unicodedata
from dataclasses import dataclass, field
from datetime import date, timedelta
from functools import lru_cache
from pathlib import Path, PurePath

import regex

_RAW = json.loads((Path(__file__).parent / "patterns.json").read_text())
EXTENSIONS: dict[str, str] = _RAW.pop("Extensions")
USENET = {".par2", ".nzb"}


def _compile(row):
    r = regex.compile(row[0], (regex.I if "i" in row[1] else 0) | (regex.X if "x" in row[1] else 0))
    return (r, row[2]) if len(row) > 2 else r


R = {k: [_compile(x) for x in v] if isinstance(v[0], list) else _compile(v) for k, v in _RAW.items()}
MONTHS = {m: n for n, m in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split(), 1)}
NUMBERS = "zero one two three four five six seven eight nine".split()

# name: (weight, source, resolution, group). Same weight means equally good.
QUALITIES = {
    "Unknown": (1, "", 0), "SDTV": (2, "tv", 480), "WEBRip480p": (3, "web", 480), "WEBDL480p": (3, "web", 480), "DVD": (4, "dvd", 480), "Bluray480p": (5, "bluray", 480),
    "Bluray576p": (6, "bluray", 576), "HDTV720p": (7, "tv", 720), "HDTV1080p": (8, "tv", 1080), "RAWHD": (9, "rawtv", 1080), "WEBRip720p": (10, "web", 720), "WEBDL720p": (10, "web", 720),
    "Bluray720p": (11, "bluray", 720), "WEBRip1080p": (12, "web", 1080), "WEBDL1080p": (12, "web", 1080), "Bluray1080p": (13, "bluray", 1080), "Bluray1080pRemux": (14, "remux", 1080),
    "HDTV2160p": (15, "tv", 2160), "WEBRip2160p": (16, "web", 2160), "WEBDL2160p": (16, "web", 2160), "Bluray2160p": (17, "bluray", 2160), "Bluray2160pRemux": (18, "remux", 2160)}
LABELS = {q: {"RAWHD": "Raw-HD"}.get(q) or plain.sub(r"^(SDTV|DVD|Unknown)$|^([A-Za-z]+?)(\d+p)(Remux)?$", lambda m: m[1] or f"{m[2]}-{m[3]}" + (" Remux" if m[4] else ""), q) for q in QUALITIES}


@dataclass
class Quality:
    name: str = "Unknown"
    version: int = 1
    real: int = 0
    repack: bool = False
    source_from: str = "Unknown"          # Name, Extension or Unknown
    resolution_from: str = "Unknown"

    @property
    def label(self) -> str:
        return LABELS[self.name]


@dataclass
class Parsed:
    release_title: str = ""
    title: str = ""
    title_without_year: str = ""
    year: int = 0
    all_titles: list[str] = field(default_factory=list)
    quality: Quality = field(default_factory=Quality)
    languages: list[str] = field(default_factory=list)
    seasons: list[int] = field(default_factory=list)
    episodes: list[int] = field(default_factory=list)
    absolute: list[int] = field(default_factory=list)
    special_absolute: list[float] = field(default_factory=list)
    air_date: str | None = None
    daily_part: int | None = None
    full_season: bool = False
    partial_season: bool = False
    season_part: int = 0
    season_extra: bool = False
    split_episode: bool = False
    mini_series: bool = False
    special: bool = False
    group: str | None = None
    hash: str = ""
    tokens: str = ""

    @property
    def multi_season(self) -> bool:
        return len(self.seasons) > 1


class BadDate(Exception):
    pass


def _replace(pair, s: str) -> tuple[str, bool]:
    out, n = pair[0].subn(pair[1], s)
    return out, n > 0


def remove_extension(name: str) -> str:
    return plain.sub(r"\.[a-z0-9]{2,4}$", lambda m: "" if m[0].lower() in EXTENSIONS or m[0].lower() in USENET else m[0], name, flags=plain.I)


def _numerals(s: str) -> str:
    out = ""
    for ch in unicodedata.normalize("NFKC", s):
        n = unicodedata.numeric(ch, None) if ch not in "0123456789" else None
        out += ch if n is None else f"{n:g}"
    return out


def _number(s: str) -> int:
    n = _numerals(s)
    return int(n) if n.isdigit() else NUMBERS.index(s.lower())


@lru_cache(100_000)           # must hold every name of every series and film: one too few, and each upload works them all out again
def clean_title(title: str) -> str:
    """The form in which titles are compared."""
    if not title.strip() or plain.fullmatch(r"\s*[+-]?\d+\s*", title):
        return title
    title = R["PercentRegex"].sub("percent", title)
    title = _replace(R["NormalizeRegex"], title)[0].lower()
    plain_letters = title.translate(str.maketrans("øłđıðþ", "oldidt")).replace("ß", "ss").replace("æ", "ae").replace("œ", "oe")
    return "".join(c for c in unicodedata.normalize("NFD", plain_letters) if not unicodedata.combining(c))


def _usable(name: str) -> bool:
    low = name.lower()
    if "password" in low and "yenc" in low or not any(c.isalnum() for c in name):
        return False
    bare = remove_extension(name)
    return not any(r.search(bare) for r in R["RejectHashedReleasesRegexes"]) and not any(r.search(bare) for r in R["SeasonFolderRegexes"])


@lru_cache(4096)
def parse(name: str) -> Parsed | None:
    """What a release name says, or None when it says nothing useful. Don't change the result."""
    if not _usable(name):
        return None
    if R["ReversedTitleRegex"].search(name):
        bare = remove_extension(name)
        name = bare[::-1] + name[len(bare):]
    release = remove_extension(name).replace("【", "[").replace("】", "]")
    for pair in R["PreSubstitutionRegex"]:
        release = _replace(pair, release)[0]
    simple = _replace(R["SimpleTitleRegex"], release)[0]
    for key in ("WebsitePrefixRegex", "WebsitePostfixRegex", "CleanTorrentSuffixRegex"):
        simple = _replace(R[key], simple)[0]
    simple = R["CleanQualityBracketsRegex"].sub(lambda m: "" if _quality(m[0]).name != "Unknown" else m[0], simple)
    if (m := R["SixDigitAirDateRegex"].search(simple)) and (m["airmonth"] != "00" or m["airday"] != "00"):
        simple = simple.replace(m["airdate"], f"20{m['airyear']}.{m['airmonth']}.{m['airday']}")
    for rule in R["ReportTitleRegex"]:
        found = list(rule.finditer(simple))
        if not found:
            continue
        try:
            p = _read(found, release)
        except BadDate:
            break
        except ValueError:
            return None
        if not p:
            continue
        # Sonarr looks for the exact text "special" here only in lists of tokens; the effect is the same
        if p.full_season and "special" in p.tokens.lower():
            p.full_season, p.special = False, True
        p.languages = languages(p.tokens)
        p.quality = quality(name)
        p.group = _group(found[0], "subgroup") or release_group(release)
        value = _group(found[0], "hash").strip("[]()")
        p.hash = "" if value == "1280x720" else value
        return p
    return None


def _group(m, name: str) -> str:
    try:
        return m[name] or ""
    except IndexError:
        return ""


def _captures(m, name: str) -> list[str]:
    try:
        return m.captures(name)
    except IndexError:
        return []


def _end(m, name: str) -> int:
    try:
        return max(m.end(name), 0)
    except IndexError:
        return 0


def _read(found: list, release: str) -> Parsed | None:
    first = found[0]
    p = Parsed(release_title=release)
    title = R["RequestInfoRegex"].sub("", _group(first, "title").replace(".", " ").replace("_", " ")).strip(" ")
    last = _end(first, "title")
    year = _group(first, "airyear")
    if int(year or 0) < 1900:
        p.seasons = [0]
        for m in found:
            eps, absolute = _captures(m, "episode"), _captures(m, "absoluteepisode")
            if eps:
                a, b = _number(eps[0]), _number(eps[-1])
                if a > b:
                    return None
                p.episodes = list(range(a, b + 1))
                last = max(last, _end(m, "episode"))
                p.special |= bool(_group(m, "special"))
                p.split_episode |= bool(_group(m, "splitepisode"))
            if absolute:
                a, b = float(_numerals(absolute[0])), float(_numerals(absolute[-1]))
                if a > b:
                    return None
                if a % 1 or b % 1:
                    if len(absolute) != 1:
                        return None
                    p.special_absolute, p.special = [a], True
                else:
                    p.absolute = list(range(int(a), int(b) + 1))
                    p.special |= bool(_group(m, "special"))
                last = max(last, _end(m, "absoluteepisode"))
            if not eps and not absolute:
                p.season_extra |= bool(_group(first, "extras").strip())
                if part := _group(first, "seasonpart").strip():
                    p.season_part, p.partial_season = int(part), True
                elif _group(first, "special"):
                    p.special = True
                else:
                    p.full_season = True
            if len(eps) == 2 and _group(first, "episodecount") and eps[-1] == _group(first, "episodecount"):
                p.episodes, p.full_season = [], True
        seasons = sorted({int(s) for s in _captures(first, "season") if s.isdigit()})
        if seasons:
            last = max(last, _end(first, "season"))
        if len(seasons) == 1 or len(seasons) > 2:
            p.seasons = seasons
        elif len(seasons) == 2:
            p.seasons = list(range(seasons[0], seasons[1] + 1))
        elif not p.absolute and p.episodes:
            p.seasons, p.mini_series = [1], True
    else:
        if _group(first, "ambiguousairmonth") and _group(first, "ambiguousairday"):
            month, day = int(first["ambiguousairmonth"]), int(first["ambiguousairday"])
            if month <= 12 and day <= 12:
                raise BadDate
        elif short := _group(first, "shortairmonth"):
            if short.lower() not in MONTHS:
                raise BadDate
            month, day = MONTHS[short.lower()], int(first["airday"])
        else:
            month, day = int(first["airmonth"]), int(first["airday"])
        if month > 12:
            month, day = day, month
        try:
            when = date(int(_numerals(year)), month, day)
        except ValueError:
            raise BadDate from None
        if when > date.today() + timedelta(days=14) or when < date(1970, 1, 1) and not _group(first, "titleyear"):
            raise BadDate
        last = max(last, *(_end(first, x) for x in ("airyear", "airmonth", "airday")))
        p.seasons, p.air_date = [0], when.isoformat()
        if part := _group(first, "part"):
            p.daily_part = int(part)
    p.tokens = release[last:] if last < len(release) else release
    p.title = p.title_without_year = title
    if m := R["YearInTitleRegex"].search(title):
        p.title_without_year, p.year = m["title"], int(m["year"])
    if m := R["TitleComponentsRegex"].search(p.title_without_year):
        p.all_titles = m.captures("title")
    elif len(caps := _captures(first, "title")) > 1:
        p.all_titles = [c.replace(".", " ").replace("_", " ") for c in caps]
    return p


def parse_path(path: str) -> Parsed | None:
    """A file on disk: its own name first, then together with its folder."""
    file = PurePath(path.replace("\\", "/"))
    name, folder = file.name, file.parent.name
    for pair in R["PathPreSubstitutionRegex"]:
        name = _replace(pair, name)[0]
    p = parse(name)
    m = R["SimpleEpisodeNumberRegex"].search(name)
    if m and folder and (not p or p.mini_series or p.absolute) and (s := R["SeasonFolderRegex"].search(folder)):
        a, b = _number(m.captures("episode")[0]), _number(m.captures("episode")[-1])
        return parse(f"S{s['season']}E{a:02}" + (f"-E{b:02}" if a != b else "") + (f" {m['remaining']}" if m["remaining"] else ""))
    stem = name.rsplit(".", 1)[0] if "." in name else name
    if not p and stem.isdigit():
        n, whole = int(stem), parse(folder)
        if whole and n in whole.absolute:
            p = _with(whole, absolute=[n])
        elif whole and n in whole.episodes:
            p = _with(whole, episodes=[n])
    return p or parse(folder + " " + name) or parse(folder + file.suffix)


def _with(p: Parsed, **change) -> Parsed:
    return Parsed(**{**p.__dict__, **change})


def series_name(name: str) -> str:
    p = parse(name)
    return p.title if p else clean_title(name)


def season_folder(name: str) -> int | None:
    if m := R["SeasonFolderRegex"].search(name):
        return _number(m["season"])
    p = parse(name)
    return p.seasons[0] if p and p.full_season and len(p.seasons) == 1 else None


# ---- release group
def release_group(title: str) -> str | None:
    title = remove_extension(title.strip())
    for pair in R["PreSubstitutionRegex"]:
        title, hit = _replace(pair, title)
        if hit:
            break
    title = _replace(R["CleanTorrentSuffixRegex"], _replace(R["WebsitePrefixRegex"], title)[0])[0]
    if m := R["AnimeReleaseGroupRegex"].search(title):
        return m["subgroup"]
    title = _replace(R["CleanReleaseGroupRegex"], title)[0]
    for key in ("ExceptionReleaseGroupRegex", "ExceptionReleaseGroupRegexExact", "ReleaseGroupRegex"):
        if found := list(R[key].finditer(title)):
            group = found[-1]["releasegroup"]
            if key == "ReleaseGroupRegex" and (group.isdigit() or R["InvalidReleaseGroupRegex"].search(group)):
                return None
            return group
    return None


# ---- languages
WORDS = [("spanish", "Spanish"), ("danish", "Danish"), ("dutch", "Dutch"), ("japanese", "Japanese"), ("icelandic", "Icelandic"), ("mandarin|cantonese|chinese", "Chinese"),
         ("korean", "Korean"), ("russian", "Russian"), ("polish", "Polish"), ("vietnamese", "Vietnamese"), ("swedish", "Swedish"), ("norwegian", "Norwegian"), ("finnish", "Finnish"),
         ("turkish", "Turkish"), ("portuguese", "Portuguese"), ("hungarian", "Hungarian"), ("hebrew", "Hebrew"), ("arabic", "Arabic"), ("hindi", "Hindi"), ("malayalam", "Malayalam"),
         ("ukrainian", "Ukrainian"), ("bulgarian", "Bulgarian"), ("slovak", "Slovak"), ("brazilian|dublado", "PortugueseBrazil"), ("latino", "SpanishLatino"), ("latvian", "Latvian"),
         ("azerbaijan", "Azerbaijani"), ("uzbek", "Uzbek")]


def languages(title: str) -> list[str]:
    title = _replace(R["CleanSeriesTitleRegex"][0], title)[0]
    low = title.lower()
    out = [name for words, name in WORDS if any(w in low for w in words.split("|"))]
    if m := R["CaseSensitiveLanguageRegex"].search(title):
        out += [k.capitalize() for k, v in m.groupdict().items() if v]
    for m in R["LanguageRegex"].finditer(title):
        out += [k.capitalize() for k, v in m.groupdict().items() if v is not None]
    if "english" in low:
        out.append("English")
    out = out or ["Unknown"]
    if out == ["German"]:
        if R["GermanDualLanguageRegex"].search(title):
            out.append("Original")
        elif R["GermanMultiLanguageRegex"].search(title):
            out += ["Original", "English"]
    return list(dict.fromkeys(out))


# ---- quality
def _resolution(name: str) -> int:
    if m := R["ResolutionRegex"].search(name):
        return next(int(k[1:-1]) for k, v in m.groupdict().items() if v)
    return 2160 if R["AlternativeResolutionRegex"].search(name) else 0


def _step(resolution: int, prefix: str, low: str, high=(2160, 1080, 720)) -> str:
    return f"{prefix}{resolution}p" if resolution in high else low


def _by_source(source: str, resolution: int) -> str:
    """The nearest quality with this source, for names that only give a resolution."""
    same = [(q, r) for q, (_, s, r) in QUALITIES.items() if s == source]
    exact = [q for q, r in same if r == resolution]
    return exact[-1] if exact else next(q for q, (_, s, r) in QUALITIES.items() if s == "tv" and r == resolution)


def quality(name: str) -> Quality:
    name = name.strip()
    q = _quality(name)
    if q.name == "Unknown" and (found := EXTENSIONS.get(PurePath(name).suffix.lower())):
        q.name, q.source_from, q.resolution_from = found, "Extension", "Extension"
    return q


def _quality(name: str) -> Quality:
    norm = name.replace("_", " ").strip()
    low = norm.lower()
    q = Quality()
    v = R["VersionRegex"].search(norm)
    if v:
        q.version = int(v["version"])
    if R["ProperRegex"].search(norm):
        q.version = int(v["version"]) + 1 if v else 2
    if R["RepackRegex"].search(norm):
        q.version, q.repack = int(v["version"]) + 1 if v else 2, True
    q.real = len(R["RealRegex"].findall(name))

    def give(quality: str, source=False, resolution=False) -> Quality:
        q.name = quality
        q.source_from = "Name" if source else q.source_from
        q.resolution_from = "Name" if resolution else q.resolution_from
        return q
    if R["RawHDRegex"].search(norm):
        return give("RAWHD", True, True)
    found = list(R["SourceRegex"].finditer(norm))
    source = next((k for k, x in found[-1].groupdict().items() if x is not None), "") if found else ""
    res, codec, remux = _resolution(norm), R["CodecRegex"].search(norm), bool(R["RemuxRegex"].search(norm))
    old = bool(codec and (codec["xvid"] or codec["divx"]))
    if res:
        q.resolution_from = "Name"
    if found:
        q.source_from = "Name"
        if source == "bluray":
            if old:
                return give("Bluray480p")
            if res in (2160, 1080):
                return give(f"Bluray{res}p" + ("Remux" if remux else ""))
            if res in (576,):
                return give("Bluray576p")
            if res in (360, 480, 540):
                return give("Bluray480p")
            return give("Bluray1080pRemux" if remux and res != 720 else "Bluray720p")
        if source == "webdl":
            return give(_step(res, "WEBDL", "WEBDL720p" if "[WEBDL]" in name else "WEBDL480p"))
        if source == "webrip":
            return give(_step(res, "WEBRip", "WEBRip480p"))
        if source == "hdtv":
            if R["MPEG2Regex"].search(norm):
                return give("RAWHD")
            return give(_step(res, "HDTV", "HDTV720p" if "[HDTV]" in name else "SDTV"))
        if source in ("bdrip", "brrip"):
            return give(_step(res, "Bluray", "Bluray480p"))
        if source == "dvd":
            return give("DVD")
        if source in ("pdtv", "sdtv", "dsr", "tvrip"):
            if res == 1080 or "1080p" in low:
                return give("HDTV1080p")
            if res == 720 or "720p" in low:
                return give("HDTV720p")
            if R["HighDefPdtvRegex"].search(norm):
                return give("HDTV720p", resolution=True)
            return give("SDTV")
    if not found and remux and res in (480, 720, 1080, 2160):
        return give({480: "Bluray480p", 720: "Bluray720p", 1080: "Bluray1080pRemux", 2160: "Bluray2160pRemux"}[res])
    if R["AnimeBlurayRegex"].search(norm):
        q.source_from = "Name"
        if res in (360, 480, 540, 576) or "480p" in low:
            return give("DVD", resolution=True)
        for r in (1080, 2160):
            if res == r or f"{r}p" in low:
                return give(f"Bluray{r}p" + ("Remux" if remux else ""), resolution=True)
        return give("Bluray1080pRemux" if remux and res != 720 else "Bluray720p")
    if R["AnimeWebDlRegex"].search(norm):
        q.source_from = "Name"
        if res in (360, 480, 540, 576) or "480p" in low:
            return give("WEBDL480p", resolution=True)
        for r in (1080, 2160):
            if res == r or f"{r}p" in low:
                return give(f"WEBDL{r}p", resolution=True)
        return give("WEBDL720p")
    if res:
        kind = "remux" if remux else ""
        if remux:
            q.source_from = "Name"
        elif (ext := EXTENSIONS.get(PurePath(name).suffix.lower(), "Unknown")) != "Unknown":
            q.source_from, kind = "Extension", QUALITIES[ext][1]
        level = res if res in (2160, 1080, 720) else 480
        plain_tv = "SDTV" if level == 480 else f"HDTV{level}p"
        return give(_by_source(kind, level) if kind else plain_tv, resolution=True)
    if codec and codec["x264"]:
        return give("SDTV")
    for size, disc, tv in (("848x480", "Bluray480p", "SDTV"), ("1280x720", "Bluray720p", "HDTV720p"), ("1920x1080", "Bluray1080p", "HDTV1080p")):
        if size in low:
            q.resolution_from = "Name"
            if size == "848x480" and "dvd" in norm:
                return give("DVD", True)
            return give(disc, True) if "bluray" in low else give(tv)
    for r in (720, 1080, 2160):
        if f"bluray{r}p" in low:
            return give(f"Bluray{r}p", True, True)
    if m := R["OtherSourceRegex"].search(norm):
        return give("SDTV" if m["sdtv"] else "HDTV720p", True)
    return q

"""Finds subtitles on OpenSubtitles.com and SubDL, gives them the right timing and puts them beside the video.

The goal is always Dutch and English. For the timing something is needed that surely runs along with the video: the
text or pictures in it, or a subtitle file that is beside it, or else one that was made for exactly this release. What
is found is then timed to that. One that can't be trusted is left out: no subtitle is better than one that runs behind.

The library is the list of what you already had when you asked to complete it. It is worked through one at a time,
while nothing else is going on, and only with a part of what OpenSubtitles gives in a day.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import json
import os
import re
import shutil
import tempfile
import time
import zipfile
import zlib
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import httpx

from . import speech
from .borrow import SITE as RELEASE
from .borrow import Borrow
from .connectors import ConnectorError
from .diary import note
from .series import align, files, lines, match, names, tracks
from .stats import record
from .store import Store

OPEN = os.environ.get("OPENSUBTITLES_URL", "https://api.opensubtitles.com")
SUBDL = os.environ.get("SUBDL_URL", "https://api.subdl.com")
SUBDL_FILES = os.environ.get("SUBDL_FILES", "https://dl.subdl.com")
SITES = {"opensubtitles": "OpenSubtitles", "subdl": "SubDL"}
LABELS = SITES | {RELEASE: "Another release"}         # in the order in which they are asked at first
SCHEMA = """
CREATE TABLE IF NOT EXISTS subtitle_hunts (kind TEXT NOT NULL, item INTEGER NOT NULL, video TEXT NOT NULL, since REAL NOT NULL, next REAL NOT NULL, tries INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (kind, item));
CREATE TABLE IF NOT EXISTS subtitle_seen (video TEXT NOT NULL, found TEXT NOT NULL, file TEXT NOT NULL DEFAULT '', created REAL NOT NULL, PRIMARY KEY (video, found));
CREATE TABLE IF NOT EXISTS subtitle_counts (site TEXT NOT NULL, day TEXT NOT NULL, n INTEGER NOT NULL, PRIMARY KEY (site, day));
CREATE TABLE IF NOT EXISTS subtitle_jobs (id INTEGER PRIMARY KEY, body TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS subtitle_have (kind TEXT NOT NULL, item INTEGER NOT NULL, file TEXT NOT NULL, nl INTEGER NOT NULL, en INTEGER NOT NULL, created REAL NOT NULL, PRIMARY KEY (kind, item));
CREATE TABLE IF NOT EXISTS subtitle_lines (video TEXT PRIMARY KEY, state TEXT NOT NULL, language TEXT NOT NULL, said TEXT NOT NULL, created REAL NOT NULL);
CREATE TABLE IF NOT EXISTS subtitle_bad (id INTEGER PRIMARY KEY, created REAL NOT NULL, kind TEXT NOT NULL, item INTEGER NOT NULL, label TEXT NOT NULL, video TEXT NOT NULL, size INTEGER NOT NULL, release TEXT NOT NULL, track INTEGER, file TEXT NOT NULL,
  bin TEXT NOT NULL, language TEXT NOT NULL, found TEXT NOT NULL, name TEXT NOT NULL, words TEXT NOT NULL, reason TEXT NOT NULL, instead TEXT NOT NULL DEFAULT '', result TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS subtitle_reports (id INTEGER PRIMARY KEY, created REAL NOT NULL, kind TEXT NOT NULL, item INTEGER NOT NULL, made TEXT NOT NULL, body BLOB NOT NULL);
CREATE TABLE IF NOT EXISTS subtitle_speech (video TEXT PRIMARY KEY, state TEXT NOT NULL, body BLOB NOT NULL, created REAL NOT NULL);
CREATE TABLE IF NOT EXISTS subtitle_changes (id INTEGER PRIMARY KEY, created REAL NOT NULL, kind TEXT NOT NULL, item INTEGER NOT NULL, label TEXT NOT NULL, video TEXT NOT NULL, file TEXT NOT NULL, bin TEXT NOT NULL, moved REAL NOT NULL, undone INTEGER NOT NULL DEFAULT 0);
"""         # found is the site and its number; file is empty for one that didn't fit
HOUR = 3600
NEVER = 1e12                # as the next time: it was tried often enough
AGAIN = [6 * HOUR, 24 * HOUR, 3 * 24 * HOUR, 7 * 24 * HOUR, 14 * 24 * HOUR, 30 * 24 * HOUR]        # a translation often comes some days after the episode
MOST = 5_000_000            # bytes of one download
PAGES = 3                   # of one answer of OpenSubtitles, while a language is still missing
TRIES = 5                   # subtitles that are downloaded for one language: there is a limit per day
SHOWN = 20                  # searches at hand, with those that are running
KEPT = 2000                 # and in the history
FILE = "json_extract(file,'$.path') || '|' || COALESCE(json_extract(file,'$.size'),'')"         # another file is there when this changes
TABLE = {"film": "films", "series": "episodes"}
SLOW = 20                   # seconds of reading a video after which its lines are kept
LONG = 15 * 60              # seconds to read one video
PAUSE = .5                  # seconds between two videos that are only looked into
LEAST = 20                  # lines
REPORTS = 300               # alignments that are kept in full
HEARD = 60 * 24 * HOUR      # how long it is kept when somebody speaks in a video
TALK = .08                  # with less of the time than this spoken, timing can't be checked with the sound
CLEAR = 1.0                 # seconds: a file that you have is only changed when it's further off than this
STEADY = .98                # and only when nearly every line stays put however the speech is matched
CLOSE = .5                  # seconds: a new one closer than this is left as it is, speech isn't found more exactly
GUESSES = 3                 # downloads for one language that the speech couldn't confirm
DEAF = {"silent": "This video has no sound that can be listened to.", "broken": "The sound of this video can't be read.", "slow": "Listening to this video took too long."}
BROKEN = {"late": "3.7 seconds late", "far": "48 seconds early", "speed": "other speed", "both": "other speed and 12 seconds late", "cut": "25 seconds cut out halfway", "breaks": "three breaks added"}
OTHERS = 40                 # videos that are looked at to find the subtitle of something else
OTHER_LINES = 200           # that such a one has at least
SHARE = 2                   # the library uses at most one part in this many of the downloads of OpenSubtitles
ALLOWED = 20                # downloads a day at OpenSubtitles, when it didn't say how many
SHARED = "library"          # under this name the downloads of the library are counted
BOTH = ("en", "nl")         # English first: it helps to time the Dutch
USUAL = {"nl": {"de", "het", "een", "ik", "je", "niet", "en", "van", "dat", "is", "wat"}, "en": {"the", "you", "and", "to", "of", "it", "that", "what", "i", "is"}}
LANGUAGE = {"nl": "Dutch", "en": "English"}
REASONS = {"timing": "Wrong timing", "translation": "Bad translation", "other": "Belongs to something else", "part": "Not complete", "else": "Another reason"}


class Enough(ConnectorError):
    """The site gives no more today."""


@dataclass
class Wanted:
    kind: str
    item: int
    label: str
    title: str
    video: Path
    root: Path
    release: str
    year: int | None = None
    imdb: str = ""
    tmdb: int | None = None
    season: int | None = None
    number: int | None = None
    engine: object = None
    only: str = ""              # only this language, to replace a bad one
    library: bool = False       # one of the library, which leaves OpenSubtitles to new downloads
    held: bool = False          # OpenSubtitles wasn't asked for that reason
    left: list[str] | None = None       # which of Dutch and English are still missing, once that is known
    loan: dict | None = None    # the other release that was downloaded for this
    placed: list[str] = field(default_factory=list)
    timed_to: dict = field(default_factory=dict)        # what the timing is taken from, and how that was checked
    heard: dict | None = None   # when somebody speaks, once listened to; empty when that can't be used


@dataclass
class Found:
    site: str
    id: str
    language: str
    names: list[str]
    hash: bool = False
    hi: bool = False
    count: int = 0
    link: str = ""
    points: int = 0

    @property
    def key(self) -> str:
        return f"{self.site}:{self.id}"


@dataclass
class Job:
    kind: str
    id: int
    label: str
    automatic: bool
    items: list[int]
    rows: list[dict] = field(default_factory=list)      # one for each video, with its steps
    running: bool = True
    ended: float = 0
    only: str = ""
    loan: dict | None = None
    bad: int = 0                # the report of a bad subtitle that this is for
    more: bool = False          # also when there are Dutch ones
    again: int = 0              # how often a restart cut it off
    timing: bool = False        # looks for nothing, only aligns again what is there
    number: int = 0             # where it is kept
    library: bool = False
    speech: bool = False        # only tries whether the timing can be checked with the sound
    before: list[str] = field(default_factory=list)    # the steps of the search that this one goes on with


# ---- does a subtitle belong to this release
def _plain(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", ".", re.sub(r"\.(mkv|mp4|avi|srt|ass|zip)$", "", name.strip().lower())).strip(".")


def _group(name: str) -> str:
    m = re.search(r"-([a-z0-9]+)(?:[\[(. _][^-]*)?$", re.sub(r"\.(mkv|mp4|avi|srt|ass|zip)$", "", name.strip().lower()))
    return "" if not m or m[1] in ("dl", "rip", "ray", "hd", "ma") else m[1]


def _source(name: str) -> str:
    low = name.lower()
    return next((kind for kind, said in (("disc", r"blu-?ray|bdrip|brrip|bdremux|remux"), ("web", r"web"), ("tv", r"hdtv|pdtv|dsr"), ("dvd", r"dvd")) if re.search(said, low)), "")


def spoken(said: lines.Said) -> align.Lines:
    """When somebody says something: not the lines that only describe a sound."""
    return [(a, b) for a, b, x in said if not x.strip() or re.search(r"\w", match._said(x))]


def fits(release: str, others: list[str]) -> int:
    """3 for the same release, 2 for the same group and kind of source, 1 for only the source."""
    best, mine = 0, (_plain(release), _group(release), _source(release))
    for name in others:
        if mine[0] and _plain(name) == mine[0]:
            return 3
        same = bool(mine[2]) and _source(name) == mine[2]
        best = max(best, 2 if same and mine[1] and _group(name) == mine[1] else 1 if same else 0)
    return best


def fingerprint(video: Path) -> str:
    """The number by which OpenSubtitles knows a file: its size and the first and last 64 kB."""
    size = video.stat().st_size
    if size < 131072:
        return ""
    total = size
    with video.open("rb") as f:
        for at in (0, size - 65536):
            f.seek(at)
            data = f.read(65536)
            total += sum(int.from_bytes(data[i:i + 8], "little") for i in range(0, len(data), 8))
    return f"{total & 0xFFFFFFFFFFFFFFFF:016x}"


def words(said: lines.Said) -> str:
    """The same for the same text with another timing, whatever site it is from."""
    text = "".join(re.sub(r"[\W_]+", "", x[2]) for x in lines.of_bytes(lines.to_srt([(i + 1, i + 2, x[2]) for i, x in enumerate(said)]).encode()))
    return hashlib.sha256(text.lower().encode()).hexdigest() if text else ""


def in_language(said: lines.Said, language: str) -> bool:
    """Whether it really is what the site says. Counts the most common words."""
    words = [w for _, _, x in said for w in re.findall(r"[^\W\d_]+", x.lower())]
    count = {k: sum(w in usual for w in words) for k, usual in USUAL.items()}
    return count[language] == max(count.values()) and count[language] * 25 >= len(words)


def unpack(data: bytes, want: Wanted) -> bytes:
    """The one subtitle in a zip that is for this video, or the file itself."""
    if not data.startswith(b"PK"):
        return data
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            all_ = [i for i in z.infolist()[:2000] if not i.is_dir() and i.file_size <= MOST and Path(i.filename).suffix.lower() in lines.WITH_TEXT and not Path(i.filename).name.startswith("._")]
            if want.season is not None and len(all_) > 1:
                all_ = [i for i in all_ if _episode(Path(i.filename).name, want)]
            if not all_:
                raise ConnectorError("There is no usable subtitle in this download.")
            with z.open(max(all_, key=lambda i: i.file_size)) as f:
                return f.read(MOST)
    except (zipfile.BadZipFile, NotImplementedError, RuntimeError, OSError, EOFError):
        raise ConnectorError("There is no usable subtitle in this download.") from None


def _episode(name: str, want: Wanted) -> bool:
    p = names.parse(name)
    return bool(p and p.episodes == [want.number] and p.seasons == [want.season])


class Tunnel(httpx.AsyncBaseTransport):
    """Asks through the VPN. The part behind it does one request at a time and follows nothing by itself, so keys go where they would go otherwise."""

    def __init__(self, ask):
        self.ask = ask

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        got = await self.ask("POST", "/ask", json={"method": request.method, "url": str(request.url), "headers": dict(request.headers), "data": base64.b64encode(await request.aread()).decode()})
        return httpx.Response(got["status"], headers=got["headers"], content=base64.b64decode(got["data"]))


class Sites:
    """The two sites, behind the same three questions: does the account work, what is there, and give me this one."""

    def __init__(self, store: Store, transport=None):
        self.store = store
        agent = "Thuisbios v" + os.environ.get("HUISBIOS_VERSION", "1").split("-")[0]
        self.web = httpx.AsyncClient(timeout=30, headers={"user-agent": agent, "accept": "application/json"}, transport=transport)
        self.token: tuple[str, str, float] | None = None        # of OpenSubtitles: token, address, and until when
        self.rest: dict[str, float] = {}            # until when a site has had enough
        self.gate = asyncio.Lock()
        self.next = 0.0
        self.tunnel: httpx.AsyncClient | None = None        # the same as web, but through the VPN

    def behind(self, ask) -> None:
        """Ask is how the part behind the VPN is reached."""
        self.tunnel = httpx.AsyncClient(timeout=70, headers=self.web.headers, transport=Tunnel(ask))

    def saved(self) -> dict[str, dict]:
        return self.store.get("subtitle_sites", {})

    def order(self) -> list[str]:
        """All sites, the one that is asked first in front."""
        kept = [k for k in self.store.get("subtitle_order", []) if k in LABELS]
        return kept + [k for k in LABELS if k not in kept]

    def awake(self) -> list[str]:
        saved = self.saved()
        return [k for k in self.order() if k in saved and self.rest.get(k, 0) <= time.time()]

    async def save(self, site: str, config: dict, vpn: bool | None = None) -> None:
        """Tries it first. An empty key or password keeps the saved one, and without a choice the VPN stays as it was."""
        old = self.saved().get(site, {})
        way = {"vpn": True} if (old.get("vpn") if vpn is None else vpn) else {}
        new = {k: v.strip() if k != "password" else v for k, v in config.items()}
        new = {k: v or old.get(k, "") for k, v in new.items()}
        if site == "opensubtitles":
            if not all(new.get(k) for k in ("api_key", "username", "password")):
                raise ConnectorError("OpenSubtitles needs an API key, a username and a password.")
            new |= way
            _, _, allowed = await self.login(new)
            new["allowed"] = allowed
        else:
            new = {"api_key": new.get("api_key", "")} | way
            if not new["api_key"]:
                raise ConnectorError("SubDL needs an API key.")
            await self.subdl(new, type="movie", imdb_id="tt0133093", languages="EN", subs_per_page=1)
        self.store.put("subtitle_sites", self.saved() | {site: new})
        self.rest.pop(site, None)
        if site == "opensubtitles":
            self.token = None

    async def through_vpn(self, site: str, on: bool) -> None:
        """On or off only when the site answers that way."""
        if site not in self.saved():
            raise ConnectorError(f"Connect {SITES[site]} first.")
        await self.save(site, {k: "" for k in ("api_key", "username", "password")}, on)
        note("subtitles: through the VPN", site=site, on=on)

    def forget(self, site: str) -> None:
        self.store.put("subtitle_sites", {k: v for k, v in self.saved().items() if k != site})
        if site == "opensubtitles":
            self.token = None

    async def ask(self, site: str, method: str, url: str, config: dict | None = None, **kw) -> httpx.Response:
        """Config is for one that isn't saved yet. With the VPN chosen it never goes over the normal connection instead."""
        vpn = (self.saved().get(site, {}) if config is None else config).get("vpn")
        if vpn and not self.tunnel:
            raise ConnectorError(f"{SITES[site]} can't be reached through the VPN.")
        for attempt in range(3):
            async with self.gate:           # both allow only a few questions per second
                await asyncio.sleep(max(0, self.next - time.monotonic()))
                self.next = time.monotonic() + .4
            try:
                r = await (self.tunnel if vpn else self.web).request(method, url, **kw)
            except httpx.HTTPError:
                raise ConnectorError(f"{SITES[site]} can't be reached.") from None
            except ConnectorError as e:
                raise ConnectorError(f"The VPN is not connected, so {SITES[site]} isn't asked." if "not connected" in str(e) else f"{SITES[site]} can't be reached through the VPN.") from None
            if r.status_code == 429 and self._said(r).get("error") in ("daily_limit", "api_download_limit_exceeded", "download_limit_exceeded"):
                raise self.enough(site)
            if r.status_code not in (429, 502, 503):
                return r
            await asyncio.sleep(3 * (attempt + 1))
        raise ConnectorError(f"{SITES[site]} is too busy now.")

    @staticmethod
    def _said(r: httpx.Response) -> dict:
        try:
            said = r.json()
        except ValueError:
            return {}
        return said if isinstance(said, dict) else {}

    def enough(self, site: str, until: float = 0) -> Enough:
        self.rest[site] = until if until > time.time() else time.time() + 6 * HOUR
        note("subtitles: limit reached", site=site, hours=round((self.rest[site] - time.time()) / HOUR, 1))
        return Enough(f"{SITES[site]} gives no more downloads for now.")

    # OpenSubtitles
    async def login(self, config: dict) -> tuple[str, str, int]:
        r = await self.ask("opensubtitles", "POST", f"{OPEN}/api/v1/login", config, headers={"api-key": config["api_key"]}, json={"username": config["username"], "password": config["password"]})
        said = self._said(r)
        if r.status_code in (400, 401):
            raise ConnectorError("OpenSubtitles doesn't accept this username and password. Use your username, not your email address.")
        if r.status_code == 403:
            raise ConnectorError("OpenSubtitles doesn't accept this API key.")
        if r.status_code >= 300 or not said.get("token"):
            raise ConnectorError("OpenSubtitles is not answering normally.")
        host = str(said.get("base_url") or "")          # paying members get another address
        base = f"https://{host}" if re.fullmatch(r"[a-z0-9-]+\.opensubtitles\.com", host) and urlsplit(OPEN).hostname == "api.opensubtitles.com" else OPEN
        return said["token"], base, int((said.get("user") or {}).get("allowed_downloads") or 0)

    async def open(self, method: str, path: str, fresh: bool = False, **kw) -> httpx.Response:
        config = self.saved()["opensubtitles"]
        if fresh or not self.token or self.token[2] < time.time():
            token, base, _ = await self.login(config)
            self.token = token, base, time.time() + 12 * HOUR
        r = await self.ask("opensubtitles", method, self.token[1] + "/api/v1" + path, headers={"api-key": config["api_key"], "authorization": f"Bearer {self.token[0]}"}, follow_redirects=method == "GET", **kw)
        if r.status_code == 401 and not fresh:
            return await self.open(method, path, True, **kw)
        return r

    async def search_open(self, want: Wanted, languages: list[str], mark: str, left: dict | None = None) -> list[Found]:
        """OpenSubtitles hasn't linked every film and series to every number, and new ones often miss one. So while a language
        is missing it is asked in the next way: by each number, and at last by name. Left gets what doesn't count, and why."""
        number = re.sub(r"\D", "", want.imdb).lstrip("0")
        series = want.season is not None
        episode = {"season_number": want.season, "episode_number": want.number} if series else {}
        if series:
            ways = [("parent_imdb_id", {"parent_imdb_id": number})] if number else []
            ways.append(("title", {"query": want.title.lower()}))
        else:
            ways = [("tmdb_id", {"tmdb_id": want.tmdb})] if want.tmdb else []
            ways += [("imdb_id", {"imdb_id": number})] if number else []
            ways.append(("title", {"query": want.title.lower()} | ({"year": want.year} if want.year else {})))
        out: dict[str, Found] = {}
        machine: dict[str, str] = {}            # the file and its language
        partly: dict[str, str] = {}
        enough = lambda: {f.language for f in out.values() if not f.hi} >= set(languages)
        for i, (by, way) in enumerate(ways):
            # the ones by a machine are asked for too, only to be able to say that they are there
            ask = {"languages": ",".join(sorted(languages)), "machine_translated": "include"} | episode | way
            if mark and not i:              # not again, in case it is the fingerprint that is in the way
                ask["moviehash"] = mark
            got, kept, without = 0, len(out), {}
            try:
                for page in range(1, PAGES + 1):
                    r = await self.open("GET", "/subtitles", params=sorted((ask | ({"page": page} if page > 1 else {})).items()))         # in this order, or it sends us on
                    if r.status_code >= 300:
                        raise ConnectorError("OpenSubtitles is not answering normally.")
                    said = self._said(r)
                    for x in said.get("data") or []:
                        got += 1
                        a = x.get("attributes") or {}
                        about, own = a.get("feature_details") or {}, a.get("files") or []
                        if a.get("language") not in languages:
                            skip = "language"
                        elif len(own) != 1:
                            skip = "several_files"
                        elif a.get("foreign_parts_only"):
                            skip = "foreign_parts"
                            partly[str(own[0]["file_id"])] = a["language"]
                        elif series and (about.get("season_number"), about.get("episode_number")) != (want.season, want.number):
                            skip = "other_episode"
                        elif by == "title" and not self.same(want, about, number):
                            skip = "other_title"
                        elif a.get("ai_translated") or a.get("machine_translated"):
                            skip = "machine"
                            machine[str(own[0]["file_id"])] = a["language"]
                        else:
                            f = Found("opensubtitles", str(own[0]["file_id"]), a["language"], [x for x in (a.get("release"), own[0].get("file_name")) if x], bool(a.get("moviehash_match")), bool(a.get("hearing_impaired")), a.get("download_count") or 0)
                            out.setdefault(f.id, f)
                            continue
                        without[skip] = without.get(skip, 0) + 1
                    if page >= int(said.get("total_pages") or 1) or enough():
                        break
            except ConnectorError as e:
                if not out:
                    raise
                note("subtitles: asked", site="opensubtitles", video=want.video.name, by=by, failed=str(e))      # what was found before still counts
                break
            note("subtitles: asked", site="opensubtitles", video=want.video.name, by=by, languages=ask["languages"], got=got, new=len(out) - kept, left_out=without)
            if enough():
                break
        if left is not None:
            for why, rows in (("machine", machine), ("partly", partly)):
                for language in rows.values():
                    left[why, language] = left.get((why, language), 0) + 1
        return list(out.values())

    @staticmethod
    def same(want: Wanted, about: dict, number: str) -> bool:
        """Whether something that was found by name is about this film or series."""
        series = want.season is not None
        theirs = str((about.get("parent_imdb_id") if series else about.get("imdb_id")) or "")
        if number and theirs == number or not series and want.tmdb and about.get("tmdb_id") == want.tmdb:
            return True
        title = _plain(str((about.get("parent_title") if series else about.get("title")) or ""))
        if not title or title != _plain(want.title):
            return False
        if series:          # a series with the same name has a number of its own
            return not number or not theirs
        return not want.year or bool(about.get("year")) and abs(int(about["year"]) - want.year) <= 1

    async def fetch_open(self, f: Found) -> bytes:
        r = await self.open("POST", "/download", json={"file_id": int(f.id), "sub_format": "srt"})
        said = self._said(r)
        if r.status_code == 406:
            raise self.enough("opensubtitles", _moment(said.get("reset_time_utc")))
        if r.status_code >= 300 or not str(said.get("link", "")).startswith("http"):
            raise ConnectorError("OpenSubtitles didn't give this subtitle.")
        if said.get("remaining") == 0:
            self.enough("opensubtitles", _moment(said.get("reset_time_utc")))       # this one still counts
        return await self.get("opensubtitles", said["link"])

    # SubDL
    async def subdl(self, config: dict, **ask) -> list[dict]:
        r = await self.ask("subdl", "GET", f"{SUBDL}/api/v1/subtitles", config, params=ask | {"api_key": config["api_key"]})
        said = self._said(r)
        error = str(said.get("error") or said.get("message") or "").lower()
        if r.status_code in (401, 403) or said.get("status") is False and "key" in error:
            raise ConnectorError("SubDL doesn't accept this API key.")
        if r.status_code >= 500 or not said:
            raise ConnectorError("SubDL is not answering normally.")
        return said.get("subtitles") or []          # one that it doesn't know is an error there, and nothing found here

    async def search_subdl(self, want: Wanted, languages: list[str], _mark: str) -> list[Found]:
        series = want.season is not None
        ask = {"languages": ",".join(x.upper() for x in languages), "type": "tv" if series else "movie", "subs_per_page": 30, "releases": 1, "hi": 1, "unpack": 1}
        ask |= {"imdb_id": want.imdb} if want.imdb else {"tmdb_id": want.tmdb} if want.tmdb else {"film_name": want.title} | ({"year": want.year} if want.year else {})
        if series:
            ask |= {"season_number": want.season, "episode_number": want.number}
        out = []
        for x in await self.subdl(self.saved()["subdl"], **ask):
            language = str(x.get("language") or "").lower()
            said = [str(n) for n in [x.get("release_name"), *(x.get("releases") or [])] if n]
            if language not in languages or not x.get("url") or x.get("ai_translated") or any(re.search(r"\bforced\b", n, re.I) for n in said):
                continue
            link, id = str(x["url"]), str(x.get("name") or x["url"])
            whole = bool(x.get("full_season")) or x.get("episode_from") != x.get("episode_end") and bool(x.get("episode_end"))
            if series and not whole and (x.get("season"), x.get("episode")) != (want.season, want.number):
                continue
            if series and whole:            # one file out of a season, when the site has them apart
                if x.get("season") not in (want.season, None):
                    continue
                one = next((u for u in x.get("unpack_files") or [] if u.get("url") and _episode(str(u.get("name") or ""), want)), None)
                if one:
                    link, id, said = str(one["url"]), f"{id}/{one.get('file_n_id')}", [*said, str(one["name"])]
            out.append(Found("subdl", id, language, said, hi=bool(x.get("hi")), link=link))
        return out

    async def fetch_subdl(self, f: Found) -> bytes:
        link = f.link if f.link.startswith("http") else urljoin(SUBDL_FILES, "/" + f.link.lstrip("/"))
        return await self.get("subdl", link)

    async def get(self, site: str, url: str) -> bytes:
        """The key only goes to SubDL itself, also when it sends us on to another address."""
        for _ in range(5):
            here = urlsplit(url)
            if here.scheme != "https" and not url.startswith((OPEN, SUBDL_FILES)):
                break
            own = site == "subdl" and (here.hostname == "subdl.com" or (here.hostname or "").endswith(".subdl.com"))
            r = await self.ask(site, "GET", url, headers={"accept": "*/*"} | ({"x-api-key": self.saved()["subdl"]["api_key"]} if own else {}))
            if r.is_redirect and r.headers.get("location"):
                url = urljoin(url, r.headers["location"])
                continue
            if r.status_code < 300 and 0 < len(r.content) <= MOST:
                return r.content
            break
        raise ConnectorError(f"{SITES[site]} didn't give this subtitle.")

    async def search(self, site: str, want: Wanted, languages: list[str], mark: str, left: dict | None = None) -> list[Found]:
        try:
            if site == "opensubtitles":
                found = await self.search_open(want, languages, mark, left)
            else:
                found = await self.search_subdl(want, languages, mark)
                note("subtitles: asked", site=site, video=want.video.name, languages=",".join(languages), new=len(found))
        except (KeyError, TypeError, ValueError, AttributeError) as e:          # an answer that looks different from what we know
            note.failed(f"subtitles, {site}", e)
            raise ConnectorError(f"{SITES[site]} is not answering normally.") from None
        for f in found:
            f.points = 100 * (4 if f.hash else fits(want.release, f.names))
        # with the same points, the one that most people took
        return sorted(found, key=lambda f: (-f.points, -f.count))

    async def fetch(self, f: Found, want: Wanted) -> lines.Said:
        data = await (self.fetch_open(f) if f.site == "opensubtitles" else self.fetch_subdl(f))
        self.store.run("INSERT INTO subtitle_counts VALUES (?,?,1) ON CONFLICT(site,day) DO UPDATE SET n=n+1", f.site, time.strftime("%Y-%m-%d"))
        return await asyncio.to_thread(lambda: lines.of_bytes(unpack(data, want)))


def _moment(text) -> float:
    try:
        when = datetime.fromisoformat(str(text).replace("Z", "+00:00"))
        return (when if when.tzinfo else when.replace(tzinfo=timezone.utc)).timestamp()
    except ValueError:
        return 0


class Subtitles:
    """Series and films have to be set before anything else is asked: the two engines."""

    def __init__(self, store: Store, transport=None, ready=lambda kind: None):
        self.store, self.sites, self.ready = store, Sites(store, transport), ready
        self.series = self.films = None
        with store.lock:
            store.db.executescript(SCHEMA)
            # source: the file beside the video that one was timed with
            for table, column, kind, default in (("subtitle_seen", "name", "TEXT", "''"), ("subtitle_seen", "source", "TEXT", "''"), ("subtitle_hunts", "library", "INTEGER", "0")):
                if column not in {c[1] for c in store.db.execute(f"PRAGMA table_info({table})")}:
                    store.db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {kind} NOT NULL DEFAULT {default}")
        self.borrow = Borrow(store, lambda kind: self.series if kind == "series" else self.films)
        self.jobs = [Job(**json.loads(r["body"]) | {"number": r["id"]}) for r in store.all("SELECT * FROM (SELECT * FROM subtitle_jobs ORDER BY id DESC LIMIT ?) UNION SELECT * FROM subtitle_jobs WHERE json_extract(body,'$.running') ORDER BY id", SHOWN)]
        self.cut = [j for j in self.jobs if j.running]         # by the last restart
        for j in self.cut:
            j.running, j.ended = False, time.time()
        self.lock = asyncio.Lock()              # one at a time: reading a video keeps the disk busy
        self.tasks: set[asyncio.Task] = set()
        self.imdb: dict[int, str] = {}
        self.absent: set[tuple] = set()         # files that weren't there when the posters asked for them

    # ---- settings
    def automatic(self) -> dict[str, bool]:
        return {"series": False, "film": False} | self.store.get("subtitle_automatic", {})

    def switch(self, kind: str, on: bool) -> None:
        """From now on: what is there already is only done when you ask for it."""
        self.store.put("subtitle_automatic", self.automatic() | {kind: on})
        note("subtitles: automatic", kind=kind, on=on)
        if not on:
            self.store.run("DELETE FROM subtitle_hunts WHERE kind=? AND library=0", kind)

    def public(self) -> dict:
        saved, release = self.sites.saved(), self.borrow.setup()
        saved |= {RELEASE: {}} if release["on"] else {}
        return {"most": release["most"], "loans": self.borrow.list(), "sites": [{"id": k, "label": v, "on": k in saved, "vpn": bool(saved.get(k, {}).get("vpn")), "username": saved.get(k, {}).get("username", ""), "allowed": saved.get(k, {}).get("allowed", 0), **self.count(k), "bad": self.store.one("SELECT COUNT(*) n FROM subtitle_bad WHERE found LIKE ?", k + ":%")["n"], "resting": k in saved and self.sites.rest.get(k, 0) > time.time()} for k in self.sites.order() for v in [LABELS[k]]],
                "automatic": self.automatic(), "waiting": self.store.one("SELECT COUNT(*) n FROM subtitle_hunts WHERE next<? AND (library=0 OR tries>0)", NEVER)["n"], "planned": self.planned(), "without": self.without(), "library": self.library(), "bad": self.reported(), "changed": self.changed(), **self.now()}

    def planned(self) -> list[dict]:
        """What is looked for again, and when. What goes on right now isn't in it."""
        saved, busy = self.sites.saved(), {(j.kind, i) for j in self.jobs if j.running for i in j.items}
        rest = 0 if self.sites.awake() else min((self.sites.rest[k] for k in saved), default=0)        # until then no site gives anything
        # of the library only what is looked for again: the rest of it is one long list
        rows = self.store.all("SELECT h.*, COALESCE(s.title || printf(' S%02dE%02d', e.season, e.number), f.title) label FROM subtitle_hunts h LEFT JOIN episodes e ON h.kind='series' AND e.id=h.item LEFT JOIN series s ON s.id=e.series_id "
                              "LEFT JOIN films f ON h.kind='film' AND f.id=h.item WHERE h.next<? AND (h.library=0 OR h.tries>0 AND ?) ORDER BY h.next, label", NEVER, self.library()["state"] == "running") if saved else []
        return [{"label": r["label"], "next": max(r["next"], rest), "check": r["tries"] + 1, "of": len(AGAIN) + 1} for r in rows if r["label"] and (r["kind"], r["item"]) not in busy and not self.borrow.under_way(r["kind"], r["item"])]

    def working(self) -> bool:
        return any(j.running for j in self.jobs) or bool(self.borrow.list())

    def without(self) -> dict[str, list[str]]:
        """What stayed without Dutch or English subtitles after the last try."""
        out = {"nl": [], "en": []}
        for kind, sql in (("series", "SELECT s.title || printf(' S%02dE%02d', v.season, v.number) name, COALESCE(x.nl,0) nl, COALESCE(x.en,0) en FROM subtitle_hunts h JOIN episodes v ON v.id=h.item JOIN series s ON s.id=v.series_id "
                                     "LEFT JOIN subtitle_have x ON x.kind=h.kind AND x.item=h.item AND x.file=json_extract(v.file,'$.path') || '|' || COALESCE(json_extract(v.file,'$.size'),'') WHERE h.kind='series' AND h.next>=?"),
                          ("film", "SELECT v.title name, COALESCE(x.nl,0) nl, COALESCE(x.en,0) en FROM subtitle_hunts h JOIN films v ON v.id=h.item "
                                   "LEFT JOIN subtitle_have x ON x.kind=h.kind AND x.item=h.item AND x.file=json_extract(v.file,'$.path') || '|' || COALESCE(json_extract(v.file,'$.size'),'') WHERE h.kind='film' AND h.next>=?")):
            for r in self.store.all(sql, NEVER):
                for language in out:
                    if not r[language]:
                        out[language].append(r["name"])
        return {k: sorted(v) for k, v in out.items()}

    # ---- the library
    def share(self) -> int:
        """How many downloads of OpenSubtitles the library may use in a day. The rest stays for new downloads."""
        return (self.sites.saved().get("opensubtitles", {}).get("allowed") or ALLOWED) // SHARE

    def share_left(self) -> int:
        return max(0, self.share() - self.count(SHARED)["today"])

    def library(self) -> dict:
        kept = self.store.get("subtitle_library")
        if not kept:
            return {"state": "off"}
        r = self.store.one("SELECT COUNT(*) n, COALESCE(SUM(next>=?),0) without, COALESCE(SUM(next<? AND tries>0),0) waiting FROM subtitle_hunts WHERE library=1", NEVER, NEVER)
        state = "done" if r["n"] == r["without"] else "running" if kept["on"] else "paused"
        saved = self.sites.saved()
        return {"state": state, "total": kept["total"], "done": max(0, kept["total"] - r["n"]), "waiting": r["waiting"], "without": r["without"], "share": self.share(), "used": self.count(SHARED)["today"], "open": "opensubtitles" in saved}

    async def survey(self) -> list[dict]:
        """Everything in the library that misses Dutch or English, the newest first. Looks into what it doesn't know yet, and into
        what missed one: a file may have been put beside it. Of each video that is a few kilobytes."""
        out = []
        for kind, engine in (("film", self.films), ("series", self.series)):
            if not engine:
                continue
            keeper = "v.keeper" if kind == "film" else "''"
            for r in self.store.all(f"SELECT v.id, json_extract(v.file,'$.path') path, {keeper} keeper, h.nl, h.en FROM {TABLE[kind]} v LEFT JOIN subtitle_have h ON h.kind=? AND h.item=v.id AND h.file={FILE.replace('(file', '(v.file')} WHERE v.file IS NOT NULL", kind):
                if r["nl"] and r["en"]:
                    continue
                video = engine.root / r["path"]

                def work():
                    return (tracks.look(video), video.stat().st_mtime) if video.is_file() else None
                try:
                    found = await asyncio.to_thread(work)
                except OSError:
                    continue
                if not found:
                    continue
                self.mark(kind, r["id"], video, found[0])
                have = self.store.one("SELECT nl, en FROM subtitle_have WHERE kind=? AND item=?", kind, r["id"])
                if have and not (have["nl"] and have["en"]):
                    out.append({"kind": kind, "item": r["id"], "nl": not have["nl"], "en": not have["en"], "radarr": bool(r["keeper"]), "when": found[1]})
        return sorted(out, key=lambda x: -x["when"])

    async def missing(self) -> dict:
        """What there is to do, of what Thuisbios takes care of and of what Radarr does."""
        rows = await self.survey()
        count = lambda some: {"films": sum(x["kind"] == "film" for x in some), "episodes": sum(x["kind"] == "series" for x in some),
                              "nl": sum(x["nl"] and not x["en"] for x in some), "en": sum(x["en"] and not x["nl"] for x in some), "both": sum(x["nl"] and x["en"] for x in some)}
        return {"own": count([x for x in rows if not x["radarr"]]), "radarr": count([x for x in rows if x["radarr"]]), "share": self.share()}

    async def complete(self, radarr: bool, automatic: bool) -> int:
        """Makes the list of the library. Automatic also turns on looking by itself, so that new downloads go first."""
        if not self.sites.saved():
            raise ConnectorError("Connect OpenSubtitles or SubDL first, under Settings, Subtitles.")
        rows = [x for x in await self.survey() if radarr or not x["radarr"]]
        if automatic:
            for kind in ("film", "series"):
                if not self.automatic()[kind]:
                    self.switch(kind, True)
        now = time.time() - 1
        self.store.run("DELETE FROM subtitle_hunts WHERE library=1")
        for i, x in enumerate(rows):
            # a new download that is in line already stays in front
            self.store.run("INSERT INTO subtitle_hunts (kind,item,video,since,next,library) VALUES (?,?,'',?,?,1) ON CONFLICT(kind,item) DO UPDATE SET since=excluded.since, next=excluded.next, tries=0, library=1 WHERE subtitle_hunts.next>=?",
                           x["kind"], x["item"], now + i / 1e6, now + i / 1e6, NEVER)
        total = self.store.one("SELECT COUNT(*) n FROM subtitle_hunts WHERE library=1")["n"]
        self.store.put("subtitle_library", {"on": True, "total": total, "started": time.time()})
        note("subtitles: completing the library", titles=total, radarr=radarr, automatic=automatic)
        self.look()
        return total

    def pause(self, on: bool) -> None:
        """On goes on with the library, off stops after the one that is being done."""
        if kept := self.store.get("subtitle_library"):
            self.store.put("subtitle_library", kept | {"on": on})
            note("subtitles: library", on=on)
            if on:
                self.look()

    # ---- what is being done
    def now(self, kind: str | None = None, id: int | None = None) -> dict:
        jobs = [j for j in self.jobs if kind is None or (j.kind, j.id) == (kind, id)]
        return {"jobs": [self.shown(j) for j in reversed(jobs)]}

    @staticmethod
    def shown(j: Job) -> dict:
        return {"number": j.number, "kind": j.kind, "id": j.id, "label": j.label, "automatic": j.automatic, "library": j.library, "speech": j.speech, "running": j.running, "ended": j.ended, "of": len(j.items), "rows": j.rows}

    def history(self, before: int) -> list[dict]:
        """The searches before this one, the newest first."""
        return [self.shown(Job(**json.loads(r["body"]) | {"number": r["id"]})) for r in self.store.all("SELECT * FROM subtitle_jobs WHERE id<? ORDER BY id DESC LIMIT 50", before)]

    def busy(self, kind: str) -> dict[int, str]:
        """For which films or series something goes on now, and what."""
        return {x["title"]: "loan" for x in self.store.all("SELECT title FROM subtitle_loans WHERE kind=? AND state!='sharing'", kind)} | {j.id: "search" if j.rows else "wait" for j in self.jobs if j.running and j.kind == kind}

    def begin(self, kind: str, id: int, label: str, items: list[int], automatic: bool, more: bool = False, **why) -> Job:
        for j in self.jobs:
            if j.running and (j.kind, j.id) == (kind, id) and {*items} & {*j.items}:
                if automatic:
                    return j
                raise ConnectorError("Thuisbios is already looking for these subtitles.")
        of_library = automatic and len(items) == 1 and bool(self.store.one("SELECT 1 FROM subtitle_hunts WHERE kind=? AND item=? AND library=1", kind, items[0]))
        job = Job(kind, id, label, automatic, items, more=more, library=of_library, **why)
        self.jobs = sorted([j for j in self.jobs if j.running] + [j for j in self.jobs if not j.running][-SHOWN + 1:], key=lambda j: j.number) + [job]
        self.save(job)
        self.store.run("DELETE FROM subtitle_jobs WHERE id<=?", job.number - KEPT)
        task = asyncio.create_task(self._run(job, more))
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)
        return job

    def save(self, job: Job) -> None:
        """So that a restart doesn't lose what was done."""
        body = json.dumps({k: v for k, v in vars(job).items() if k != "number"})
        if job.number:
            self.store.run("UPDATE subtitle_jobs SET body=? WHERE id=?", body, job.number)
        else:
            job.number = self.store.run("INSERT INTO subtitle_jobs (body) VALUES (?)", body).lastrowid

    def go_on(self) -> None:
        """After a restart: says what was cut off, and starts again what you asked for. The rest is on its own list already."""
        cut, self.cut = self.cut, []
        for j in self.kept(self.store.all("SELECT * FROM subtitle_jobs WHERE body LIKE ? ORDER BY id", f"%{BORROWING}%")):         # entries that still say they wait, while nothing is coming
            if self.waits(j, lambda item: not self.borrow.under_way(j.kind, item)):
                self.save(j)
        for j in cut:
            for row in j.rows:
                if row["state"] == "running":
                    row |= {"state": "bad", "result": CUT}
            left = [i for i in j.items if i not in {r["item"] for r in j.rows if r["state"] != "bad" or r["result"] != CUT}]
            again = bool(left) and not j.automatic and not j.loan and j.again < 3 and (j.timing or j.speech or bool(self.sites.saved()))
            note("subtitles: cut off by a restart", video=j.label, automatic=j.automatic, left=len(left), again=again)
            self.save(j)
            if again:
                if not j.rows:              # it was only waiting for its turn, so this is the same one
                    self.jobs.remove(j)
                    self.store.run("DELETE FROM subtitle_jobs WHERE id=?", j.number)
                try:
                    self.begin(j.kind, j.id, j.label, left, automatic=False, more=j.more, only=j.only, bad=j.bad, again=j.again + 1, timing=j.timing, speech=j.speech)
                except ConnectorError:      # you were faster
                    pass

    async def _run(self, job: Job, more: bool) -> None:
        try:
            async with self.lock:
                for item in job.items:
                    row = {"item": item, "label": job.label, "steps": [*job.before], "state": "running"}
                    job.rows.append(row)
                    self.save(job)
                    await self._one(job, item, row, more)
        except asyncio.CancelledError:      # the app stops: what is kept still says that it was busy
            raise
        except BaseException:
            self.over(job)
            raise
        self.over(job)
        if self.library()["state"] == "running":        # the next one of the library, without waiting for the next round
            self.look()

    def over(self, job: Job) -> None:
        job.running, job.ended = False, time.time()
        self.save(job)

    async def _one(self, job: Job, item: int, row: dict, more: bool) -> None:
        def step(text: str, instead: bool = False) -> None:
            """Instead changes the last one, for how far it is."""
            row["steps"][len(row["steps"]) - instead:] = [text]
            if not instead:
                self.save(job)
        engine = self.series if job.kind == "series" else self.films
        good, final, want = False, False, None
        try:
            want = await self.about(job.kind, item)
            want.only, want.loan, want.library = job.only, job.loan, job.library
            row["label"] = want.label
            good, text = await (self.listen_test(want, step) if job.speech else self.retime(want, step) if job.timing else self.hunt(want, step, more, job.automatic))
        except ConnectorError as e:
            text = str(e)
            final = not self._there(job.kind, item)
        except Exception as e:
            note.failed("subtitles, unexpected", e)
            text = "Something went wrong. The log has the details."
        row |= {"state": "good" if good else "dim" if text.endswith(BORROWING) or want and want.placed else "bad", "result": text}
        note("subtitles: result", video=row["label"], automatic=job.automatic, good=good, result=text, steps=" / ".join(row["steps"]))
        if text != ALREADY:
            engine.note(row["label"], text, " ".join(row["steps"][-3:]))
        if job.loan and not job.loan["why"]:
            self.borrow.give_back(job.loan, share=True)
        if job.bad:
            self.store.run("UPDATE subtitle_bad SET result=?, instead=? WHERE id=?", text, " / ".join(want.placed) if want else "", job.bad)
            note("subtitles: after a bad one", report=job.bad, video=row["label"], instead=want.placed if want else [], result=text)
            if want and want.left and not final and self.automatic()[job.kind]:          # goes on looking, like after a download
                self.store.run("INSERT OR REPLACE INTO subtitle_hunts (kind,item,video,since,next,tries) VALUES (?,?,'',?,?,1)", job.kind, item, time.time(), time.time() + AGAIN[0])
        if (job.timing or job.speech) and not final:        # this says nothing about whether something has to be looked for
            return
        if final or want and want.left == []:
            self.store.run("DELETE FROM subtitle_hunts WHERE kind=? AND item=?", job.kind, item)
        elif job.automatic and want and want.held:          # no try: the library has had its share of today
            self.store.run("UPDATE subtitle_hunts SET next=? WHERE kind=? AND item=?", tomorrow(), job.kind, item)
        elif job.automatic and self._again(job.kind, item):
            row["result"] = LAST_OF[tuple(want.left)] if want and want.left else LAST
            engine.note(row["label"], row["result"])

    def _there(self, kind: str, item: int) -> bool:
        return bool(self.store.one("SELECT file FROM episodes WHERE id=? AND file IS NOT NULL" if kind == "series" else "SELECT file FROM films WHERE id=? AND file IS NOT NULL", item))

    def _again(self, kind: str, item: int) -> bool:
        """When it is tried again. Says whether this was the last try. While a site has reached its limit, it waits in line for that."""
        h = self.store.one("SELECT * FROM subtitle_hunts WHERE kind=? AND item=?", kind, item)
        if not h:
            return False
        if self.borrow.under_way(kind, item):           # goes on when that is there
            self.store.run("UPDATE subtitle_hunts SET next=? WHERE kind=? AND item=?", time.time() + AGAIN[0], kind, item)
            return False
        if asleep := [t for k, t in self.sites.rest.items() if t > time.time() and k in self.sites.saved()]:          # no try, only a wait
            self.store.run("UPDATE subtitle_hunts SET next=? WHERE kind=? AND item=?", min(asleep) + 60, kind, item)
            return False
        if h["tries"] >= len(AGAIN):
            self.store.run("UPDATE subtitle_hunts SET next=? WHERE kind=? AND item=?", NEVER, kind, item)
            return True
        self.store.run("UPDATE subtitle_hunts SET next=?, tries=tries+1 WHERE kind=? AND item=?", time.time() + AGAIN[h["tries"]], kind, item)
        return False

    # ---- when
    def filed(self, kind: str, items: list[int]) -> None:
        """A download was filed: look which subtitles came with it, and for what is missing."""
        if not self.automatic()[kind] or not self.sites.saved():
            return
        now = time.time()
        for item in items:
            self.store.run("INSERT INTO subtitle_hunts (kind,item,video,since,next) VALUES (?,?,'',?,?) ON CONFLICT(kind,item) DO UPDATE SET since=excluded.since, next=excluded.next, tries=0, library=0", kind, item, now, now)
        self.look()

    def look(self) -> None:
        """Starts what is due. Episodes of one series go together. When nothing else goes on, the next one of the library."""
        if not self.sites.saved() or not self.sites.awake():
            return
        busy = {(j.kind, i) for j in self.jobs if j.running for i in j.items}
        groups: dict[tuple, list[int]] = {}
        for h in self.store.all("SELECT * FROM subtitle_hunts WHERE next<=? AND library=0 ORDER BY since, item", time.time()):
            if (h["kind"], h["item"]) in busy or not self.automatic()[h["kind"]]:
                continue
            up = self.store.one("SELECT e.series_id id, s.title FROM episodes e JOIN series s ON s.id=e.series_id WHERE e.id=?" if h["kind"] == "series" else "SELECT id, title FROM films WHERE id=?", h["item"])
            if not up:
                self.store.run("DELETE FROM subtitle_hunts WHERE kind=? AND item=?", h["kind"], h["item"])
                continue
            groups.setdefault((h["kind"], up["id"], up["title"]), []).append(h["item"])
        for (kind, id, title), items in groups.items():
            self.begin(kind, id, title, items, automatic=True)
        self.next_of_library()

    def next_of_library(self) -> None:
        """One at a time, and only one other release at a time: new downloads never wait behind more than one of these."""
        if not (self.store.get("subtitle_library") or {}).get("on") or any(j.running for j in self.jobs) or self.borrow.list():
            return
        if not [k for k in self.sites.awake() if k != "opensubtitles" or self.share_left()]:
            return
        for h in self.store.all("SELECT * FROM subtitle_hunts WHERE library=1 AND next<=? ORDER BY next, since", time.time()):
            up = self.store.one("SELECT e.series_id id, s.title FROM episodes e JOIN series s ON s.id=e.series_id WHERE e.id=?" if h["kind"] == "series" else "SELECT id, title FROM films WHERE id=?", h["item"])
            if up:
                self.begin(h["kind"], up["id"], up["title"], [h["item"]], automatic=True)
                return
            self.store.run("DELETE FROM subtitle_hunts WHERE kind=? AND item=?", h["kind"], h["item"])

    def count(self, site: str) -> dict[str, int]:
        """How many were downloaded, also those that didn't fit: for the site they count as well."""
        r = self.store.one("SELECT COALESCE(SUM(n), 0) total, COALESCE(SUM(n) FILTER (WHERE day=?), 0) today FROM subtitle_counts WHERE site=?", time.strftime("%Y-%m-%d"), site)
        return {"today": r["today"], "total": r["total"]}

    async def keep(self) -> None:
        self.go_on()
        while True:
            try:
                await self.borrow.follow(self.ended)
                self.look()
                await self.read_more()
            except Exception as e:              # this loop must never end
                note.failed("subtitles, unexpected", e)
            await asyncio.sleep(60)

    def ended(self, loan: dict, why: str) -> None:
        """Another release is there, or it won't come. Either way the search goes on."""
        if any(j.running and j.kind == loan["kind"] and loan["item"] in j.items for j in self.jobs):
            return                          # the next round then
        if why:
            self.borrow.give_back(loan)
        bad = self.store.one("SELECT id FROM subtitle_bad WHERE kind=? AND item=? AND language IN ('nl','en') AND instead='' ORDER BY id DESC", loan["kind"], loan["item"])
        self.begin(loan["kind"], loan["title"], loan["label"], [loan["item"]], automatic=bool(loan["automatic"]), more=bool(loan["more"]), loan=loan | {"why": why}, bad=bad["id"] if bad else 0, before=self.take_over(loan))

    def kept(self, rows: list[dict]) -> list[Job]:
        """Searches out of the history. Those at hand are the same ones, so that a change shows right away."""
        at_hand = {j.number: j for j in self.jobs}
        return [at_hand.get(r["id"]) or Job(**json.loads(r["body"]) | {"number": r["id"]}) for r in rows]

    @staticmethod
    def waits(job: Job, over) -> bool:
        """Says of the videos for which over holds that they no longer wait for another release. Says whether one did."""
        rows = [r for r in job.rows if r.get("result", "").endswith(BORROWING) and over(r["item"])]
        for r in rows:
            r["result"] = r["result"].replace(BORROWING, WENT_ON)
        return bool(rows)

    def take_over(self, loan: dict) -> list[str]:
        """The entry that started this download makes way for the one that goes on, which starts with its steps: one search stays
        one entry. One by hand in the meantime that also waited for it only says that it went on."""
        before, started = [], f"Downloading for its subtitles: {loan['release']} ("
        for j in self.kept(self.store.all("SELECT * FROM subtitle_jobs WHERE json_extract(body,'$.kind')=? AND json_extract(body,'$.id')=? ORDER BY id", loan["kind"], loan["title"])):
            mine = [r for r in j.rows if r["item"] == loan["item"] and r.get("result", "").endswith(BORROWING) and any(x.startswith(started) for x in r["steps"])]
            if mine:
                before = mine[-1]["steps"]
                j.rows = [r for r in j.rows if r not in mine]
            if self.waits(j, lambda item: item == loan["item"]) or mine:
                self.save(j)
        return before

    async def by_hand(self, kind: str, id: int, season: int | None = None, episode: int | None = None, timing: bool = False, speech: bool = False) -> None:
        if not (timing or speech) and not self.sites.saved():
            raise ConnectorError("Connect OpenSubtitles or SubDL first, under Settings, Subtitles.")
        if kind == "film":
            f = self.films.one(id)
            items, label = [id] if f["file"] else [], f["title"]
        else:
            s = self.series.one(id)
            items = [e["id"] for e in self.series.parts(id) if e["file"] and (e["id"] == episode if episode else e["season"] == season)]
            label = s["title"]
        if not items:
            raise ConnectorError("There is no file to find subtitles for.")
        if speech and len(items) > 1:
            raise ConnectorError("Test one episode at a time.")
        self.begin(kind, id, label, items, automatic=False, more=kind == "film" or bool(episode), timing=timing, speech=speech)

    async def look_at(self, id: int) -> dict | None:
        """The subtitles of a film. Also of one that Radarr takes care of, when its file is known here."""
        f = self.store.one("SELECT 1 FROM films WHERE id=? AND file IS NOT NULL", id)
        if not f:
            return None
        video = self.films.root / self.films.one(id)["file"]["path"]
        found = await asyncio.to_thread(lambda: tracks.look(video) if video.is_file() else None)
        return found and self.mark("film", id, video, found)

    # ---- a bad one
    def mark(self, kind: str, item: int, video: Path, there: dict) -> dict:
        """Says of the built-in ones which you called bad. They stay in the video, but don't count any more."""
        bad = {x["track"] for x in self.store.all("SELECT track, size FROM subtitle_bad WHERE kind=? AND item=? AND track IS NOT NULL", kind, item) if video.is_file() and x["size"] == video.stat().st_size}
        if bad and there["built_in"]:
            there = there | {"built_in": [x | {"bad": True} if i in bad else x for i, x in enumerate(there["built_in"])]}
        if video.is_file():
            have = {x["language"].split("-")[0] for x in [*(there["built_in"] or []), *there["separate"]] if not x["image"] and not x["forced"] and not x.get("bad")}
            self.store.run(f"INSERT OR REPLACE INTO subtitle_have (kind,item,file,nl,en,created) SELECT ?,id,{FILE},?,?,? FROM {TABLE[kind]} WHERE id=? AND file IS NOT NULL", kind, "nl" in have, "en" in have, time.time(), item)
        return there

    # ---- on the posters
    def have(self, kind: str) -> dict[int, list[str]]:
        """The languages with text for each film, and for a series only when every episode that is here has it."""
        rows = self.store.all(f"SELECT {'series_id' if kind == 'series' else 'v.id'} id, MIN(COALESCE(h.nl,0)) nl, MIN(COALESCE(h.en,0)) en FROM {TABLE[kind]} v LEFT JOIN subtitle_have h ON h.kind=? AND h.item=v.id AND h.file={FILE.replace('(file', '(v.file')} WHERE v.file IS NOT NULL GROUP BY 1", kind)
        return {r["id"]: [x for x in ("nl", "en") if r[x]] for r in rows if r["nl"] or r["en"]}

    async def read_more(self, most: int = 30) -> None:
        """Looks into some videos that weren't looked into yet, and after a week again. A few at a time, for the disk."""
        for kind, engine in (("film", self.films), ("series", self.series)):
            if not engine:
                continue
            for r in self.store.all(f"SELECT v.id, json_extract(v.file,'$.path') path FROM {TABLE[kind]} v LEFT JOIN subtitle_have h ON h.kind=? AND h.item=v.id AND h.file={FILE.replace('(file', '(v.file')} WHERE v.file IS NOT NULL AND COALESCE(h.created,0)<? ORDER BY COALESCE(h.created,0), v.id DESC", kind, time.time() - 7 * 24 * HOUR):
                if most <= 0 or engine.disk.locked() or any(j.running for j in self.jobs):
                    return
                if (kind, r["id"], r["path"]) in self.absent:
                    continue
                video = engine.root / r["path"]
                most -= 1
                there = await asyncio.to_thread(lambda: tracks.look(video) if video.is_file() else None)
                if there:
                    self.mark(kind, r["id"], video, there)
                else:
                    self.absent.add((kind, r["id"], r["path"]))
                await asyncio.sleep(PAUSE)

    def reported(self) -> list[dict]:
        rows = self.store.all("SELECT * FROM subtitle_bad ORDER BY id DESC LIMIT 200")
        return [{k: r[k] for k in ("id", "created", "label", "release", "language", "file", "name", "reason", "instead", "result")} | {"site": LABELS.get(r["found"].split(":")[0], ""), "built_in": r["track"] is not None} for r in rows]

    async def bad(self, kind: str, id: int, episode: int | None, reason: str, file: str | None = None, track: int | None = None) -> bool:
        """Puts it in the bin, never takes it again for this video and looks for another. Says whether that search has started."""
        if kind == "series" and not any(e["id"] == episode for e in self.series.parts(id)):
            raise ConnectorError("There is no file to find subtitles for.")
        item = episode if kind == "series" else id
        want = await self.about(kind, item)
        if any(j.running and j.kind == kind and item in j.items for j in self.jobs):
            raise ConnectorError("Thuisbios is already looking for these subtitles.")

        def work() -> dict:
            there = tracks.look(want.video)
            x = next((x for x in there["separate"] if x["file"] == file), None) if file else there["built_in"][track] if track is not None and track < len(there["built_in"] or []) else None
            if not x:
                raise ConnectorError("This subtitle is no longer there.")
            text, gone = "", []
            if file:
                p = want.video.parent / file
                if p.suffix.lower() in lines.WITH_TEXT:
                    try:
                        text = words(lines.of_file(p))
                    except (tracks.Unreadable, OSError):
                        pass
                gone = [str(files.to_bin(q, want.root).relative_to(want.root)) for q in ((p.with_suffix(".idx"), p.with_suffix(".sub")) if p.suffix.lower() == ".idx" else (p,)) if q.is_file()]
            return {"language": x["language"].split("-")[0], "words": text, "bin": gone}
        async with want.engine.disk:
            try:
                x = await asyncio.to_thread(work)
            except OSError as e:
                raise ConnectorError(f"The subtitle can't be moved to the bin: {e.strerror or e}") from None
        path = str((want.video.parent / file).relative_to(want.root)) if file else ""
        from_ = file and self.store.one("SELECT found, name FROM subtitle_seen WHERE video=? AND file=?", self.where(want), path) or {"found": "", "name": ""}
        number = self.store.run("INSERT INTO subtitle_bad (created,kind,item,label,video,size,release,track,file,bin,language,found,name,words,reason) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", time.time(), kind, item, want.label, self.where(want), want.video.stat().st_size,
                                want.release, None if file else track, path, json.dumps(x["bin"]), x["language"], from_["found"], from_["name"], x["words"], reason).lastrowid
        note("subtitles: bad one reported", report=number, video=want.label, release=want.release, language=x["language"], reason=reason, file=file or f"built in, number {track + 1}", site=from_["found"], name=from_["name"], bin=x["bin"])
        want.engine.note(want.label, "Bad subtitle reported", f"{REASONS[reason]}: {file or 'built in'}")
        await self.tell_all(want)
        self.ready(kind)
        if x["language"] not in LANGUAGE or not self.sites.saved():
            return False
        self.begin(kind, id, want.label, [item], automatic=False, more=True, only=x["language"], bad=number)
        return True

    async def not_bad(self, number: int) -> None:
        """It was fine after all: back beside the video, and it may be chosen again."""
        r = self.store.one("SELECT * FROM subtitle_bad WHERE id=?", number)
        if not r:
            raise ConnectorError("This report is no longer in the list.")
        want = await self.about(r["kind"], r["item"])
        back = ""
        if r["track"] is None:
            old = Path(r["file"])

            def work() -> str:
                inside = [want.root / p for p in json.loads(r["bin"])]
                if not inside or not all(p.is_file() for p in inside):
                    raise ConnectorError("This subtitle is no longer in the bin.")
                if self.where(want) != r["video"]:
                    raise ConnectorError("There is another video now, so this subtitle doesn't belong to it.")
                before = {*files.beside(want.video)}
                tag = re.sub(r"^\.?\d*\.?", "", old.stem[len(want.video.stem):])
                files.place_more([(p, tag) for p in inside], want.video, want.root, True)
                new = sorted({*files.beside(want.video)} - before)
                return str(new[0].relative_to(want.root)) if new else ""
            async with want.engine.disk:
                try:
                    back = await asyncio.to_thread(work)
                except (files.ImportProblem, OSError) as e:
                    raise ConnectorError(f"The subtitle can't be placed: {e}") from None
            if r["found"]:
                self.store.run("INSERT OR REPLACE INTO subtitle_seen (video,found,file,created,name) VALUES (?,?,?,?,?)", r["video"], r["found"], back, time.time(), r["name"])
        self.store.run("DELETE FROM subtitle_bad WHERE id=?", number)
        note("subtitles: not bad after all", report=number, video=r["label"], file=back or r["file"])
        await self.tell_all(want)
        self.ready(r["kind"])

    # ---- the work
    async def about(self, kind: str, item: int) -> Wanted:
        if kind == "film":
            f = self.films.one(item)
            if not f["file"]:
                raise ConnectorError("There is no file to find subtitles for.")
            want = Wanted(kind, item, f"{f['title']} ({f['year']})" if f["year"] else f["title"], f["title"], self.films.root / f["file"]["path"], self.films.root, f["file"].get("release") or "", f["year"], f["imdb"], f["tmdb"], engine=self.films)
        else:
            e = self.store.one("SELECT series_id FROM episodes WHERE id=?", item)
            e = e and next((x for x in self.series.parts(e["series_id"]) if x["id"] == item), None)
            if not e or not e["file"]:
                raise ConnectorError("There is no file to find subtitles for.")
            s = self.series.one(e["series_id"])
            if s["id"] not in self.imdb:
                try:
                    show = await self.series.guide.maze(f"/shows/{s['maze']}") or {} if s["maze"] else {}
                    self.imdb[s["id"]] = (show.get("externals") or {}).get("imdb") or self.series.imdb_kept(s)
                except ConnectorError:          # by name works as well
                    pass
            want = Wanted(kind, item, f"{s['title']} S{e['season']:02}E{e['number']:02}", s["title"], self.series.root / e["file"]["path"], self.series.root, e["file"].get("release") or "", s["year"], self.imdb.get(s["id"], ""), None, e["season"], e["number"], self.series)
        want.release = want.release or want.video.name
        if not want.video.is_file():
            raise ConnectorError("The video can't be found on the disk.")
        return want

    async def hunt(self, want: Wanted, step, more: bool, automatic: bool) -> tuple[bool, str]:
        there = self.mark(want.kind, want.item, want.video, await asyncio.to_thread(tracks.look, want.video))
        every = [x for x in [*(there["built_in"] or []), *there["separate"]] if not x["forced"] and not x.get("bad")]
        # pictures of text (PGS and VobSub) don't count: they can't be timed, and show badly
        full = lambda language: [x for x in every if x["language"].split("-")[0] == language and not x["image"]]
        have = sorted({x["language"].split("-")[0] for x in every if x["language"] and not x["image"]}, key=lambda x: (x != "nl", x != "en", x))
        step(f"Already there: {', '.join(have).upper()}." if have else "There are no subtitles with text yet.")
        if any(x["image"] for x in every):
            step("Subtitles that are pictures don't count.")
        want.left = [x for x in BOTH if not full(x)]
        if want.only == "en":
            ask = ["en"]
        elif want.only == "nl":
            ask = [x for x in want.left if x == "en"] + ["nl"]
        else:           # only what is missing, and by hand another Dutch one when nothing is
            ask = want.left[:] or (["nl"] if more else [])
        if not ask:
            return True, ALREADY
        again = bool(full("nl"))
        added: list[str] = []
        good: lines.Said | None = None          # what everything is timed with
        borrowing = asked = False

        async def reference() -> lines.Said:
            nonlocal good
            if good is None:
                good = await self.lines_of(want, step, self.distrusted(want))
                # a file beside a video that has nothing built in: only the sound can tell whether it is in time
                if good and want.timed_to.get("file") and not want.timed_to.get("compared"):
                    good = await self.against_the_sound(want, good, step)
            return good

        async def take(f: Found, said: lines.Said) -> None:
            nonlocal good
            file = await self.place(want, f, said, step)
            added.append(f.language)
            want.left = [x for x in want.left if x != f.language]
            if f.language == "nl" and not good:     # made for this release: now there is something to time the English one with
                good = said
                want.timed_to = {"language": "nl", "file": Path(file).name, "lines": len(said)}
            elif f.language == "en":          # the Dutch one gets the timing of this one
                before = want.timed_to if want.timed_to.get("lines") else None
                good = said
                want.timed_to = {"language": "en", "file": "", "found": f.key, "names": f.names[:3], "points": f.points, "hash": f.hash, "checked": before}

        def outcome() -> str:
            words = {"en": "English subtitles added.", "nl": "Another Dutch subtitle added." if again else "Dutch subtitles added."}
            return " ".join(words[x] for x in BOTH if x in added)

        if want.loan:
            await self.out_of(want, ask, step, reference, take)
        wanted = lambda: [x for x in ask if x not in added]
        if not wanted():
            return True, outcome()
        mark = await asyncio.to_thread(fingerprint, want.video)
        now = wanted()
        step("Looking for Dutch subtitles." if now == ["nl"] else "Looking for English subtitles." if now == ["en"] else "Looking for English subtitles first, and then for Dutch ones.")
        rows: dict[str, list[Found]] = {}           # what each site has, asked only when its turn comes
        problems: list[str] = []
        resting = lambda: [k for k in self.sites.saved() if k not in self.sites.awake()]

        def held(site: str) -> bool:
            """The library leaves the rest of OpenSubtitles to new downloads."""
            if not want.library or site != "opensubtitles" or self.share_left():
                return False
            if not want.held:
                step("OpenSubtitles is left for new downloads now: the library has had its share for today.")
            want.held = True
            return True

        async def offers(site: str) -> list[Found]:
            if site not in rows:
                rows[site] = []
                left: dict[tuple[str, str], int] = {}
                try:
                    rows[site] = await self.sites.search(site, want, now, mark, left)
                except ConnectorError as e:
                    problems.append(str(e))
                    step(str(e))
                else:
                    count = {x: sum(f.language == x for f in rows[site]) for x in BOTH}
                    step(f"{SITES[site]} has {count['nl']} Dutch." if now == ["nl"] else f"{SITES[site]} has {count['en']} English." if now == ["en"] else f"{SITES[site]} has {count['en']} English and {count['nl']} Dutch.")
                    for (why, language), n in left.items():
                        if language not in now:
                            continue
                        if why == "machine":
                            step(f"Left out, because a machine translated them: {n} {LANGUAGE[language]}.")
                        else:
                            step(f"Left out, because they only cover foreign parts: {n} {LANGUAGE[language]}.")
            return rows[site]

        async def one(language: str) -> tuple[Found, lines.Said] | None:
            nonlocal borrowing, asked
            tries = [TRIES, GUESSES]
            for hi in (False, True):            # those for the hard of hearing only when there is nothing else
                for site in self.sites.order():
                    if site == RELEASE:
                        # a whole release only when the sites could be asked, and one at a time: what comes in has to be looked at first
                        if not hi and not asked and not (automatic and resting()) and not (want.library and not self.share_left()) and not (want.loan and not want.loan["why"]):
                            said = await reference()
                            asked = bool(said) or bool(want.heard)         # once is enough: the indexers count what they are asked
                            if await self.another(want, said, wanted(), step, automatic, more):
                                borrowing = True
                                return None
                        continue
                    if site not in self.sites.awake() or held(site):
                        continue
                    options = [f for f in await offers(site) if f.language == language and f.hi == hi]
                    if options and (new := await self.choose(want, options, await reference(), step, automatic, tries)):
                        return new
            return None
        for site in resting():
            problems.append(f"{SITES[site]} gives no more downloads for now.")
            step(problems[-1])
        for language in wanted():
            nothing = good is not None and not good
            if new := await one(language):
                await take(*new)
                # the English one that had nothing to be timed with, now that the Dutch one is there
                if language == "nl" and nothing and good and "en" in wanted() and (new := await one("en")):
                    await take(*new)
        left = wanted()
        if not left:
            return True, outcome()
        said = [outcome()] if added else []
        if borrowing:
            return False, " ".join(said + [BORROWING])
        if problems and not added and not any(rows.values()) and len(problems) >= len(self.sites.saved()):
            raise ConnectorError(problems[0])
        if (resting() or want.held) and automatic and not (again and left == ["nl"]):
            return False, " ".join(said + ["In line until a site gives downloads again."])
        for language in left:
            if language == "nl" and again:
                said.append("No other Dutch subtitles that fit.")
            elif want.only == language == "en":
                said.append("No other English subtitles that fit.")
            elif any(f.language == language for x in rows.values() for f in x):
                said.append("Found Dutch subtitles, but none that surely fit this video." if language == "nl" else "Found English subtitles, but none that surely fit this video.")
            else:
                said.append("No Dutch subtitles found yet." if language == "nl" else "No English subtitles found yet.")
        return False, " ".join(said)

    def distrusted(self, want: Wanted) -> frozenset[str]:
        """Files that don't time anything, because you called one bad that they may have got their timing from."""
        bad = {r["language"] for r in self.store.all("SELECT language FROM subtitle_bad WHERE kind=? AND item=?", want.kind, want.item)}
        if not bad & {*BOTH}:
            return frozenset()
        placed = self.store.all("SELECT file FROM subtitle_seen WHERE video=? AND file!=''", self.where(want))
        return frozenset(Path(r["file"]).name for r in placed if "en" in bad or re.search(r"\.nl(\.sdh)?\.\w+$", r["file"]))

    async def retime(self, want: Wanted, step) -> tuple[bool, str]:
        """Aligns the Dutch files beside the video again. The old one goes to the bin."""
        there = await asyncio.to_thread(tracks.look, want.video)
        mine = [x["file"] for x in there["separate"] if x["language"].split("-")[0] == "nl" and not x["forced"] and x["file"].lower().endswith(".srt")]
        if not mine:
            return False, "There is no Dutch srt file beside this video."
        good = await self.lines_of(want, step, self.derived(want, {x["file"] for x in there["separate"] if x["language"].split("-")[0] == "nl"}) | self.distrusted(want))
        if not good:
            return False, "There is nothing in the video to compare the timing with."
        done = same = 0
        if (name := want.timed_to.get("file", "")).lower().endswith(".srt") and want.timed_to.get("moved", 0) >= align.NEAR:
            path = want.video.parent / name
            note("subtitles: reference file corrected", file=name, moved=want.timed_to["moved"], bin=await self.swap(want, path, lines.to_srt(good).encode()))
            step(f"The file that the timing is taken from is corrected too: {name}")
        for name in mine:
            path = want.video.parent / name
            step(f"Aligning again: {name}")
            try:
                data = await asyncio.to_thread(path.read_bytes)
            except OSError:
                data = b""
            # from the download itself when that is known, so that an earlier mistake doesn't count
            old = self.store.one("SELECT body FROM subtitle_reports WHERE kind=? AND item=? AND made=? ORDER BY id DESC", want.kind, want.item, hashlib.sha256(data).hexdigest())
            said = [tuple(x) for x in json.loads(zlib.decompress(old["body"]))["original"]] if old else lines.of_bytes(data)
            placed = await self.timed(want, Found("file", name, "nl", [name]), said, good, step) if len(said) >= LEAST else None
            if not placed:
                step("Its timing doesn't fit this video.")
                continue
            done += 1
            text = lines.to_srt(placed.lines).encode()
            if text == data:
                step("The same result as what was there, so nothing has changed.")
                same += 1
                continue
            gone = await self.swap(want, path, text)
            note("subtitles: aligned again", file=str(path.relative_to(want.root)), bin=gone)
        return (True, "Aligned again, with the same result. Nothing has changed.") if done and done == same else (True, "Dutch subtitles aligned again.") if done else (False, "Not aligned: too little of it surely fits this video.")

    async def listen_test(self, want: Wanted, step) -> tuple[bool, str]:
        """Whether the sound of this video is enough to check the timing of a subtitle with, tried with one that is right.
        Changes nothing."""
        good = await self.lines_of(want, step, self.distrusted(want))
        known = spoken(good)
        if len(known) < LEAST:
            return False, "There is nothing in the video to compare the timing with."
        step("Listening to the sound. That takes a few minutes for a film.")
        shown = 0.0

        def going(part: float) -> None:
            nonlocal shown
            if part - shown >= .02:
                shown = part
                step(f"Listening to the sound: {part:.0%}.", True)
        try:
            heard = await speech.listen(want.video, going)
        except speech.Deaf as e:
            return False, DEAF[e.args[0]]
        share = sum(b - a for a, b in heard["speech"]) / heard["length"]
        step(f"Listened in {round(heard['took'])} seconds, {round(heard['reading'])} of them reading the file. Somebody speaks {round(share * 100)}% of the time.", True)
        other = await asyncio.to_thread(self.something_else, want)
        rows = await asyncio.to_thread(speech.trial, known, heard["speech"], heard["length"], [(other[0], spoken(other[1]))] if other else [])
        for x in rows:
            if x["kind"] == "own":
                if x["what"] == "none":
                    step(f"Passed, as it is: {x['good']}% of the lines within half a second." if x["passed"] else f"Failed, as it is: {x['good']}% of the lines within half a second." if x["sure"] else "Failed, as it is: too unsure, so it would not be used.")
                elif x["sure"]:
                    step(f"Passed, {BROKEN[x['what']]}: {x['good']}% of the lines within half a second." if x["passed"] else f"Failed, {BROKEN[x['what']]}: {x['good']}% of the lines within half a second.")
                else:
                    step(f"Failed, {BROKEN[x['what']]}: too unsure, so it would not be used.")
            elif x["what"]:
                step(f"Passed: the subtitle of {x['what']} was refused." if x["passed"] else f"Failed: the subtitle of {x['what']} was not refused.")
            else:
                step("Passed: a subtitle read from back to front was refused." if x["passed"] else "Failed: a subtitle read from back to front was not refused.")
        about = {"video": want.video.name, "track": heard["track"], "size": heard["size"], "length": heard["length"], "took": heard["took"], "reading": heard["reading"], "recognising": heard["recognising"], "timed_to": want.timed_to, "rows": rows}
        note("subtitles: speech test", speech=round(share, 2), lines=len(known), **about)
        # also in the timing report, with when somebody spoke and when the lines were, to find out afterwards why a test failed
        times = lambda some: [[round(a, 2), round(b, 2)] for a, b in some]
        self.keep_report(want, about | {"speech_test": True, "label": want.label, "lines": times(known), "speech": times(heard["speech"]), "heard": heard["heard"]}, "speech")
        right = rows[0]["passed"]
        refused = all(x["passed"] for x in rows if x["kind"] == "other")
        repaired = [x for x in rows if x["kind"] == "own" and x["what"] != "none"]
        fixed = sum(x["passed"] for x in repaired)
        if not right:
            return False, "Speech check: the timing of this video wasn't found."
        if not refused:
            return False, "Speech check: a subtitle of something else wasn't refused."
        if fixed < len(repaired):
            return False, f"Speech check: right as it is, but only {fixed} of {len(repaired)} broken ones were repaired."
        return True, "Speech check: it works for this video."

    def something_else(self, want: Wanted) -> tuple[str, lines.Said] | None:
        """The subtitle of another film or series that is built into its video, to see that it is refused."""
        mine = self.store.one("SELECT series_id id FROM episodes WHERE id=?", want.item) if want.kind == "series" else {"id": want.item}
        rows = []
        if self.films:
            rows += [("film", r["id"], r["title"], self.films.root / r["path"]) for r in self.store.all("SELECT id, title, json_extract(file,'$.path') path FROM films WHERE file IS NOT NULL ORDER BY added DESC")]
        if self.series:
            rows += [("series", r["series_id"], r["title"], self.series.root / r["path"]) for r in self.store.all("SELECT e.series_id, s.title, json_extract(e.file,'$.path') path FROM episodes e JOIN series s ON s.id=e.series_id WHERE e.file IS NOT NULL ORDER BY e.id DESC")]
        for kind, title_id, title, video in [x for x in rows if (x[0], x[1]) != (want.kind, mine and mine["id"])][:OTHERS]:
            if not video.is_file():
                continue
            # only what is read in no time: the lines that the index of the video knows, or a file beside it
            for _, said in lines.witnesses(video):
                if len(said) >= OTHER_LINES:
                    return title, said
            for x in tracks.separate(video):
                if not x["image"] and not x["forced"] and Path(x["file"]).suffix.lower() in lines.WITH_TEXT:
                    try:
                        said = lines.of_file(video.parent / x["file"])
                    except tracks.Unreadable:
                        continue
                    if len(said) >= OTHER_LINES:
                        return title, said
        return None

    def derived(self, want: Wanted, names: set[str]) -> frozenset[str]:
        """These files, and those that got their timing from one of them: none of those says anything about these."""
        rows = self.store.all("SELECT file, source FROM subtitle_seen WHERE video=? AND source!=''", self.where(want))
        out = set(names)
        for _ in rows:
            out |= {Path(r["file"]).name for r in rows if r["source"] in out}
        return frozenset(out)

    async def swap(self, want: Wanted, path: Path, text: bytes) -> str:
        """Another content for a file. The old one goes to the bin."""
        def work() -> str:
            fresh = path.with_name(f".{path.name}.partial")
            try:
                fresh.write_bytes(text)
                shutil.copymode(path, fresh)
                gone = files.to_bin(path, want.root)
            except OSError:
                fresh.unlink(missing_ok=True)
                raise
            fresh.rename(path)
            return str(gone.relative_to(want.root))
        async with want.engine.disk:
            try:
                return await asyncio.to_thread(work)
            except OSError as e:
                raise ConnectorError(f"The subtitle can't be placed: {e.strerror or e}") from None

    def report(self, want: Wanted, f: Found, said: lines.Said, good: lines.Said, fit: align.Fit | None, placed: match.Placed | None) -> None:
        """Everything about one alignment, also one that was refused, to find out afterwards why a line is where it is."""
        short = lambda rows: [[round(a, 3), round(b, 3), text] for a, b, text in rows]
        body = {"video": want.video.name, "label": want.label, "release": want.release, "found": f.key, "names": f.names[:3], "language": f.language,
                "used": bool(placed and placed.fits), "fit": fit and {"speed": fit.speed, "parts": fit.parts, "score": fit.score, "weakest": fit.weakest},
                "placed": placed and {k: getattr(placed, k) for k in ("sure", "weakest", "own", "along", "split", "most")},
                "timed_to": want.timed_to, "original": short(said), "reference": short(good), "lines": [why | {"now": short(made)} for why, made in zip(placed.why, placed.made)] if placed else []}
        made = hashlib.sha256(lines.to_srt(placed.lines).encode()).hexdigest() if placed and placed.fits else ""
        self.keep_report(want, body, made)

    def keep_report(self, want: Wanted, body: dict, made: str) -> None:
        body = {"time": time.strftime("%Y-%m-%d %H:%M:%S"), "version": os.environ.get("HUISBIOS_VERSION", "unknown")} | body
        self.store.run("INSERT INTO subtitle_reports (created,kind,item,made,body) VALUES (?,?,?,?,?)", time.time(), want.kind, want.item, made, zlib.compress(json.dumps(body, ensure_ascii=False).encode()))
        self.store.run("DELETE FROM subtitle_reports WHERE id NOT IN (SELECT id FROM subtitle_reports ORDER BY id DESC LIMIT ?)", REPORTS)

    def reports(self, kind: str | None = None, id: int | None = None, most: int = 20) -> str:
        """The last ones, each on a line of its own."""
        items = None if kind is None else {id} if kind == "film" else {e["id"] for e in self.series.parts(id)}
        rows = [r["id"] for r in self.store.all("SELECT id, kind, item FROM subtitle_reports ORDER BY id DESC") if items is None or r["kind"] == kind and r["item"] in items][:most]
        return "".join(zlib.decompress(self.store.one("SELECT body FROM subtitle_reports WHERE id=?", i)["body"]).decode() + "\n" for i in rows)

    async def lines_of(self, want: Wanted, step, without: frozenset[str] = frozenset()) -> lines.Said:
        step("Reading the subtitles in the video.")
        started = shown = time.monotonic()

        def going(part: float) -> None:
            nonlocal shown
            now = time.monotonic()
            if now - started > LONG:
                raise lines.TooLong
            if now - shown > 2:
                shown = now
                step(f"Reading the subtitles in the video, all of it because it has no index of them: {part:.0%}.", True)
        try:
            there = self.mark(want.kind, want.item, want.video, await asyncio.to_thread(tracks.look, want.video))
            skip = frozenset(i for i, x in enumerate(there["built_in"] or []) if x.get("bad"))
            # what took long is kept, for as long as nothing changes that is read here: beside the video that is English, and another
            # language only when there is nothing else, which is read in no time and so not kept
            at, english = want.video.stat(), {x["file"] for x in there["separate"] if x["language"].startswith("en")}
            state = json.dumps([3, at.st_size, at.st_mtime, sorted(skip), sorted((x.name, x.stat().st_mtime) for x in files.beside(want.video) if x.name in english - without), sorted(without)])
            if kept := self.store.one("SELECT language, said FROM subtitle_lines WHERE video=? AND state=?", self.where(want), state):
                kept_ = json.loads(kept["said"])
                good, want.timed_to = [tuple(x) for x in kept_["said"]], kept_["timed_to"]
                step(f"This video was read before: {len(good)} lines ({kept['language'].upper() or '?'}).")
                if file := want.timed_to.get("file"):
                    step(f"Timing taken from the file beside the video: {file}")
                return good
            language, good, file = await asyncio.to_thread(lines.for_timing, want.video, LEAST, skip, going, without)
            read = len(good)
            language, good = await self.checked(want, language, good, file, skip, step)
            if time.monotonic() - started > SLOW and good and (not file or file in english):
                self.store.run("INSERT OR REPLACE INTO subtitle_lines VALUES (?,?,?,?,?)", self.where(want), state, language, json.dumps({"said": good, "timed_to": want.timed_to}), time.time())
                self.store.run("DELETE FROM subtitle_lines WHERE created<?", time.time() - 60 * 24 * HOUR)
        except tracks.Unreadable:
            return []
        except lines.TooLong:
            note("subtitles: reading the video took too long", video=want.video.name, size=want.video.stat().st_size)
            step(f"Stopped reading after {LONG // 60} minutes. Only subtitles made for this release can be used now.")
            return []
        note("subtitles: read the video", video=want.video.name, size=want.video.stat().st_size, seconds=round(time.monotonic() - started, 1), lines=len(good))
        if read and not file:
            step(f"Took the text out of the video: {read} lines ({language.upper()}).")
        return good

    async def checked(self, want: Wanted, language: str, good: lines.Said, file: str, skip: frozenset[int], step) -> tuple[str, lines.Said]:
        """What others are going to be timed with, compared with what is in the video itself. A file beside it can be of another
        release, and then everything that is timed with it would be wrong in the same way. Without words there are still the pictures."""
        # text in the video itself is trusted
        seen = [] if good and not file else [x for x in await asyncio.to_thread(lines.witnesses, want.video, skip) if len(x[1]) >= max(LEAST, len(good) // 4)]
        want.timed_to = {"language": language, "file": file, "lines": len(good), "compared": [[x, len(said)] for x, said in seen]}
        if file and (row := self.store.one("SELECT found, name FROM subtitle_seen WHERE video=? AND file=?", self.where(want), str((want.video.parent / file).relative_to(want.root)))):
            want.timed_to |= {"found": row["found"], "names": [row["name"]]}
        if not good:
            if not seen:
                return "", []
            language, good = seen[0]
            step(f"There is no text to compare with, but there are pictures: {len(good)} lines ({language.upper()}). Their times are used.")
            want.timed_to |= {"language": language, "lines": len(good), "pictures": True}
        elif not seen:
            if file:
                step(f"Timing taken from the file beside the video: {file}")
                step("Nothing in the video itself can say whether that file is in time.")
        elif found := await asyncio.to_thread(align.check, good, seen):
            better, moved, by = found
            want.timed_to |= {"moved": round(moved, 2), "checked": by}
            step(f"Timing taken from the file beside the video: {file}")
            if moved >= align.NEAR:
                good = better
                step(f"That file was up to {moved:.1f} seconds off from the video. That is corrected first.")
        else:
            language, good = seen[0]
            want.timed_to |= {"language": language, "lines": len(good), "refused": True}
            step(f"This file beside the video doesn't fit it, so it isn't used: {file}")
        note("subtitles: timed with", video=want.video.name, **want.timed_to)
        return language, good

    async def another(self, want: Wanted, good: lines.Said, languages: list[str], step, automatic: bool, more: bool) -> bool:
        """Downloads another release that has the missing subtitles, to take only those. That takes a while, so it goes on later."""
        if not self.borrow.setup()["on"]:
            return False
        if self.borrow.under_way(want.kind, want.item):
            step("Another release is still being downloaded for its subtitles.")
            return True
        if not good and not await self.listening(want, step):
            step("There is nothing to time the subtitles of another release with.")
            return False
        try:
            rows = await self.borrow.offers(want, languages)
        except ConnectorError as e:
            step(str(e))
            return False
        known = {x["found"] for x in self.store.all("SELECT found FROM subtitle_seen WHERE video=? UNION SELECT found FROM subtitle_bad WHERE kind=? AND item=?", self.where(want), want.kind, want.item)}
        # one of the same release has the same subtitles
        rows = [r for r in rows if f"{RELEASE}:{r['title']}" not in known and fits(want.release, [r["title"]]) < 3]
        step(f"Other releases with these subtitles, not too large: {len(rows)}.")
        title = want.item if want.kind == "film" else self.store.one("SELECT series_id FROM episodes WHERE id=?", want.item)["series_id"]
        for r in rows[:3]:
            try:
                await self.borrow.start(want, title, r, automatic, more)
            except ConnectorError as e:
                step(str(e))
                continue
            self.store.run("INSERT INTO subtitle_counts VALUES (?,?,1) ON CONFLICT(site,day) DO UPDATE SET n=n+1", RELEASE, time.strftime("%Y-%m-%d"))
            step(f"Downloading for its subtitles: {r['title']} ({r['size'] / 1024 ** 3:.1f} GB)")
            return True
        return False

    async def out_of(self, want: Wanted, languages: list[str], step, reference, take) -> None:
        """Takes the subtitles that are asked for out of the other release, with their timing repaired. English first."""
        loan = want.loan
        self.remember(self.where(want), Found(RELEASE, loan["release"], "", [loan["release"]]), "")       # not this one again
        if loan["why"]:
            step(f"The other release didn't come in: {loan['why']}")
            return
        step(f"The other release is there: {loan['release']}")
        found = await asyncio.to_thread(self.borrow.read, Path(loan["source"]), loan["release"], languages)
        bad = {x["words"] for x in self.store.all("SELECT words FROM subtitle_bad WHERE kind=? AND item=?", want.kind, want.item)}
        for language in BOTH:
            if language not in found:
                continue
            if not found[language]:
                step("It has no Dutch subtitles with text." if language == "nl" else "It has no English subtitles with text.")
            for hi, said in found[language][:TRIES]:
                f = Found(RELEASE, loan["release"] if language == "nl" else f"{loan['release']} (English)", language, [loan["release"]], hi=hi)
                good = await reference()
                why = await self.wrong(f, said, bad)
                if not why and good:
                    if new := await self.timed(want, f, said, good, step):
                        await take(f, new.lines)
                        break
                    why = "Its timing doesn't fit this video."
                elif not why:
                    new, why = await self.unreferenced(want, f, said, step)
                    if new is not None:
                        await take(f, new)
                        break
                step(why)

    # ---- the sound, for a video with nothing built in to compare with
    async def listening(self, want: Wanted, step) -> dict | None:
        """When somebody speaks in this video, listened to once and kept. Nothing when that can't be used."""
        if want.heard is not None:
            return want.heard or None
        want.heard = {}
        if want.video.suffix.lower() not in speech.FORMATS:
            return None
        at = want.video.stat()
        state = f"{at.st_size}:{at.st_mtime}"
        if kept := self.store.one("SELECT body FROM subtitle_speech WHERE video=? AND state=?", self.where(want), state):
            heard = json.loads(zlib.decompress(kept["body"]))
            step("The sound of this video was listened to before.")
        else:
            step("Listening to the sound, to see when somebody speaks. That takes a few minutes for a film.")
            shown = 0.0

            def going(part: float) -> None:
                nonlocal shown
                if part - shown >= .02:
                    shown = part
                    step(f"Listening to the sound: {part:.0%}.", True)
            try:
                heard = await speech.listen(want.video, going)
            except speech.Deaf as e:
                note("subtitles: listening failed", video=want.video.name, why=e.args[0])
                step(DEAF[e.args[0]])
                return None
            step(f"Listened in {round(heard['took'])} seconds.", True)
            note("subtitles: listened", video=want.video.name, track=heard.get("track"), length=heard["length"], took=heard["took"], reading=heard.get("reading"))
            self.store.run("INSERT OR REPLACE INTO subtitle_speech VALUES (?,?,?,?)", self.where(want), state, zlib.compress(json.dumps(heard).encode()), time.time())
            self.store.run("DELETE FROM subtitle_speech WHERE created<?", time.time() - HEARD)
        heard["speech"] = [tuple(x) for x in heard["speech"]]
        if len(heard["speech"]) < LEAST or sum(b - a for a, b in heard["speech"]) < TALK * heard["length"]:
            step("There is too little talking in this video to check timing with.")
            return None
        want.heard = heard
        return heard

    async def lined_up(self, want: Wanted, said: lines.Said, heard: dict, what: dict) -> tuple[lines.Said, dict]:
        """A subtitle moved to the speech, and how sure that is. Kept in the timing report, to find out afterwards."""
        said = sorted(said)
        times = [x[:2] for x in said]
        moved, about = await asyncio.to_thread(speech.lined_up, times, spoken(said), heard["speech"], heard["length"])
        note("subtitles: matched with the speech", video=want.video.name, **what, **about)
        rounded = lambda some: [[round(a, 2), round(b, 2)] for a, b in some]
        self.keep_report(want, what | {"video": want.video.name, "label": want.label, "speech_used": about, "lines": rounded(times), "speech": rounded(heard["speech"])}, "speech")
        return [(a, b, x[2]) for (a, b), x in zip(moved, said)], about

    async def unreferenced(self, want: Wanted, f: Found, said: lines.Said, step) -> tuple[lines.Said | None, str]:
        """A new subtitle for a video with nothing to compare it with: its lines, or nothing and why not."""
        made = f.points >= 200          # for this release, so it is taken when the sound can't say anything about it
        if f.hash:
            step("Made for this very file, so the timing should be right.")
            return said, ""
        if heard := await self.listening(want, step):
            moved, about = await self.lined_up(want, said, heard, {"found": f.key})
            if about["sure"]:
                if about["off"] <= CLOSE:
                    step("The speech says that its timing is right.")
                    return said, ""
                step(f"Lined up with the speech: moved up to {about['off']:.1f} seconds.")
                return moved, ""
            if made:
                step("The speech couldn't confirm its timing. It is made for this release, so it should be right.")
                return said, ""
            return None, "Its timing can't be checked with the speech."
        if made:
            step("Made for this release, so the timing should be right.")
            return said, ""
        return None, "There is nothing to compare its timing with."

    async def against_the_sound(self, want: Wanted, good: lines.Said, step) -> lines.Said:
        """A file that was beside the video already, before others are timed with it. It is only changed when the speech
        surely says that it is clearly off, and the old one can be put back."""
        file = want.timed_to["file"]
        path = want.video.parent / file
        kept = str(path.relative_to(want.root))
        if self.store.one("SELECT 1 x FROM subtitle_changes WHERE video=? AND file=? AND undone", self.where(want), kept):
            step(f"You put this file back before, so it is left as it is: {file}")
            return good
        if not (heard := await self.listening(want, step)):
            return good
        moved, about = await self.lined_up(want, good, heard, {"file": file})
        if not about["sure"] or about["steady"] < STEADY:
            step("The speech can't say for sure whether that file is in time, so it is left as it is.")
            return good
        if about["off"] <= CLEAR:
            step("The speech says that file is in time.")
            return good
        if path.suffix.lower() != ".srt":
            step(f"That file is up to {about['off']:.1f} seconds off from the speech. Only an srt file is changed, so it is left as it is.")
            return good
        gone = await self.swap(want, path, lines.to_srt(moved).encode())
        self.store.run("INSERT INTO subtitle_changes (created,kind,item,label,video,file,bin,moved) VALUES (?,?,?,?,?,?,?,?)", time.time(), want.kind, want.item, want.label, self.where(want), kept, gone, about["off"])
        note("subtitles: file corrected with the speech", file=kept, moved=about["off"], bin=gone)
        want.engine.note(want.label, "Subtitle timing corrected", file)
        step(f"That file was up to {about['off']:.1f} seconds off from the speech. It is corrected, and you can put the old one back under Settings, Subtitles.")
        want.timed_to |= {"moved": about["off"], "checked": "speech"}
        return moved

    def changed(self) -> list[dict]:
        """Files that the speech corrected, which can still be put back."""
        rows = self.store.all("SELECT id, created, label, file, moved FROM subtitle_changes WHERE NOT undone AND created>? ORDER BY id DESC LIMIT 100", time.time() - files.KEEP_DAYS * 24 * HOUR)
        return [dict(r) for r in rows]

    async def put_back(self, number: int) -> None:
        """The file as it was before the speech corrected it. It is left alone from now on."""
        r = self.store.one("SELECT * FROM subtitle_changes WHERE id=? AND NOT undone", number)
        if not r:
            raise ConnectorError("This change is no longer in the list.")
        want = await self.about(r["kind"], r["item"])
        if any(j.running and j.kind == r["kind"] and r["item"] in j.items for j in self.jobs):
            raise ConnectorError("Thuisbios is already looking for these subtitles.")

        def work() -> None:
            old, now = want.root / r["bin"], want.root / r["file"]
            if not old.is_file():
                raise ConnectorError("This subtitle is no longer in the bin.")
            if self.where(want) != r["video"]:
                raise ConnectorError("There is another video now, so this subtitle doesn't belong to it.")
            if now.is_file():
                files.to_bin(now, want.root)
            old.rename(now)
        async with want.engine.disk:
            try:
                await asyncio.to_thread(work)
            except OSError as e:
                raise ConnectorError(f"The subtitle can't be placed: {e.strerror or e}") from None
        self.store.run("UPDATE subtitle_changes SET undone=1 WHERE id=?", number)
        note("subtitles: put back", video=r["label"], file=r["file"])
        await self.tell_all(want)
        self.ready(r["kind"])

    async def wrong(self, f: Found, said: lines.Said, bad: set[str]) -> str:
        if len(said) < LEAST:
            return "It isn't a full subtitle."
        if words(said) in bad - {""}:
            return "You called this one bad before."
        return "" if await asyncio.to_thread(in_language, said, f.language) else f"It isn't really {LANGUAGE[f.language]}."

    async def timed(self, want: Wanted, f: Found, said: lines.Said, good: lines.Said, step) -> match.Placed | None:
        said = sorted(said)
        fit, placed = await asyncio.to_thread(lambda: align.repair(said, good, f.language == "nl" and in_language(good, "en")))
        about = {"video": want.video.name, "found": f.key, "score": round(fit.score, 2) if fit else None, "weakest": round(fit.weakest, 2) if fit else None} | ({"certain": round(placed.sure, 2), "least_certain": round(placed.weakest, 2)} if placed else {})
        await asyncio.to_thread(self.report, want, f, said, good, fit, placed)
        if not placed or not placed.fits:
            note("subtitles: timing not sure", **about)
            return None
        moved = max(abs(a - x[0]) for (a, _), x in zip(fit.apply([x[:2] for x in said]), said))
        step(f"Timing repaired: moved up to {moved:.1f} seconds." if moved >= .1 else "The timing was right already.")
        if several := placed.own + placed.along:
            step(f"Lines that were off by themselves: {several} of {len(said)}, up to {placed.most:.1f} seconds.")
        if placed.split:
            step(f"Lines split because the rest is said later: {placed.split}.")
        if any(x[2] for x in good):
            step(f"Certain of their place: {placed.sure:.0%} of the lines.")
        note("subtitles: timing", **about, speed=round(fit.speed, 4), moved=round(moved, 2), parts=[[round(said[i][0] * fit.speed + by), round(by, 2)] for i, by in fit.parts], own=placed.own, along=placed.along, split=placed.split, most=round(placed.most, 1))
        return placed

    async def choose(self, want: Wanted, options: list[Found], good: lines.Said, step, automatic: bool, tries: list[int]) -> tuple[Found, lines.Said] | None:
        """The first one that fits, with its timing repaired."""
        path = self.where(want)
        seen = {x["found"]: x["file"] for x in self.store.all("SELECT found, file FROM subtitle_seen WHERE video=?", path)}
        bad = self.store.all("SELECT found, words FROM subtitle_bad WHERE kind=? AND item=?", want.kind, want.item)
        usable, skipped = [], {}
        if not good and any(not f.hash and f.key not in seen for f in options):
            await self.listening(want, step)        # before anything is downloaded that only the sound can check
        for f in options:
            if any(f.key == x["found"] for x in bad):
                why = "bad"
            # one that you have isn't taken twice, and by itself it doesn't download again what didn't fit
            elif (file := seen.get(f.key)) is not None and ((want.root / file).is_file() if file else automatic):
                why = "have" if file else "unfit"
            elif not good and f.points < 200 and not want.heard:      # nothing to compare with, so it has to be made for this release
                why = "other"
            else:
                usable.append(f)
                continue
            skipped[why] = skipped.get(why, 0) + 1
        for why, n in skipped.items():
            name = LANGUAGE[options[0].language]
            step(f"Skipped, because you called them bad: {n} {name}." if why == "bad" else f"Skipped, because you have them already: {n} {name}." if why == "have"
                 else f"Skipped, because they didn't fit this video before: {n} {name}." if why == "unfit" else f"Skipped, because there is nothing to compare the timing with and they aren't made for this release: {n} {name}.")
        for f in usable:
            if tries[0] < 1 or f.site not in self.sites.awake() or want.library and f.site == "opensubtitles" and not self.share_left():
                continue
            guess = not good and f.points < 200             # only the sound can say that this one is right
            if guess and tries[1] < 1:
                continue
            tries[0] -= 1
            name = LANGUAGE[f.language]
            step(f"Downloading from {SITES[f.site]}, {name}: {f.names[0] if f.names else f.id}")
            try:
                said = await self.sites.fetch(f, want)
            except ConnectorError as e:
                step(str(e))
                continue
            if want.library and f.site == "opensubtitles":
                self.store.run("INSERT INTO subtitle_counts VALUES (?,?,1) ON CONFLICT(site,day) DO UPDATE SET n=n+1", SHARED, time.strftime("%Y-%m-%d"))
            why = await self.wrong(f, said, {x["words"] for x in bad})
            if not why and good:
                if new := await self.timed(want, f, said, good, step):
                    return f, new.lines
                why = "Its timing doesn't fit this video."
            elif not why:
                new, why = await self.unreferenced(want, f, said, step)
                if new is not None:
                    return f, new
                if guess:
                    tries[1] -= 1
            step(why)
            self.remember(path, f, "")
        return None

    def where(self, want: Wanted) -> str:
        return f"{want.kind}/{want.video.relative_to(want.root)}"

    def remember(self, path: str, f: Found, file: str, source: str = "") -> None:
        self.store.run("INSERT OR REPLACE INTO subtitle_seen (video,found,file,created,name,source) VALUES (?,?,?,?,?,?)", path, f.key, file, time.time(), (f.names[0] if f.names else "")[:300], source)

    async def place(self, want: Wanted, f: Found, said: lines.Said, step) -> str:
        def work() -> str:
            if not want.video.is_file():            # replaced in the meantime
                raise ConnectorError("The video can't be found on the disk.")
            before = {*files.beside(want.video)}
            with tempfile.TemporaryDirectory() as t:
                p = Path(t) / "new.srt"
                p.write_text(lines.to_srt(said), encoding="utf-8")
                files.place_more([(p, f.language + (".sdh" if f.hi else ""))], want.video, want.root, True)
            new = {*files.beside(want.video)} - before
            return str(next(iter(new)).relative_to(want.root)) if new else ""
        async with want.engine.disk:
            try:
                file = await asyncio.to_thread(work)
            except (files.ImportProblem, OSError) as e:
                raise ConnectorError(f"The subtitle can't be placed: {e}") from None
        self.remember(self.where(want), f, file, want.timed_to.get("file") or (want.timed_to.get("checked") or {}).get("file") or "")
        if file:
            record(self.store, "subtitle", want.kind, want.label, source=f.site, release=f.language)
        want.placed.append(f"{LABELS[f.site]}: {f.names[0] if f.names else f.id}")
        await self.tell_all(want)
        step(f"Placed beside the video: {Path(file).name}" if file else "The same subtitle was there already.")
        note("subtitles: placed", file=file, found=f.key, points=f.points, hash=f.hash, release=want.release, names=f.names[:3])
        self.ready(want.kind)
        return file

    async def tell_all(self, want: Wanted) -> None:
        """What the library remembers of the file."""
        there = self.mark(want.kind, want.item, want.video, await asyncio.to_thread(tracks.look, want.video))
        found = {x["language"].split("-")[0] for x in [*(there["built_in"] or []), *there["separate"]] if x["language"] and not x["forced"] and not x.get("bad")}
        path = str(want.video.relative_to(want.root))
        rows = self.store.all("SELECT id, file FROM films WHERE id=?", want.item) if want.kind == "film" else self.store.all("SELECT id, file FROM episodes WHERE file IS NOT NULL AND series_id=(SELECT series_id FROM episodes WHERE id=?)", want.item)
        for r in rows:
            f = json.loads(r["file"]) if r["file"] else None
            if f and f["path"] == path:
                f["subs"] = sorted(found)
                self.store.run(f"UPDATE {'films' if want.kind == 'film' else 'episodes'} SET file=? WHERE id=?", json.dumps(f), r["id"])


def tomorrow() -> float:
    """A minute after the next midnight, when the downloads of the day are counted anew."""
    day = time.localtime()
    return time.mktime((day.tm_year, day.tm_mon, day.tm_mday + 1, 0, 1, 0, 0, 0, -1))


BORROWING = "Downloading another release for its subtitles. Goes on by itself when it is there."
WENT_ON = "Tried another release for its subtitles, a newer entry says what came of it."
CUT = "Stopped by a restart of Thuisbios."
ALREADY = "Dutch and English subtitles are there already."
LAST = "No Dutch subtitles found, also not after the last try."
LAST_OF = {("nl",): LAST, ("en",): "No English subtitles found, also not after the last try.", ("en", "nl"): "No Dutch or English subtitles found, also not after the last try."}

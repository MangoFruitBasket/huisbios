"""The library of series: what Sonarr does, inside Huisbios.

Works through the same Library contract as the Sonarr connector, so the rest of the app
sees no difference. In trial mode it decides everything and does nothing.
"""
from __future__ import annotations

import asyncio
import json
import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .. import picked
from ..connectors.arr import poster_of
from ..connectors.base import ConnectorError, Library, QueueItem, Title
from ..connectors.torrents import COMPLETE
from ..diary import note, speed
from ..moving import Mover
from ..posters import Posters
from ..searches import HOW, Kept, Line, News, Reuse, Searches, found_earlier, started_by, twice
from ..stats import about_grab, keep_came, keep_why, record
from ..store import Store
from . import align, choose, files, hints, kept, lines, names, numbering, subs, tracks
from .guide import Guide, number_scene

SCHEMA = """
CREATE TABLE IF NOT EXISTS series (
  id INTEGER PRIMARY KEY, tvdb INTEGER NOT NULL UNIQUE, maze INTEGER NOT NULL, title TEXT NOT NULL, year INTEGER, kind TEXT NOT NULL, language TEXT NOT NULL DEFAULT '',
  runtime INTEGER NOT NULL DEFAULT 0, ended INTEGER NOT NULL DEFAULT 0, started INTEGER NOT NULL DEFAULT 1, overview TEXT NOT NULL DEFAULT '', poster TEXT, path TEXT NOT NULL,
  profile INTEGER NOT NULL, monitored INTEGER NOT NULL DEFAULT 1, names TEXT NOT NULL DEFAULT '[]', added REAL NOT NULL, refreshed REAL NOT NULL DEFAULT 0, scene INTEGER NOT NULL DEFAULT 0,
  warning TEXT NOT NULL DEFAULT '', airing TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS episodes (
  id INTEGER PRIMARY KEY, series_id INTEGER NOT NULL REFERENCES series(id) ON DELETE CASCADE, season INTEGER NOT NULL, number INTEGER NOT NULL, absolute INTEGER, title TEXT NOT NULL,
  date TEXT, stamp TEXT, runtime INTEGER NOT NULL DEFAULT 0, monitored INTEGER NOT NULL DEFAULT 1, scene TEXT, scene2 TEXT, file TEXT, searched REAL NOT NULL DEFAULT 0,
  UNIQUE (series_id, season, number));
CREATE TABLE IF NOT EXISTS grabs (
  id INTEGER PRIMARY KEY, series_id INTEGER NOT NULL REFERENCES series(id) ON DELETE CASCADE, episodes TEXT NOT NULL, release TEXT NOT NULL, protocol TEXT NOT NULL, job TEXT NOT NULL,
  source TEXT NOT NULL DEFAULT '', size INTEGER NOT NULL DEFAULT 0, quality TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'downloading', problem TEXT NOT NULL DEFAULT '',
  created REAL NOT NULL, moved REAL NOT NULL, done INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS refused_releases (release TEXT NOT NULL, source TEXT NOT NULL, why TEXT NOT NULL, created REAL NOT NULL, PRIMARY KEY (release, source));
CREATE TABLE IF NOT EXISTS series_kept (tvdb INTEGER PRIMARY KEY, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS leftovers (protocol TEXT NOT NULL, job TEXT NOT NULL, PRIMARY KEY (protocol, job));
CREATE TABLE IF NOT EXISTS series_log (id INTEGER PRIMARY KEY, created REAL NOT NULL, series TEXT NOT NULL, what TEXT NOT NULL, detail TEXT NOT NULL DEFAULT '', trial INTEGER NOT NULL DEFAULT 0);
"""
INCOMING = ".huisbios-incoming"     # in the series folder: what the NZB downloader unpacked there
SHARED = ".huisbios-torrents"       # and what the torrent client keeps there
QUARTER, HALF_DAY, RETRY = 900, 43200, 1800
STALLED = 12          # hours, until the owner chooses another number
STRAY = 40                  # seconds before a download without a series counts as lost
SHARE_DAYS = 14        # torrents that never reach the ratio stop after this


def airing(s: dict) -> str:
    """Whether more is coming. Without a word from TVmaze, such as for a series that only Sonarr knew, ended and started tell."""
    return "ended" if s["ended"] else s.get("airing") or ("continuing" if s["started"] else "upcoming")


def airs(e: dict) -> float | None:
    try:
        return (datetime.fromisoformat(e["stamp"]) if e.get("stamp") else datetime.fromisoformat(e["date"]).replace(tzinfo=timezone.utc)).timestamp()
    except (TypeError, ValueError):
        return None


def aired(e: dict, grace: float = 0) -> bool:
    when = airs(e)
    return when is not None and when + grace <= time.time()


class BuiltinSeries(Library):
    label, kind, needs = "Thuisbios", "series", ()

    def __init__(self, store: Store, browser, vpn, usenet, sonarr=lambda: None, root: str | None = None, ready=lambda kind: None, filed=lambda kind, items: None):
        super().__init__({})
        self.store, self.browser, self.vpn, self.usenet = store, browser, vpn, usenet
        self.root = Path(root or os.environ.get("SERIES_DIR", "/series"))
        self.downloads = Path(os.environ.get("DOWNLOADS", "/downloads"))
        self.guide, self.sonarr = Guide(store), sonarr         # sonarr() is the connector, while that is connected
        self.ready, self.filed = ready, filed           # called when something was filed; the second one with which episodes
        self.posters = Posters(Path(os.environ.get("CONFIG_DIR", "/config")) / "posters")
        self.copying: dict | None = None
        self.mover = Mover(self, sonarr, "series", "tvdb")
        with store.lock:
            store.db.executescript(SCHEMA)
            if "manual" not in {r[1] for r in store.db.execute("PRAGMA table_info(grabs)")}:
                store.db.execute("ALTER TABLE grabs ADD COLUMN manual INTEGER NOT NULL DEFAULT 0")
            if "wanted_language" not in {r[1] for r in store.db.execute("PRAGMA table_info(series)")}:
                store.db.execute("ALTER TABLE series ADD COLUMN wanted_language TEXT NOT NULL DEFAULT ''")      # empty: the original version
            if "airing" not in {r[1] for r in store.db.execute("PRAGMA table_info(series)")}:
                store.db.execute("ALTER TABLE series ADD COLUMN airing TEXT NOT NULL DEFAULT ''")      # empty until the next look at TVmaze, see airing()
        self.past, self.latest = Searches(store, "episode_searches", "episodes"), News(store, "series_news")
        self.kept, self.line = Kept(browser), Line(self)
        self.disk, self.tidying, self.sweeping, self.tasks = asyncio.Lock(), asyncio.Lock(), asyncio.Lock(), set()
        self.aligning = asyncio.Lock()
        self.searching: set[int] = set()
        self.again: dict[int, dict[int, bool]] = {}         # series → episodes to search for right after, and whether recent results may be used
        self.stopped: set[int] = set()
        self.at_work: set[int] = set()          # downloads that are being filed, or wait for their turn
        self.last = store.one("SELECT MAX(id) n FROM grabs")["n"] or 0
        self.copied: dict[int, list] = {}     # download → bytes done, total, and three for the speed, while it is being filed
        self.strays: dict[tuple, float] = {}
        self.next_news = 0.0
        self.watched: dict[int, float] = {}         # when each download was last seen

    # ---- settings
    @property
    def mode(self) -> str:
        """off, trial or on"""
        return self.store.get("series_mode", "off")

    async def switch(self, mode: str) -> None:
        if self.mode == "on" and mode != "on":
            self.mover.may_leave()
        if mode == "on":
            await self.check()
            if self.mode == "trial":        # start with what is really there
                self.store.run("DELETE FROM grabs WHERE state='trial'")
        self.store.put("series_mode", mode)

    def note(self, series: str, what: str, detail: str = "") -> None:
        note(f"series: {what}", series=series, detail=detail)
        self.store.run("INSERT INTO series_log (created,series,what,detail,trial) VALUES (?,?,?,?,?)", time.time(), series, what, detail[:600], int(self.mode != "on"))
        self.store.run("DELETE FROM series_log WHERE id < (SELECT MAX(id) FROM series_log) - 3000")

    log_table = "series_log"

    def log(self, limit: int = 200) -> list[dict]:
        """What happened, newest first. Several failed tries for the same episode are one line, so they don't push everything else out."""
        began, runs, out = {}, {}, []
        for x in self.store.all(f"SELECT * FROM {self.log_table} ORDER BY id"):
            key = None
            if x["what"].startswith("Downloading "):
                began[x["series"], x["detail"].rsplit(" from ", 1)[0]] = x
            elif x["what"].startswith("Download failed") and (release := next((k for k in began if k[0] == x["series"] and x["detail"].startswith(k[1] + ": ")), None)):
                start = began.pop(release)
                key = x["series"], start["what"].removeprefix("Downloading ")
            if not key:
                out.append(x)
                continue
            run = runs.get(key)
            if not run or x["created"] - run[-1][1]["created"] > 86400:
                run = runs[key] = []
                out.append(run)
            run.append((start, x, key[1]))
        rows, gone = [], set()
        for x in out:
            if isinstance(x, dict):
                rows.append(x)
            elif len(x) == 1:
                rows.append(x[0][1])
            else:                       # in the place of the last one; the lines about the beginning of each try go
                gone |= {start["id"] for start, _, _ in x}
                rows.append(x[-1][1] | {"what": f"{len(x)} downloads failed for {x[0][2]}", "tries": [f["detail"] for _, f, _ in reversed(x)]})
        return sorted((x for x in rows if x["id"] not in gone), key=lambda x: -x["id"])[:limit]

    def later(self, work) -> None:
        async def run():
            try:
                await work
            except ConnectorError as e:
                self.note("", "Problem", str(e))
            except Exception as e:
                print("Series:", repr(e), flush=True)
                note.failed("series, unexpected", e)
        t = asyncio.create_task(run())
        self.tasks.add(t)
        t.add_done_callback(self.tasks.discard)

    # ---- reading
    @staticmethod
    def _series(r: dict) -> dict:
        return r | {"names": json.loads(r["names"])}

    def every(self) -> list[dict]:
        return [self._series(r) for r in self.store.all("SELECT * FROM series ORDER BY title")]

    def one(self, id: int) -> dict:
        r = self.store.one("SELECT * FROM series WHERE id=?", id)
        if not r:
            raise ConnectorError("This series is no longer in the library.")
        return self._series(r)

    def parts(self, id: int) -> list[dict]:
        rows = self.store.all("SELECT * FROM episodes WHERE series_id=? ORDER BY season, number", id)
        for e in rows:
            for k in ("scene", "scene2", "file"):
                e[k] = json.loads(e[k]) if e[k] else None
            e["aired"] = aired(e)
            e["monitored"] = bool(e["monitored"])
        return rows

    def extra_names(self, s: dict) -> list:
        return [*([n, 0] for n in s["names"]), *self.guide.scene_names(s["tvdb"])]

    def under_way(self) -> dict[int, dict]:
        out = {}
        states = "('downloading','importing','attention')" if self.mode == "on" else "('trial')"
        for g in self.store.all(f"SELECT episodes, quality FROM grabs WHERE state IN {states}"):
            for e in json.loads(g["episodes"]):
                out[e] = json.loads(g["quality"])
        return out

    # ---- what was taken over from Sonarr, see kept.py
    def kept_of(self, tvdb: int) -> dict | None:
        r = self.store.one("SELECT data FROM series_kept WHERE tvdb=?", tvdb)
        return json.loads(r["data"]) if r else None

    def keep_of(self, tvdb: int, data: dict | None) -> None:
        if data:
            self.store.run("INSERT OR REPLACE INTO series_kept (tvdb,data) VALUES (?,?)", tvdb, json.dumps(data))
        else:
            self.store.run("DELETE FROM series_kept WHERE tvdb=?", tvdb)

    async def shows_of(self, ref: str) -> list[dict]:
        """The show behind tvdb:N. From TVmaze, and otherwise what was kept when it came over from Sonarr."""
        found = await self.guide.search(ref)
        data = None if found else self.kept_of(int(ref.split(":")[1]))
        return [data["show"]] if data else found

    async def source_of(self, maze: int, tvdb: int) -> tuple[dict, list[dict], list[str]]:
        """Like guide.details. maze 0: TVmaze doesn't have it, and what Sonarr said is all there is.
        Put the episodes through kept.merge, after the last wait: a move can change what is kept in the meantime."""
        if maze:
            return await self.guide.details(maze)
        if not (data := self.kept_of(tvdb)):
            raise ConnectorError("TVmaze doesn't have this series, so Thuisbios can't follow it.")
        return data["show"], [], data["show"]["names"]

    def imdb_kept(self, s: dict) -> str:
        return ((self.kept_of(s["tvdb"]) or {}).get("show") or {}).get("imdb") or ""

    # ---- the Library contract
    async def check(self, write: bool = True) -> str:
        if not self.root.is_dir() or not os.access(self.root, os.X_OK | (os.W_OK if write else os.R_OK)):
            raise ConnectorError("The series folder is missing or can't be written to. See Series in the README for the line in your compose file.")
        return "built in"

    async def warnings(self) -> list[str]:
        out = [f"{r['title']}: {r['warning']}" for r in self.store.all("SELECT title, warning FROM series WHERE warning != ''")]
        stuck = self.store.all("SELECT release, problem FROM grabs WHERE state='attention'")
        return out + [f"{g['release']}: {g['problem']}" for g in stuck]

    async def titles(self) -> list[Title]:
        counts: dict[int, dict[int, list]] = {}
        for r in self.store.all("SELECT series_id, season, COUNT(*) n, SUM(file IS NOT NULL) have, MAX(monitored) mon, "
                                "SUM((monitored AND COALESCE(stamp, date) <= ?) OR file IS NOT NULL) due FROM episodes GROUP BY series_id, season", datetime.now(timezone.utc).isoformat()):
            counts.setdefault(r["series_id"], {})[r["season"]] = [r["n"], r["have"], bool(r["mon"]), r["due"] or 0]
        sizes: dict[int, dict[str, int]] = {}
        for r in self.store.all("SELECT series_id, file FROM episodes WHERE file IS NOT NULL"):
            f = json.loads(r["file"])
            sizes.setdefault(r["series_id"], {})[f["path"]] = f["size"]
        out, there = [], await asyncio.to_thread(self.posters.names)
        for s in self.every():
            c = counts.get(s["id"], {})
            seasons = [{"number": n, "monitored": x[2], "have": x[1], "total": x[0]} for n, x in sorted(c.items())]
            have, due = sum(x[1] for n, x in c.items() if n), sum(x[3] for n, x in c.items() if n)
            gaps = any(x["number"] and not x["monitored"] and x["have"] < x["total"] for x in seasons)
            state = ("partial" if gaps or have < due else "available") if have else ("wanted" if s["started"] else "unreleased")
            out.append(Title("series", f"tvdb:{s['tvdb']}", s["title"], s["year"], s["overview"], self.posters.link("series", s["tvdb"], s["poster"], there), s["id"], state, have, due, sum(sizes.get(s["id"], {}).values()), bool(s["monitored"]),
                             datetime.fromtimestamp(s["added"], timezone.utc).isoformat(), seasons, airing=airing(s)))
        return out

    async def lookup(self, term: str) -> list[Title]:
        if term.startswith("tvdb:"):
            title, _ = await self.preview(term)
            return [title] if title else []
        found = await self.guide.search(term)
        there = {s["tvdb"] for s in found}
        # one that TVmaze doesn't have, or has without TheTVDB's number, can still be found by its name after removing it
        own = [json.loads(r["data"])["show"] for r in self.store.all("SELECT data FROM series_kept")]
        found += [s for s in own if s["tvdb"] not in there and term.strip().lower() in s["title"].lower()]
        return [self.found(s) for s in found]

    @staticmethod
    def found(s: dict) -> Title:
        return Title("series", f"tvdb:{s['tvdb']}", s["title"], s["year"], s["overview"], s["poster"], airing=airing(s), known=s.get("known", 0))

    async def preview(self, ref: str) -> tuple[Title | None, list[dict]]:
        shows = await self.shows_of(ref)
        if not shows:
            return None, []
        _, eps, _ = await self.source_of(shows[0]["maze"], shows[0]["tvdb"])
        eps = kept.merge(eps, self.kept_of(shows[0]["tvdb"]))
        title = self.found(shows[0])
        title.seasons = [{"number": n, "monitored": False, "have": 0, "total": sum(e["season"] == n for e in eps)} for n in sorted({e["season"] for e in eps})]
        return title, [{"id": None, "season": e["season"], "number": e["number"], "title": e["title"], "date": e["stamp"] or e["date"], "have": False, "monitored": False} for e in eps]

    async def options(self) -> dict:
        free = None
        try:
            free = os.statvfs(self.root).f_bavail * os.statvfs(self.root).f_frsize
        except OSError:
            pass
        return {"profiles": [{"id": k, "name": v[0]} for k, v in choose.PROFILES.items()], "folders": [{"path": str(self.root), "free": free}]}

    async def add(self, ref, scope="all", profile=None, folder=None) -> int:
        await self.check()
        tvdb = int(ref.split(":")[1])
        if self.store.one("SELECT 1 FROM series WHERE tvdb=?", tvdb):
            raise ConnectorError("This series is already in the library.")
        found = await self.shows_of(ref)
        if not found:
            raise ConnectorError("TVmaze doesn't have this series, so Thuisbios can't follow it.")
        was = (self.kept_of(tvdb) or {}).get("folder")          # it can have had a folder of another name in Sonarr
        profile = profile or self.store.get("series_profile", 5)
        id = self.insert(found[0], profile if profile in choose.PROFILES else 5, was if was and (self.root / was).is_dir() else None)
        try:
            await self.refresh(id)
        except BaseException:
            self.store.run("DELETE FROM series WHERE id=?", id)
            raise
        seasons = sorted({e["season"] for e in self.parts(id)} - {0})
        with self.store.transaction():
            self.store.run("UPDATE episodes SET monitored=0 WHERE series_id=? AND season=0", id)
            if scope in ("first", "last") and seasons:
                self.store.run("UPDATE episodes SET monitored=0 WHERE series_id=? AND season!=?", id, seasons[0] if scope == "first" else seasons[-1])
            if scope == "future":
                self.store.run("UPDATE episodes SET monitored=0 WHERE series_id=? AND COALESCE(date,'9999') < ?", id, time.strftime("%Y-%m-%d"))
        await self.look_at_files(id)
        await self.lift(id)
        if scope != "future":
            self.later(self.search(id))
        return id

    def insert(self, s: dict, profile: int, path: str | None = None, monitored: bool = True) -> int:
        path = path or files.folder_name(s)
        if self.store.one("SELECT 1 FROM series WHERE path=?", path):
            path = f"{path} [{s['tvdb']}]"
        return self.store.run("INSERT INTO series (tvdb,maze,title,year,kind,language,runtime,ended,started,airing,overview,poster,path,profile,monitored,added) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                              s["tvdb"], s["maze"], s["title"], s["year"], s["kind"], s["language"], s["runtime"], int(s["ended"]), int(s["started"]), s.get("airing", ""), s["overview"], s["poster"], path, profile,
                              int(monitored), time.time()).lastrowid

    async def want_all(self, id) -> None:
        self.store.run("UPDATE series SET monitored=1 WHERE id=?", id)
        self.store.run("UPDATE episodes SET monitored=1 WHERE series_id=? AND season>0", id)
        await self.lift(id)
        await self.search_now(id)

    async def watch(self, id, on) -> None:
        """Follows the series as a whole or not. Each episode keeps its own setting."""
        s = self.one(id)
        if bool(s["monitored"]) == on:
            return
        self.store.run("UPDATE series SET monitored=? WHERE id=?", int(on), id)
        if not on:
            self.settled(e["id"] for e in self.parts(id))           # no new tries for what was still being looked for
        self.note(s["title"], "You follow this series" if on else "You stopped following this series")

    async def watch_season(self, id, season, on) -> None:
        if on and not self.one(id)["monitored"]:                    # only the season that was asked for, not the others that were on when the series went off
            self.store.run("UPDATE episodes SET monitored=0 WHERE series_id=? AND season!=?", id, season)
        self.store.run("UPDATE episodes SET monitored=? WHERE series_id=? AND season=?", int(on), id, season)
        if on:
            self.store.run("UPDATE series SET monitored=1 WHERE id=?", id)
            await self.lift(id)
            await self.search_now(id, season)

    async def remove(self, id, delete_files) -> None:
        s = self.one(id)
        if delete_files and self.mode == "on":
            async with self.disk:
                await asyncio.to_thread(self._recycle_all, s)
        for g in self.store.all("SELECT * FROM grabs WHERE series_id=? AND state!='cleared'", id):
            self.stopped.add(g["id"])
            self.discard(g)
        self.store.run("DELETE FROM series WHERE id=?", id)
        self.note(s["title"], "Removed from the library", "The files went to the bin folder." if delete_files else "The files are still there.")

    def _recycle_all(self, s: dict) -> None:
        folder = self.root / s["path"]
        for p in files.videos(folder) if folder.is_dir() else []:
            files.recycle(p, self.root)
        for p in sorted(folder.rglob("*"), reverse=True) if folder.is_dir() else []:
            if p.is_dir() and not any(p.iterdir()):
                p.rmdir()

    async def search_now(self, id, season=None) -> None:
        self.one(id)
        self.later(started_by("asked", self.search(id, season, again=True)))

    async def search_many(self, wanted) -> None:
        self.line.add(wanted)

    async def search_ticked(self, id: int, only: list[int] | None = None) -> None:
        self.one(id)
        if only is None:
            await self.lift(id)
        await started_by("asked", self.search(id, only=only, again=True))

    async def unfollow(self, episodes) -> None:
        by: dict[str, list[str]] = {}
        for id in episodes:
            if e := self.store.one("SELECT e.season, e.number, s.title FROM episodes e JOIN series s ON s.id=e.series_id WHERE e.id=?", id):
                self.store.run("UPDATE episodes SET monitored=0 WHERE id=?", id)
                by.setdefault(e["title"], []).append(f"S{e['season']:02}E{e['number']:02}")
        for title, codes in by.items():
            self.note(title, "You stopped following episodes", ", ".join(sorted(codes)))

    async def episodes(self, id) -> list[dict]:
        return [{"id": e["id"], "season": e["season"], "number": e["number"], "title": e["title"], "date": e["stamp"] or e["date"], "have": bool(e["file"]), "monitored": e["monitored"]}
                for e in self.parts(id)]

    async def subtitles(self, id: int, season: int) -> dict[int, dict]:
        """What each episode of a season has. Read from the files at that moment, so it is never out of date."""
        paths = {e["id"]: self.root / e["file"]["path"] for e in self.parts(id) if e["season"] == season and e["file"]}

        def look():
            found = {p: tracks.look(p) for p in set(paths.values())}
            return {e: found[p] for e, p in paths.items()}
        return await asyncio.to_thread(look)

    async def try_align(self, id: int, episode: int, other: str | None = None) -> dict:
        """Breaks the timing of the Dutch subtitle in memory, repairs it with the English one, and says how well that went. Changes nothing on disk.
        Other is the text of a Dutch subtitle from elsewhere: that one is repaired, and compared with the one that is here."""
        e = next((e for e in self.parts(id) if e["id"] == episode and e["file"]), None)
        if not e:
            raise ConnectorError("There is no file of this episode.")
        if self.aligning.locked():
            raise ConnectorError("Another test is still running. Try again in a minute.")

        def work():
            if other is not None and len(theirs := lines.of_text(other)) < 20:
                raise ConnectorError("This file isn't a full subtitle in srt, vtt or ass.")
            start = time.monotonic()
            (dutch, mine), (english, good) = lines.pair(self.root / e["file"]["path"])
            read = time.monotonic() - start
            if min(len(mine), len(good)) < 20:
                raise ConnectorError("This test needs a full Dutch and a full English subtitle with text, built into an mkv or as a separate file.")
            times = lambda x: [(a, b) for a, b, _ in x]
            found = {"dutch": dutch, "english": english, "lines": [len(mine), len(good)], "seconds": round(read)}
            if other is None:
                return found | {"rows": align.trial(times(mine), times(good))}
            return found | {"theirs": len(theirs), "other": align.outside(theirs, good, mine)}
        async with self.aligning:
            try:
                found = await asyncio.to_thread(work)
            except tracks.Unreadable:
                raise ConnectorError("The subtitles in this file can't be read.") from None
        note("subtitles: alignment test", file=e["file"]["path"], lines=found["lines"], seconds=found["seconds"], result=found.get("rows") or found["other"])
        return found

    async def releases(self, id, season=None, episode_id=None) -> list[dict]:
        return (await self.by_hand(id, season, episode_id))[0]

    async def by_hand(self, id, season=None, episode_id=None) -> tuple[list[dict], list[str]]:
        """Everything the indexers have, also what wouldn't be chosen. For an episode, a season or the whole series."""
        s, eps = self.one(id), self.parts(id)
        wanted = [e for e in eps if e["id"] == episode_id] if episode_id is not None else [e for e in eps if e["season"] == season] if season is not None else []
        if not wanted and (episode_id is not None or season is not None):
            raise ConnectorError("This season or episode is no longer in the list.")
        if wanted:
            ask = self.questions(s, wanted, whole=episode_id is None)
            ask += [q for q in self.questions(s, wanted, whole=True) if q not in ask]          # a whole season can hold it too
        else:
            ask = [self.plain_title(s)]
        choices, errors = await self.look(s, eps, wanted, whole=False, by_hand=True, ask=ask)
        here, rows = {e["id"] for e in wanted}, []
        for e in wanted:
            self.past.add(e["id"], "shown", self.about(choices, e), errors, how="list")
        paths = {e["id"]: self.root / e["file"]["path"] for e in wanted if e["file"]}
        there = await asyncio.to_thread(lambda: {p: tracks.look(p) for p in set(paths.values())}) if any(hints.read(c.row)["points"] > 1 for c in choices) else {}
        for c in choices:
            if wanted and c.episodes and not here & {e["id"] for e in c.episodes}:
                continue                    # clearly something else than what was asked for
            q = c.parsed.quality if c.parsed else names.quality(c.row["title"])
            clear = bool(c.episodes)
            known = hints.read(c.row)
            replaced = {paths[i] for i in ({e["id"] for e in c.episodes} or here) if i in paths} if there else set()
            rows.append({"guid": self.browser.ticket(c.row | {"meant": [e["id"] for e in wanted], "series_id": id}), "indexer_id": 0, "indexer": c.row.get("source"), "title": c.row["title"],
                         "size": c.row["size"], "age": self.age(c.row), "quality": q.label, "languages": [x for x in (c.parsed.languages if c.parsed else []) if x != "Unknown"],
                         "protocol": c.row["protocol"], "seeders": c.row.get("seeds"), "score": 0, "ok": c.ok, "why": c.why, "clear": clear or episode_id is not None,
                         "subs": known | {"missing": hints.missing(known, [there[p] for p in replaced]), "files": len(replaced)}})
        return sorted(rows, key=lambda r: (not r["ok"], not r["clear"])), errors

    async def would_pick(self, id: int, season: int) -> dict:
        """What would be taken for this season if nothing of it were there yet. Looks only: nothing is downloaded or changed."""
        s, every, parts = self.one(id), self.every(), self.parts(id)
        eps = [e | {"file": None} for e in parts]
        wanted = [e for e in eps if e["season"] == season and e["aired"]]
        if not wanted:
            raise ConnectorError("This season or episode is no longer in the list.")
        seen, errors = {}, []

        def judged(r: dict) -> choose.Choice:
            p = names.parse(r["title"])
            hit = choose.match_series(p, every, self.extra_names) if p else None
            mine = hit if hit and hit[0]["id"] == id else None
            return choose.judge(r, p, s if mine else None, choose.match_episodes(p, s, eps, mine[1]) if mine else [], profile=s["profile"], blocked=self.blocked, under_way={}, wanted_only=False, order=self.order(), bluray_first=self.bluray_first())

        async def look(what: list[dict], whole: bool) -> list[choose.Choice]:
            now = {}
            for q in self.questions(s, what, whole):
                rows, e = await self.find(q)
                errors.extend(e)
                now |= {(r["title"], r.get("source")): judged(r) for r in rows}
            now = {k: c for k, c in now.items() if {e["id"] for e in c.episodes} & {e["id"] for e in what}}
            seen.update(now)
            return sorted(now.values(), key=lambda c: (c.ok, c.score or (-1,)), reverse=True)
        packs = [c for c in await look(wanted, True) if c.ok and c.parsed.full_season] if len(wanted) > 2 else []
        apart = await self.apart(packs[0] if packs else None, wanted, look)
        numbers = lambda which: sorted(e["number"] for e in which if e["season"] == season)
        show = lambda c, which: {"title": c.row["title"], "source": c.row.get("source"), "protocol": c.row["protocol"], "size": c.row["size"], "quality": c.parsed.quality.label,
                                 "episodes": numbers(which), "all": len(numbers(which)) == len(wanted), "why": c.why} | hints.read(c.row)
        covered = {e["id"] for fits in apart for e in fits[0].episodes}
        rest = [e for e in wanted if e["id"] not in covered]
        picks = [show(fits[0], fits[0].episodes) for fits in apart] + ([show(packs[0], rest)] if packs and rest else [])
        have: dict[str, list] = {}
        for e in parts:
            if e["season"] == season and e["file"]:
                have.setdefault(e["file"].get("release") or Path(e["file"]["path"]).name, []).append(e)
        bridged = {x.get("name") for x in self.browser.indexers() if x.get("kind") == "prowlarr"}
        sources = {}
        for c in seen.values():
            name = c.row.get("source") or ""
            at = sources.setdefault(name, {"name": name, "found": 0, "listed": 0, "bridged": name in bridged})
            at["found"] += 1
            at["listed"] += bool(hints.read(c.row)["listed"])
        known = sorted((c for c in seen.values() if any(hints.read(c.row)[k] for k in ("listed", "named", "several"))), key=lambda c: (hints.read(c.row)["points"], c.ok, c.score or (-1,)), reverse=True)
        out = {"have": [{"title": t, "episodes": numbers(which), "all": len(which) == len(wanted)} for t, which in have.items()], "picks": sorted(picks, key=lambda x: x["episodes"]),
               "missing": [] if packs else numbers(rest), "looked": len(seen), "suitable": sum(c.ok for c in seen.values()), "known": [show(c, c.episodes) for c in known[:20]],
               "sources": list(sources.values()), "errors": list(dict.fromkeys(errors))}
        note("subtitles: preview", series=s["title"], season=season, **{k: v for k, v in out.items() if k != "known"})
        for c in sorted(seen.values(), key=lambda c: (c.ok, hints.read(c.row)["points"]), reverse=True)[:60]:
            note("subtitles: candidate", title=c.row["title"], source=c.row.get("source"), **hints.read(c.row), why=c.why)
        return out

    @staticmethod
    def age(row: dict) -> int:
        try:
            return max(0, (datetime.now(timezone.utc) - datetime.fromisoformat(row["date"].replace("Z", "+00:00"))).days)
        except (AttributeError, KeyError, ValueError, TypeError):
            return 0

    async def grab(self, guid, indexer_id) -> None:
        hit = self.browser.found.get(guid)
        if not hit:
            raise ConnectorError("This result is too old. Search again.")
        row = hit[1]
        target = self.one(row["series_id"]) if row.get("series_id") else None
        c = self.judge(row, [target] if target else None)
        if not c.episodes and target:
            # chosen by hand for this episode or season, so that is what it is
            c.episodes = [e for e in self.parts(target["id"]) if e["id"] in row["meant"]]
        if not c.episodes:
            raise ConnectorError("The name doesn't say which episodes this is. Use the manual search of the season or episode it belongs to.")
        if self.mode != "on":
            raise ConnectorError("The trial doesn't download anything.")
        c.parsed = c.parsed or names.Parsed(quality=names.quality(row["title"]))
        await self.take(c, by_hand=True)

    async def queue(self) -> list[QueueItem]:
        out, jobs = [], await self.jobs()
        for g in self.store.all("SELECT g.*, s.title FROM grabs g JOIN series s ON s.id=g.series_id WHERE state NOT IN ('done','cleared','trial') ORDER BY g.id"):
            j = jobs.get(g["job"], {})
            eps = [e for e in self.parts(g["series_id"]) if e["id"] in json.loads(g["episodes"])]
            size, left = j.get("size") or g["size"], max(0, (j.get("size") or g["size"]) - (j.get("done") or 0))
            if g["state"] == "importing":
                at, total, _, _, pace = self.copied.get(g["id"], (0, 0, 0, 0, 0))
                size, left = total or size, max(0, total - at)          # while it waits it is simply all there
            state = {"importing": ("importing" + (f" at {pace / 1048576:.0f} MB/s" if pace else "")) if g["id"] in self.copied else "waiting for another import" if self.disk.locked() else "about to be imported", "attention": "import waiting"}.get(g["state"], j.get("state") or "queued")
            for e in eps:
                out.append(QueueItem(g["id"], f"series-{g['id']}", g["series_id"], f"{g['title']} S{e['season']:02}E{e['number']:02}", g["release"], size, 0 if g["state"] == "attention" else left, state,
                                     "Torrents" if g["protocol"] == "torrent" else "NZB", g["protocol"], [g["problem"]] if g["problem"] else []))
        return out

    def jobs_listed(self) -> set[str]:
        """The downloads that queue() shows."""
        return {g["job"] for g in self.store.all("SELECT job FROM grabs WHERE state NOT IN ('done','cleared','trial')")}

    def filing(self) -> set[str]:
        return {g["job"] for g in self.store.all("SELECT job FROM grabs WHERE state IN ('importing','attention')")}

    def torrents(self) -> set[str]:
        """The torrents that were chosen for a series here. Their files go with them."""
        return {g["job"] for g in self.store.all("SELECT job FROM grabs WHERE protocol='torrent' AND state IN ('downloading','importing','attention','done')")}

    def removed(self, protocol: str, job: str) -> bool:
        """Taken out by hand in the list of downloads: filing it stops as well. Says whether it belonged to a series."""
        g = self.store.one("SELECT * FROM grabs WHERE protocol=? AND job=? AND state IN ('downloading','importing','attention','done')", protocol, job)
        if not g:                           # just filed, and about to be cleared: then what it left has to go as well
            return self.store.one("SELECT 1 FROM leftovers WHERE protocol=? AND job=?", protocol, job) is not None
        if g["state"] == "done":            # filed already, and only sharing: the library has its own copy
            self.discard(g)
            self.store.run("UPDATE grabs SET state='cleared' WHERE id=?", g["id"])
            return True
        self.stopped.add(g["id"])
        self.refuse(g, "You removed it.")
        self.discard(g)
        self.store.run("DELETE FROM grabs WHERE id=?", g["id"])
        self.note(self.one(g["series_id"])["title"], "You removed a download", g["release"])
        return True

    async def drop(self, queue_id, retry) -> None:
        g = self.store.one("SELECT * FROM grabs WHERE id=?", queue_id)
        if not g:
            raise ConnectorError("This download is no longer in the list.")
        self.stopped.add(g["id"])
        self.discard(g)
        self.store.run("DELETE FROM grabs WHERE id=?", queue_id)
        await self.clear_up()
        if retry:
            self.refuse(g, "You chose to try another one.")
            self.later(self.search(g["series_id"], only=json.loads(g["episodes"]), again=True))

    async def calendar(self, start, end) -> list[dict]:
        rows = self.store.all("SELECT e.*, s.title show FROM episodes e JOIN series s ON s.id=e.series_id WHERE COALESCE(e.stamp, e.date) >= ? AND COALESCE(e.stamp, e.date) <= ? AND e.monitored AND s.monitored",
                              (start - timedelta(days=1)).isoformat(), (end + timedelta(days=1)).isoformat())
        out = []
        for e in rows:
            when = datetime.fromisoformat(e["stamp"]) if e["stamp"] else datetime.fromisoformat(e["date"]).replace(tzinfo=timezone.utc)
            if start <= when <= end:
                out.append(self._row(e, when.isoformat()))
        return out

    @staticmethod
    def _row(e: dict, when: str | None) -> dict:
        return {"kind": "series", "title_id": e["series_id"], "title": e["show"], "detail": f"S{e['season']:02}E{e['number']:02} {e['title']}".strip(), "date": when, "have": bool(e["file"])}

    async def missing(self, limit=50) -> dict:
        where = "FROM episodes e JOIN series s ON s.id=e.series_id WHERE e.monitored AND s.monitored AND e.file IS NULL AND e.season>0 AND COALESCE(e.stamp, e.date) <= ?"
        now = datetime.now(timezone.utc).isoformat()
        rows = self.store.all(f"SELECT e.*, s.title show {where} ORDER BY COALESCE(e.stamp, e.date) DESC LIMIT ?", now, limit)
        last = self.past.last(e["id"] for e in rows)
        return {"total": self.store.one(f"SELECT COUNT(*) n {where}", now)["n"], "items": [self._row(e, e["stamp"] or e["date"]) | {"episode_id": e["id"], "looked": {"at": e["searched"] or None, "last": last.get(e["id"])}} for e in rows]}

    # ---- episode data
    async def refresh(self, id: int) -> None:
        s = self.one(id)
        show, eps, other = await self.source_of(s["maze"], s["tvdb"])
        warning, rows, failed = "", None, None
        try:
            await self.guide.renew_xem()
            rows = await self.guide.scene_map(s["tvdb"])
        except ConnectorError as e:
            failed = e
        eps = kept.merge(eps, self.kept_of(s["tvdb"]))
        if not failed:
            number_scene(eps, rows)
            scene = int(bool(rows))
        else:           # keep the numbering we had
            old = {(e["season"], e["number"]): e for e in self.parts(id)}
            for x in eps:
                was = old.get((x["season"], x["number"]), {})
                x["scene"], x["scene2"] = was.get("scene"), was.get("scene2")
            scene, warning = s["scene"], str(failed) if s["scene"] else ""
        have = {(e["season"], e["number"]): e for e in self.parts(id)}
        follow = {n: any(e["monitored"] for e in have.values() if e["season"] == n) for n in {k[0] for k in have}}
        with self.store.transaction():
            for e in eps:
                key = (e["season"], e["number"])
                values = (e["absolute"], e["title"], e["date"], e["stamp"], e["runtime"], json.dumps(e["scene"]) if e["scene"] else None, json.dumps(e["scene2"]) if e.get("scene2") else None)
                if key in have:
                    self.store.run("UPDATE episodes SET absolute=?,title=?,date=?,stamp=?,runtime=?,scene=?,scene2=? WHERE id=?", *values, have[key]["id"])
                else:       # a new episode follows its season; a new season is followed
                    self.store.run("INSERT INTO episodes (absolute,title,date,stamp,runtime,scene,scene2,series_id,season,number,monitored) VALUES (?,?,?,?,?,?,?,?,?,?,?)", *values, id, *key,
                                   int(follow.get(key[0], key[0] > 0)))
            for key in set(have) - {(e["season"], e["number"]) for e in eps}:
                if not have[key]["file"]:
                    self.store.run("DELETE FROM episodes WHERE id=?", have[key]["id"])
            self.store.run("UPDATE series SET ended=?,started=?,airing=?,overview=?,poster=?,runtime=?,names=?,refreshed=?,scene=?,warning=CASE WHEN warning LIKE 'Numbering%' OR warning LIKE 'Folder%' THEN warning ELSE ? END WHERE id=?",
                           int(show["ended"]), int(show["started"]), show.get("airing", ""), show["overview"], show["poster"], show["runtime"], json.dumps(other), time.time(), scene, warning, id)
        await self.posters.keep("series", s["tvdb"], show["poster"])

    async def look_at_files(self, id: int) -> tuple[int, list[str]]:
        """Matches the files on disk with episodes. Changes nothing on disk."""
        s, eps = self.one(id), self.parts(id)
        # an empty series folder means that the disk isn't there, not that everything is gone
        if not self.root.is_dir() or not any(not p.name.startswith(".") for p in self.root.iterdir()):
            return 0, []
        async with self.disk:
            found = await asyncio.to_thread(files.scan, self.root / s["path"])
        at: dict[int, tuple] = {}
        lost, every = [], []
        linked = (self.kept_of(s["tvdb"]) or {}).get("files") or {}
        for path, p in found:
            # our own files use the ordinary numbering, whatever the scene does
            hit = choose.match_episodes(p, s, eps, scene=False) if p and not p.full_season else []
            link = None if hit else linked.get(str(path.relative_to(self.root / s["path"])))
            if link:                # the name can't be read, but Sonarr said which episodes these are
                hit = [e for e in eps if [e["season"], e["number"]] in link["episodes"]]
            if not hit:
                lost.append(str(path.relative_to(self.root)))
                continue
            known = next((e["file"] for e in hit if e["file"] and e["file"]["path"] == str(path.relative_to(self.root))), None)
            f = known or files.describe(path, self.root, names.Quality(link["quality"], link["version"], link["real"]) if link else p.quality,
                                        link["group"] if link else p.group, link["languages"] if link else p.languages)
            if link or not p.split_episode:
                every.append((f, hit))
            for e in hit:
                # your own choice first, then quality, and between equals the one that is in use
                mine = e["file"] and e["file"]["path"] == f["path"]
                rank = bool(mine and f.get("manual")), choose.weight(f["quality"]), bool(mine)
                if e["id"] not in at or rank > at[e["id"]][0]:
                    at[e["id"]] = rank, f
        at = {k: f for k, (_, f) in at.items()}
        double = [{"path": f["path"], "size": f["size"], "keep": at[hit[0]["id"]]["path"]} for f, hit in every if all(at[e["id"]]["path"] != f["path"] for e in hit)]
        known = self.store.get("series_doubles", {})
        if double != known.get(str(id), []):
            self.store.put("series_doubles", {k: v for k, v in known.items() if k != str(id)} | ({str(id): double} if double else {}))
        with self.store.transaction():
            for e in eps:
                new = at.get(e["id"])
                if new != e["file"]:
                    self.store.run("UPDATE episodes SET file=? WHERE id=?", json.dumps(new) if new else None, e["id"])
        return len(at), lost

    def doubles(self) -> list[dict]:
        """Videos of an episode that has another file, which is the one in use."""
        found = self.store.get("series_doubles", {})
        return [{"series": s["id"], "title": s["title"], **x} for s in self.store.all("SELECT id, title FROM series ORDER BY title") for x in found.get(str(s["id"]), [])]

    async def bin_doubles(self, paths: list[str]) -> int:
        """Only after the owner said so. Looks again first, because the list can be a day old."""
        done = 0
        for id in {x["series"] for x in self.doubles() if x["path"] in paths}:
            await self.look_at_files(id)
            async with self.disk:
                used = {e["file"]["path"] for e in self.parts(id) if e["file"]}
                now = [x for x in self.doubles() if x["series"] == id and x["path"] in paths and x["path"] not in used and (self.root / x["keep"]).is_file() and (self.root / x["path"]).is_file()]
                for x in now:
                    await asyncio.to_thread(files.recycle, self.root / x["path"], self.root)
            if now:
                self.note(self.one(id)["title"], f"Moved {len(now)} double file{'s' if len(now) != 1 else ''} to the bin", ", ".join(Path(x["path"]).name for x in now))
                done += len(now)
            await self.look_at_files(id)
        return done

    async def in_bin(self) -> list[dict]:
        await self.check(False)
        return [{k: v for k, v in x.items() if k != "parts"} for x in await asyncio.to_thread(files.in_bin, self.root)]

    async def delete_from_bin(self, paths: list[str]) -> int:
        """For good. Doesn't wait for a download that is being filed: that never touches what is in the bin already."""
        await self.check()
        gone, problem = await asyncio.to_thread(files.delete_from_bin, self.root, paths)
        for x in gone:
            note("deleted from the bin", path=x["path"], size=f"{x['size'] // 1048576}MB", subtitles=x["subtitles"])
        if gone:
            self.note("", f"You deleted from the bin: {len(gone)}", ", ".join(Path(x["path"]).name for x in gone))
        if problem:
            note("not everything could be deleted from the bin", asked=len(paths), deleted=len(gone), error=problem)
            raise ConnectorError(f"Not everything could be deleted: {problem}")
        return len(gone)

    async def sweep(self) -> None:
        """Once a day: what a crash or a removed download left behind, and belongs to nothing any more."""
        if self.sweeping.locked():
            return
        async with self.sweeping:
            done = self.store.get("series_swept", {})
            due = lambda what: time.time() - done.get(what, 0) > 86400
            for what, client in (("usenet", self.usenet), ("torrent", self.vpn)):
                if not due(what):
                    continue
                try:
                    gone = await client.ask("POST", "/sweep")
                except ConnectorError:
                    continue                    # the VPN is off, for example; next time then
                done[what] = time.time()
                self.store.put("series_swept", done)
                if gone:
                    self.note("", f"Cleaned up {sum(x['size'] for x in gone) / 1e9:.1f} GB of leftovers", ", ".join(x["name"] for x in gone))
            if due("files") and self.root.is_dir():
                for s in self.store.all("SELECT id, title, path FROM series"):
                    async with self.disk:
                        found = await asyncio.to_thread(files.left_halfway, self.root / s["path"], self.root)
                    if found:
                        self.note(s["title"], "Tidied up after filing that stopped halfway", ", ".join(found))
                    await self.look_at_files(s["id"])
                done["files"] = time.time()
                self.store.put("series_swept", done)

    # ---- choosing
    def judge(self, row: dict, every: list[dict] | None = None, cache: dict | None = None, by_hand: bool = False, target: dict | None = None) -> choose.Choice:
        p = names.parse(row["title"])
        every = every if every is not None else self.every()
        hit = choose.match_series(p, every, self.extra_names) if p else None
        s, season = hit or (None, None)
        if target and s and s["id"] != target["id"]:
            s = None
        if s and cache is not None:
            eps = cache.setdefault(s["id"], None) or self.parts(s["id"])
            cache[s["id"]] = eps
        else:
            eps = self.parts(s["id"]) if s else []
        found = choose.match_episodes(p, s, eps, season) if s else []
        return choose.judge(row, p, s, found, profile=s["profile"] if s else 5, blocked=self.blocked, under_way=self.under_way(), wanted_only=not by_hand, order=self.order(), bluray_first=self.bluray_first())

    def bluray_first(self) -> bool:
        """At the same resolution: does Bluray beat WEB even without subtitles? By itself subtitles decide first."""
        return bool(self.store.get("series_bluray_first", False))

    def order(self) -> list[str]:
        kept = list(self.store.get("series_order", choose.ORDER))
        if "both" not in kept and "dutch" in kept:          # saved before this one existed
            kept.insert(kept.index("dutch"), "both")
        return kept if sorted(kept) == sorted(choose.ORDER) else choose.ORDER

    def blocked(self, row: dict) -> bool:
        return self.store.one("SELECT 1 FROM refused_releases WHERE release=? AND source IN (?,'')", row["title"], row.get("source") or "") is not None

    def refuse(self, g: dict, why: str) -> None:
        self.store.run("INSERT OR REPLACE INTO refused_releases VALUES (?,?,?,?)", g["release"], g["source"], why, time.time())

    async def lift(self, id: int) -> None:
        """Someone wants this after all: every release that was refused before may be tried again."""
        s, count = self.one(id), 0
        for r in self.store.all("SELECT release, source FROM refused_releases"):
            p = names.parse(r["release"])
            if p and choose.match_series(p, [s], self.extra_names):
                self.store.run("DELETE FROM refused_releases WHERE release=? AND source=?", r["release"], r["source"])
                count += 1
        if count:
            self.note(s["title"], "Asked for again", f"{count} refused release{'s' if count != 1 else ''} may be tried again.")

    @staticmethod
    def plain_title(s: dict) -> str:
        return " ".join(names.R["PunctuationRegex"].sub(" ", s["title"].replace("'", "").replace("&", "and")).split())

    def questions(self, s: dict, wanted: list[dict], whole: bool) -> list[str]:
        """What to ask the indexers. Scene numbers when they exist, because uploads carry those."""
        titles = [self.plain_title(s)]
        for name, season in self.guide.scene_names(s["tvdb"]):
            if any(e["season"] == season for e in wanted):
                titles.append(" ".join(names.R["PunctuationRegex"].sub(" ", name).split()))
        out = []
        for t in dict.fromkeys(titles[:3]):
            for e in wanted[:1] if whole else wanted[:6]:
                season, number = (e["scene"] or [e["season"], e["number"]])[:2]
                if whole:
                    out.append(f"{t} S{season:02}")
                elif s["kind"] == "daily" and e["date"]:
                    out.append(f"{t} {e['date'].replace('-', ' ')}")
                elif s["kind"] == "anime" and (n := (e["scene"] or [0, 0, 0])[2] or e["absolute"]):
                    out += [f"{t} {n:02}", f"{t} S{season:02}E{number:02}"]
                else:
                    out.append(f"{t} S{season:02}E{number:02}")
        return list(dict.fromkeys(out))

    async def find(self, query: str, reuse: Reuse | None = None) -> tuple[list[dict], list[str]]:
        rows, errors = [], []
        for protocol in ("usenet", "torrent"):
            if not any(x["on"] and x["protocol"] == protocol for x in self.browser.indexers()):
                continue
            if (known := self.kept.get(query, protocol, reuse)) is not None:
                rows += known
                continue
            t, before, asked = time.monotonic(), len(rows), time.time()
            try:
                r, e = await self.browser.find("all", query, "series", protocol)
                rows, errors = rows + r, errors + e
                if not e:                   # without the answer of one indexer it isn't the whole choice
                    self.kept.put(query, protocol, asked, r)
            except ConnectorError as e:
                errors.append(str(e))
            note("searched", protocol=protocol, query=query or "(newest)", results=len(rows) - before, seconds=round(time.monotonic() - t, 1), errors=errors[-3:])
        return rows, errors

    async def look(self, s: dict, eps: list[dict], wanted: list[dict], whole: bool, by_hand: bool = False, ask: list[str] | None = None, reuse: Reuse | None = None) -> tuple[list[choose.Choice], list[str]]:
        seen, errors = {}, []
        for q in ask or self.questions(s, wanted, whole):
            rows, e = await self.find(q, reuse)
            errors += e
            for r in rows:
                seen.setdefault((r["title"], r.get("source")), r)
        # by hand the series is known, so a name that also fits another one is fine
        every, cache = [s] if by_hand else self.every(), {s["id"]: eps}
        choices, ids = [self.judge(r, every, cache, by_hand, s) for r in seen.values()], {e["id"] for e in wanted}
        for r in self.kept.newest(reuse):
            if (r["title"], r.get("source")) not in seen and (c := self.judge(r, every, cache, by_hand, s)).episodes and {e["id"] for e in c.episodes} <= ids:
                choices.append(c)
        return sorted(choices, key=lambda c: (c.ok, c.score or (-1,)), reverse=True), list(dict.fromkeys(errors))

    # what still has to be looked for survives a restart, and a moment in which no indexer could be reached
    def owe(self, ids, tries: int = 0) -> None:
        """Looked for again after a minute, then two, and at last every hour."""
        owed = self.store.get("series_owed", {})
        when = time.time() + min(3600, 60 * 2 ** min(tries, 6))
        self.store.put("series_owed", owed | {str(i): [when, tries] for i in ids})

    def settled(self, ids) -> None:
        owed = self.store.get("series_owed", {})
        if gone := {str(i) for i in ids} & set(owed):
            self.store.put("series_owed", {k: v for k, v in owed.items() if k not in gone})

    @staticmethod
    def about(choices: list[choose.Choice], e: dict) -> list[choose.Choice]:
        return [c for c in choices if any(x["id"] == e["id"] for x in c.episodes)]

    def plans(self, s: dict, eps: list[dict]) -> dict[int, dict]:
        """What happens next for each episode, and from when. The same rules as in search_owed and _upkeep."""
        missed = self.latest.missed_until()
        ticked = self.line.waiting.get(str(s["id"]), [])           # None is everything
        out, now, busy, owed = {}, time.time(), self.under_way(), self.store.get("series_owed", {}) if self.mode == "on" else {}
        wanted = lambda e: s["monitored"] and e["monitored"] and e["season"] and e["aired"] and not e["file"]
        # while an episode is new and missing, its series gets a round every day, and older missing ones go along
        rounds = [(max(airs(e) + 6 * 3600, e["searched"] + 86400), airs(e) + 14 * 86400) for e in eps if wanted(e)]
        for e in eps:
            state, at = "news", None            # too long ago for a search of its own
            if e["file"]:
                state = "done"
            elif e["id"] in busy:
                state = "busy"
            elif not (s["monitored"] and e["monitored"] and e["season"]):
                state = "unwatched"
            elif not e["aired"]:
                state, at = "waiting", airs(e)
            elif s["id"] in self.searching and str(e["id"]) in owed:
                state = "now"
            elif ticked is None or e["id"] in ticked:
                state = "soon"
            else:
                if str(e["id"]) in owed:
                    at = owed[str(e["id"])][0]
                else:
                    at = min((t for first, end in rounds if (t := max(first, e["searched"] + 86400)) <= end and end > now), default=None)
                    if e["searched"] < missed:
                        again = max(missed, e["searched"] + 86400)
                        at = again if at is None else min(at, again)
                if at is not None:
                    state = "planned" if at > now else "soon"
            out[e["id"]] = {"state": state, "at": at}
        return out

    def looked(self, id: int) -> dict:
        """When each episode was last searched for, what that came to, and what comes next."""
        s, eps = self.one(id), self.parts(id)
        last, plans = self.past.last(e["id"] for e in eps), self.plans(s, eps)
        return {"items": {e["id"]: {"at": e["searched"] or None, "last": last.get(e["id"]), "next": plans[e["id"]]} for e in eps}, "news": self.latest.about(self.browser), "indexers": any(x["on"] for x in self.browser.indexers())}

    async def search_owed(self) -> None:
        owed = self.store.get("series_owed", {})
        due: dict[int, list[int]] = {}
        for k, (when, _) in owed.items():
            if when <= time.time():
                e = self.store.one("SELECT series_id, file FROM episodes WHERE id=?", int(k))
                if e and not e["file"] and int(k) not in self.under_way():
                    due.setdefault(e["series_id"], []).append(int(k))
                else:
                    self.settled([k])
        for id, ids in due.items():
            if id not in self.searching:
                await self.search(id, only=ids)

    async def search(self, id: int, season: int | None = None, only: list[int] | None = None, again: bool = False) -> int:
        """Looks for everything that is missing, whole seasons first. Returns how many were taken. With again the results of the last hour come first."""
        if id in self.searching:
            if only:                        # a download failed while the search was still going: that one comes right after
                after = self.again.setdefault(id, {})
                after |= {e: again and after.get(e, True) for e in only}
            return 0
        self.searching.add(id)
        taken = 0
        try:
            s = self.one(id)
            def due():
                busy = self.under_way()
                return [e for e in self.parts(id) if e["monitored"] and e["aired"] and not e["file"] and e["season"] and e["id"] not in busy
                        and (season is None or e["season"] == season) and (only is None or e["id"] in only)]
            todo = due()
            tries = {int(k): n for k, (_, n) in self.store.get("series_owed", {}).items()}
            self.owe([e["id"] for e in todo])
            self.settled(set(only or ()) - {e["id"] for e in todo})
            for n in sorted({e["season"] for e in todo}):
                eps = self.parts(id)
                part, all_ = [e for e in todo if e["season"] == n], [e for e in eps if e["season"] == n]
                if len(part) > 2 and len(part) >= len(all_) * .6 and all(e["aired"] for e in all_):
                    async def whole(reuse: Reuse | None) -> int:
                        choices, errors = await self.look(s, eps, all_, whole=True, reuse=reuse)
                        return await self.season(s, choices, reuse, errors)
                    taken += await twice(whole, again)
            alone = []
            for e in due():
                choices, errors = [], []

                async def single(reuse: Reuse | None) -> int:
                    nonlocal choices, errors
                    choices, errors = await self.look(s, self.parts(id), [e], whole=False, reuse=reuse)
                    return await self.best(choices, errors=errors)
                got = await twice(single, again)
                taken += got
                if errors and not choices or not got and any(c.ok for c in choices):     # nobody could be asked, or a downloader is still starting
                    self.owe([e["id"]], tries.get(e["id"], 0) + 1)
                    self.past.add(e["id"], "later", self.about(choices, e), errors)
                    if not tries.get(e["id"]):
                        self.note(s["title"], f"S{e['season']:02}E{e['number']:02} is tried again later", " ".join(errors) or "The downloader didn't take it.")
                    continue
                self.settled([e["id"]])
                self.store.run("UPDATE episodes SET searched=? WHERE id=?", time.time(), e["id"])
                if not got:
                    mine = self.about(choices, e)
                    self.past.add(e["id"], "unsuitable" if mine else "nothing", mine, errors)
                if not got and e["id"] in self.store.get("series_apart", []):
                    alone.append(e)
                elif not got:
                    why = choices[0].why[0] if choices and choices[0].why else "Nothing was found."
                    self.note(s["title"], f"Nothing suitable for S{e['season']:02}E{e['number']:02}", " ".join([f"{len(choices)} results. Best: {choices[0].row['title']}. {why}" if choices else why, *errors]))
                await asyncio.sleep(1)
            taken += await self.back_to_season(s, alone, again)
            self.settled({e["id"] for e in todo} & set(self.under_way()))        # taken as a whole season
        finally:
            self.searching.discard(id)
            if rest := self.again.pop(id, None):
                self.later(self.search(id, only=list(rest), again=all(rest.values())))
        return taken

    async def apart(self, pack: choose.Choice | None, wanted: list[dict], look) -> list[list[choose.Choice]]:
        """The separate episodes to take instead of a season in one piece, because they fit the order that was set better. Of each the best one first.

        look(episodes, whole) gives what there is, best first.
        """
        order, out, covered = self.order(), [], set()
        most = pack.parsed.quality.name if pack else ""       # a better picture is no reason to take a season apart
        first = self.bluray_first()
        mine = choose.wishes(pack.row, pack.parsed.quality.name, order, True, most, first) if pack else ()
        ideal = {"title": "", "subs": ["Dutch", "English"]}
        if pack and choose.wishes(ideal, pack.parsed.quality.name, order, False, most, first) <= mine:
            return []

        def wins(c: choose.Choice) -> bool:
            return c.ok and not c.parsed.full_season and choose.wishes(c.row, c.parsed.quality.name, order, False, most, first) > mine
        for e in wanted:
            if e["id"] in covered:
                continue
            if fits := [c for c in await look([e], False) if wins(c)]:
                out.append(fits)
                covered |= {x["id"] for x in fits[0].episodes}
        return out

    async def season(self, s: dict, choices: list[choose.Choice], reuse: Reuse | None = None, errors: list[str] = []) -> int:
        """Takes a season in one piece, or separate episodes with better subtitles and the season only for the rest."""
        good = [c for c in choices if c.ok]
        if not good:
            return 0
        if not good[0].parsed.full_season or len({e["season"] for e in good[0].episodes}) > 1:      # several seasons in one: too many episodes to look for apart
            return await self.best(good, choices, errors)
        looked: list[list[choose.Choice]] = []

        async def look(what: list[dict], whole: bool) -> list[choose.Choice]:
            await asyncio.sleep(1)
            looked.append((await self.look(s, self.parts(s["id"]), what, whole, reuse=reuse))[0])
            return looked[-1]
        taken = 0
        apart = await self.apart(good[0], [e for e in good[0].episodes if not e["file"]], look)
        for fits in apart:
            there = next(found for found in looked if any(c is fits[0] for c in found))
            if await self.best(fits, there, season={"as": "apart", "pack": good[0]}):
                taken += 1
        if not taken:
            return await self.best(good, choices, errors, None if apart else {"as": "whole"})
        busy = self.under_way()
        ids = {e["id"] for e in good[0].episodes}
        # when one of these fails and there is no other, the season is still there
        self.store.put("series_apart", [*{*self.store.get("series_apart", []), *(ids & set(busy))}])
        rest = {e["id"] for e in good[0].episodes if e["id"] not in busy and not e["file"]}
        return taken + (await self.rest_of(good, rest, choices, {"as": "rest"}) if rest else 0)

    async def rest_of(self, packs: list[choose.Choice], ids: set[int], among: list[choose.Choice], season: dict) -> int:
        """Takes a season for only these episodes: the others in it are left alone."""
        for c in packs:
            c.episodes = [e for e in c.episodes if e["id"] in ids]
            g = self.store.one("SELECT id, episodes FROM grabs WHERE release=? AND source=? AND state='downloading'", c.row["title"], c.row.get("source") or "")
            if g and c.ok and c.episodes:           # it is on its way already, for another episode
                self.store.run("UPDATE grabs SET episodes=? WHERE id=?", json.dumps(sorted({*json.loads(g["episodes"]), *(e["id"] for e in c.episodes)})), g["id"])
                return 1
        return await self.best([c for c in packs if c.episodes], among, season=season)

    async def back_to_season(self, s: dict, alone: list[dict], again: bool = False) -> int:
        """For episodes that were taken separately because of their subtitles, and of which that failed."""
        taken = 0
        for n in sorted({e["season"] for e in alone}):
            ids = {e["id"] for e in alone if e["season"] == n}
            eps = self.parts(s["id"])

            async def whole(reuse: Reuse | None) -> int:
                choices, _ = await self.look(s, eps, [e for e in eps if e["season"] == n], whole=True, reuse=reuse)
                return await self.rest_of([c for c in choices if c.ok and c.parsed.full_season], ids, choices, {"as": "back"})
            got = await twice(whole, again)
            taken += got
            if got:
                self.store.put("series_apart", [i for i in self.store.get("series_apart", []) if i not in ids])
            else:
                self.note(s["title"], "Nothing suitable for " + ", ".join(f"S{e['season']:02}E{e['number']:02}" for e in alone if e["id"] in ids), "Nothing was found.")
        return taken

    async def best(self, choices: list[choose.Choice], among: list[choose.Choice] | None = None, errors: list[str] = [], season: dict | None = None) -> int:
        """Takes the best one, and the next when that one can't be fetched. among, errors and season are for writing down why (picked.py)."""
        failed: list[choose.Choice] = []
        for c in [c for c in choices if c.ok][:4]:
            try:
                await self.take(c, among=choices if among is None else among, failed=failed, errors=errors, season=season)
                return 1
            except ConnectorError as e:
                failed.append(c)
                self.note("", "Could not start", f"{c.row['title']}: {e}")
        return 0

    async def take(self, c: choose.Choice, by_hand: bool = False, among: list[choose.Choice] = [], failed: list[choose.Choice] = [], errors: list[str] = [], season: dict | None = None) -> None:
        s = self.one(c.episodes[0]["series_id"])
        where = ", ".join(f"S{e['season']:02}E{e['number']:02}" for e in c.episodes[:3]) + (f" and {len(c.episodes) - 3} more" if len(c.episodes) > 3 else "")
        q, state = c.parsed.quality, "downloading"
        if self.mode != "on":
            job, state = "", "trial"
        else:
            job = await self.download(c.row)
        now = time.time()
        self.store.run("INSERT INTO grabs (id,series_id,episodes,release,protocol,job,source,size,quality,state,created,moved,manual) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", self.number(), s["id"], json.dumps([e["id"] for e in c.episodes]),
                       c.row["title"], c.row["protocol"], job, c.row.get("source") or "", c.row["size"], json.dumps({"quality": q.name, "version": q.version, "real": q.real, "group": c.parsed.group or ""}), state, now, now, int(by_hand))
        if state != "trial":
            event = record(self.store, "grab", "series", s["title"], n=len(c.episodes), size=c.row["size"], source=c.row.get("source"), protocol=c.row["protocol"], release=c.row["title"])
            try:
                why = picked.of_episodes(c, among or [c], self.order(), "hand" if by_hand else HOW.get(), failed, season, self.bluray_first())
                keep_why(self.store, event, why | {"errors": [str(e)[:300] for e in errors[:5]]})
            except Exception as e:          # it is being downloaded, and that is what counts
                note.failed("series: why it was chosen", e)
        for e in c.episodes:
            self.past.add(e["id"], "trial" if state == "trial" else "taken", row=c.row, how="list" if by_hand else "")
        self.note(s["title"], f"{'Would download' if state == 'trial' else 'Downloading'} {where}", f"{c.row['title']} from {c.row.get('source')}" + (". You chose this one." if by_hand else found_earlier(c.row)))

    # ---- downloads
    def number(self) -> int:
        """For a new download. Never one that was used before: what was removed stays in stopped, so a second one with that number would never be filed."""
        self.last += 1
        return self.last

    async def download(self, row: dict) -> str:
        """Only starts it. Gives the number that the downloader knows it by."""
        if row["protocol"] == "usenet":
            data = await self.browser.nzb_of(row)
            return (await self.usenet.ask("POST", "/jobs", json={"file": data, "name": row["title"], "place": self.kind}))["id"]
        got = await self.browser.torrent_of(row)
        return (await self.vpn.ask("POST", "/torrents", json={"place": self.kind, "magnet": got.get("magnet"), "file": got.get("data")}))["hash"]

    def landed(self, protocol: str, j: dict) -> Path | None:
        """Where a download is, once it is complete."""
        if protocol == "usenet":
            return (self.root if j["result"].startswith(INCOMING + "/") else self.downloads / "NzbDownloads") / j["result"] if j["state"] == "done" else None
        return (self.root / SHARED if j.get("shared") else self.downloads / "Torrent downloads" / j["folder"]) / j["name"] if j["state"] in COMPLETE and j["size"] else None

    borrowed = staticmethod(lambda protocol, job: False)        # whether a download is only there for its subtitles

    async def jobs(self) -> dict[str, dict]:
        out = {}
        waiting = {g["protocol"] for g in self.store.all("SELECT DISTINCT protocol FROM grabs WHERE state IN ('downloading','attention')")}
        for protocol, client, path in (("usenet", self.usenet, "/jobs"), ("torrent", self.vpn, "/torrents")):
            if protocol in waiting:
                try:
                    out |= {j.get("id") or j["hash"]: j for j in await client.ask("GET", path)}
                    out[protocol] = {"seen": True}
                except ConnectorError:
                    pass
        return out

    def discard(self, g: dict) -> None:
        """Whatever this download put in the downloads folder has to go. Remembered until that has worked."""
        if g["job"]:
            self.store.run("INSERT OR IGNORE INTO leftovers VALUES (?,?)", g["protocol"], g["job"])

    async def clear_up(self) -> None:
        """Nothing that was downloaded automatically stays behind. Torrents share first, up to the ratio or the number of days."""
        shared = self.store.all("SELECT * FROM grabs WHERE state='done' AND protocol='torrent'")
        if shared:
            try:
                jobs = {j["hash"]: j for j in await self.vpn.ask("GET", "/torrents")}
            except ConnectorError:
                jobs = None
            days = self.store.get("series_share_days", SHARE_DAYS)
            for g in shared if jobs is not None else []:
                j = jobs.get(g["job"])
                if not j or j["state"] == "done" or time.time() - g["moved"] > days * 86400:
                    self.discard(g)
                    self.store.run("UPDATE grabs SET state='cleared' WHERE id=?", g["id"])
        await self.clear_leftovers()

    async def clear_leftovers(self) -> None:
        for x in self.store.all("SELECT * FROM leftovers"):
            client, path = (self.usenet, "/jobs") if x["protocol"] == "usenet" else (self.vpn, "/torrents")
            try:
                if any((j.get("id") or j["hash"]) == x["job"] for j in await client.ask("GET", path)):
                    await client.ask("DELETE", f"{path}/{x['job']}", params={"files": True})
                self.store.run("DELETE FROM leftovers WHERE protocol=? AND job=?", x["protocol"], x["job"])
            except ConnectorError:
                pass            # the VPN is off, for example; next time then

    async def follow_downloads(self) -> None:
        for g in self.store.all("SELECT * FROM grabs WHERE state='importing'"):
            if g["id"] not in self.at_work:             # shouldn't happen, but then it may not stay like that forever
                note("filing ended without a result", number=g["id"], release=g["release"], stopped=g["id"] in self.stopped)
                self.store.run("UPDATE grabs SET state='attention', problem='Filing stopped halfway.', moved=? WHERE id=?", time.time(), g["id"])
        self.store.run("UPDATE grabs SET state='downloading' WHERE state='attention' AND moved < ?", time.time() - RETRY)
        asked = time.time()
        jobs = await self.jobs()
        for g in self.store.all("SELECT * FROM grabs WHERE state='downloading'"):
            if g["created"] >= asked:
                continue                    # started while the list was on its way, so it can't be in there
            if g["protocol"] not in jobs:
                continue                    # that client doesn't answer now
            j = jobs.get(g["job"])
            if not j:
                note("a download is gone from its downloader", number=g["id"], release=g["release"])
                self.store.run("DELETE FROM grabs WHERE id=?", g["id"])      # taken out by hand
                continue
            # time in which nobody looked (VPN down, container off) doesn't count as standing still
            unseen = time.monotonic() - self.watched.get(g["id"], -1e9) > 300
            self.watched[g["id"]] = time.monotonic()
            if unseen or (j.get("done") or 0) > g["done"] or j["state"] in ("queued", "paused", "waiting", "checking"):
                self.store.run("UPDATE grabs SET done=?, moved=? WHERE id=?", j.get("done") or 0, time.time(), g["id"])
            elif g["protocol"] == "torrent" and j["state"] in ("downloading", "finding details") and time.time() - g["moved"] > (hours := self.store.get("series_stalled", STALLED)) * 3600:
                await self.failed(g, f"Nothing came in for {hours} hour{'s' if hours != 1 else ''}.")
                continue
            if j["state"] == "failed" or j["state"] == "error":
                await self.failed(g, j.get("message") or j.get("error") or "The download failed.")
            elif source := self.landed(g["protocol"], j):
                self.file_later(g, source, move=g["protocol"] == "usenet")          # a torrent keeps sharing

    def file_later(self, g: dict, source: Path, move: bool) -> None:
        """Copying a season takes minutes, and a failed download shouldn't have to wait for that."""
        self.store.run("UPDATE grabs SET state='importing' WHERE id=?", g["id"])

        asked = time.monotonic()
        note("ready to be filed", number=g["id"], release=g["release"], source=source, busy=self.disk.locked())

        async def work():
            try:
                await self.bring_in(g, source, move)
            except BaseException:
                self.store.run("UPDATE grabs SET state='attention', problem='Filing stopped halfway.', moved=? WHERE id=? AND state='importing'", time.time(), g["id"])
                raise
            finally:
                self.copied.pop(g["id"], None)
                self.at_work.discard(g["id"])
            await self.clear_up()
            note("done with filing", release=g["release"], seconds=round(time.monotonic() - asked, 1))
        self.at_work.add(g["id"])
        self.later(work())

    async def find_strays(self) -> None:
        """Downloads for a series that no longer belong to anything here would stay in the list forever."""
        now, seen = time.monotonic(), {}
        for protocol, client, path in (("usenet", self.usenet, "/jobs"), ("torrent", self.vpn, "/torrents")):
            try:
                rows = await client.ask("GET", path)
            except ConnectorError:
                seen |= {k: t for k, t in self.strays.items() if k[0] == protocol}
                continue
            for j in rows:
                key = protocol, j.get("id") or j["hash"]
                if (j.get("place") or j.get("folder")) != "TV Downloads" or self.store.one("SELECT 1 FROM grabs WHERE protocol=? AND job=?", *key) or self.store.one("SELECT 1 FROM leftovers WHERE protocol=? AND job=?", *key) or self.borrowed(*key):
                    continue
                seen[key] = self.strays.get(key, now)
                if now - seen[key] < STRAY:
                    continue                # may have been started this very moment
                c = self.judge({"title": j["name"], "size": j.get("size") or 0, "protocol": protocol, "source": ""}, by_hand=True)
                if c.episodes:
                    note("a download without a series was taken back in", release=j["name"], job=key[1])
                    q, when = c.parsed.quality, time.time()
                    self.store.run("INSERT INTO grabs (id,series_id,episodes,release,protocol,job,source,size,quality,state,created,moved,manual) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", self.number(), c.episodes[0]["series_id"], json.dumps([e["id"] for e in c.episodes]),
                                   j["name"], protocol, key[1], "", j.get("size") or 0, json.dumps({"quality": q.name, "version": q.version, "real": q.real, "group": c.parsed.group or ""}), "downloading", when, when, 0)
                elif j["state"] == "failed":
                    self.discard({"protocol": protocol, "job": key[1]})
        self.strays = seen

    async def failed(self, g: dict, why: str) -> None:
        self.refuse(g, why)
        self.discard(g)
        self.store.run("DELETE FROM grabs WHERE id=?", g["id"])
        about_grab(self.store, "failed", "series", self.one(g["series_id"])["title"], g, why)
        self.note(self.one(g["series_id"])["title"], "Download failed" + (", looking for another" if self.mode == "on" else ""), f"{g['release']}: {why}")
        if self.mode == "on":
            self.owe(json.loads(g["episodes"]))
            self.later(self.search(g["series_id"], only=json.loads(g["episodes"]), again=True))

    async def bring_in(self, g: dict, source: Path, move: bool) -> None:
        self.store.run("UPDATE grabs SET state='importing' WHERE id=?", g["id"])
        s = self.one(g["series_id"])
        try:
            async with self.disk:
                count, extra = await asyncio.to_thread(self.import_files, g, s, source, move)
        except (files.Stopped, files.ImportProblem, OSError) as e:
            if g["id"] in self.stopped:
                note("not filed, because it was removed", number=g["id"], release=g["release"])
            else:
                await self.not_filed(g, s, e)
            return
        self.store.run("UPDATE grabs SET state=?, problem='', moved=? WHERE id=?", "done" if g["protocol"] == "torrent" else "cleared", time.time(), g["id"])
        if g["protocol"] == "usenet":
            self.discard(g)
        meant = set(json.loads(g["episodes"]))
        missed = [e["id"] for e in self.parts(s["id"]) if e["id"] in meant and not e["file"]]
        if missed:              # otherwise the same incomplete one would be chosen again
            self.refuse(g, "It didn't hold every episode it promised.")
            if self.mode == "on":
                self.owe(missed)
                self.later(self.search(s["id"], only=missed, again=True))
        if count:
            about_grab(self.store, "filed", "series", s["title"], g | {"episodes": json.dumps([0] * count)})
            self.ready("series")
            self.filed("series", [e["id"] for e in self.parts(s["id"]) if e["id"] in meant and e["file"] and e["file"]["release"] == g["release"]])
        self.note(s["title"], f"Filed {count} episode{'s' if count != 1 else ''}" if count else "Not filed: what you have is as good",
                  g["release"] + (f". Not an episode that was asked for: {', '.join(extra[:5])}" if extra else ""))

    async def not_filed(self, g: dict, s: dict, e: Exception) -> None:
        if isinstance(e, files.Unusable):
            await self.failed(g, str(e))
            return
        # something here, like a full disk; tried again later
        self.store.run("UPDATE grabs SET state='attention', problem=?, moved=? WHERE id=?", str(e), time.time(), g["id"])
        if g["problem"] != str(e):
            self.note(s["title"], "Downloaded, but not filed yet", f"{g['release']}: {e}")

    def import_files(self, g: dict, s: dict, source: Path, move: bool) -> tuple[int, list[str]]:
        if not source.exists():
            there = any(p.is_dir() and any(p.iterdir()) for p in (self.downloads / "NzbDownloads", self.downloads / "Torrent downloads"))
            raise (files.Unusable if there else files.ImportProblem)("The downloaded files can't be found.")
        meant, eps = set(json.loads(g["episodes"])), self.parts(s["id"])
        whole = names.parse(g["release"])
        found, plan, left, enough = files.videos(source), [], [], False
        if not found:
            raise files.Unusable("There is no video in this download.")
        wanted = [e for e in eps if e["id"] in meant]
        for path in found:
            p = names.parse_path(str(path))
            if len(found) > 1 and not names.parse(path.name):
                # the folder says which episode this is, but that can't be true for every video in it
                around = names.parse(path.parent.name)
                if around and not around.full_season and sum(x.parent == path.parent for x in found) > 1:
                    p = None
            hit = []
            if len(found) == 1 and not (whole and whole.full_season):
                hit = wanted            # one video for what we asked: the file's own name may be nonsense
                if p and p.title and p.episodes and not p.full_season and (own := choose.match_series(p, [s], self.extra_names)):
                    said = choose.match_episodes(p, s, eps, own[1])
                    if said and not {e["id"] for e in said} & meant and not g["manual"]:
                        raise files.Unusable(f"The file says it is S{said[0]['season']:02}E{said[0]['number']:02}, which is not what was asked for.")
            elif p and not p.full_season:
                own = choose.match_series(p, [s], self.extra_names) if p.title else None
                hit = [e for e in choose.match_episodes(p, s, eps, own[1] if own else None) if e["id"] in meant]
            if not hit:
                left.append(path.name)
                continue
            # what the release promised counts when the file name says nothing
            q = p.quality if p and p.quality.source_from == "Name" else whole.quality if whole else names.quality(path.name)
            old = [e["file"] for e in hit if e["file"]]
            group = (p.group if p else None) or (whole.group if whole else None)
            if old and not g["manual"] and (any(f.get("manual") for f in old) or not any(choose.better(q, group, f) for f in old)):
                enough = True
                continue
            plan.append((path, hit, q, group, (p or whole).languages if p or whole else []))
        if not plan and g["manual"] and len(wanted) == 1:       # the names say nothing, but you did
            path = max(found, key=lambda p: p.stat().st_size)
            left.remove(path.name)
            plan.append((path, wanted, whole.quality if whole else names.quality(g["release"]), whole.group if whole else None, whole.languages if whole else []))
        if not plan and enough:
            return 0, left
        if not plan:
            raise files.Unusable("None of the files could be matched with the episodes that were asked for.")
        # two videos for one episode: the largest is the episode
        plan.sort(key=lambda x: -x[0].stat().st_size)
        taken: set[int] = set()
        for item in list(plan):
            ids = {e["id"] for e in item[1]}
            if ids & taken:
                plan.remove(item)
                left.append(item[0].name)
            taken |= ids
        def going(n: int = 0) -> None:
            if g["id"] in self.stopped:
                raise files.Stopped
            c = self.copied[g["id"]]
            c[0] += n
            now = time.monotonic()
            if now - c[2] >= 3:                 # the speed of the last few seconds
                c[4], c[2], c[3] = (c[0] - c[3]) / (now - c[2]), now, c[0]
                note.seldom("copy speed", 10, "copying", done=f"{c[0] // 1048576}MB", of=f"{c[1] // 1048576}MB", speed=speed(c[4], 1))
        self.copied[g["id"]] = [0, sum(x[0].stat().st_size for x in plan), time.monotonic(), 0, 0.0]
        more = subs.from_folders(source, found, {x[0]: [s["title"], *(e["title"] for e in x[1])] for x in plan}, g["release"])
        if more:
            note("subtitles from a folder of their own", release=g["release"], count=sum(len(x) for x in more.values()))
        came = [picked.came_with(path, more.get(path, [])) for path, *_ in plan]          # while it is all still where it was downloaded
        for path, hit, q, group, languages in plan:
            going()
            ids = {e["id"] for e in hit}
            keep = frozenset(e["file"]["path"] for e in self.parts(s["id"]) if e["file"] and e["id"] not in ids)
            target = files.place(path, s, hit, q, self.root, move, going, keep, more.get(path, []))
            f = files.describe(target, self.root, q, group, languages, g["release"]) | ({"manual": True} if g["manual"] else {})
            there = tracks.look(target)
            f["subs"] = sorted({x["language"].split("-")[0] for x in [*(there["built_in"] or []), *there["separate"]] if x["language"] and not x["forced"]})
            for e in hit:
                self.store.run("UPDATE episodes SET file=? WHERE id=?", json.dumps(f), e["id"])
        keep_came(self.store, "series", g["release"], picked.together(came))
        return sum(len(x[1]) for x in plan), left

    async def retry_import(self, id: int) -> None:
        self.store.run("UPDATE grabs SET state='downloading', problem='' WHERE id=? AND state='attention'", id)

    # ---- everything that happens by itself
    async def news(self) -> None:
        await started_by("news", self._news())

    async def _news(self) -> None:
        """The latest uploads of all indexers, held against what is wanted."""
        rows, _ = await self.latest.check(self.browser, "series")
        self.next_news = self.latest.next()
        self.kept.saw(rows)
        every, cache, good = self.every(), {}, {}
        for n, r in enumerate(rows):
            if n % 20 == 19:
                await asyncio.sleep(0)          # after a long time off there can be many
            c = self.judge(r, every, cache)
            if c.ok:
                good.setdefault(tuple(e["id"] for e in c.episodes), []).append(c)
        for group in sorted(good.values(), key=lambda g: -len(g[0].episodes)):
            c = max(group, key=lambda c: c.score)
            if not all(e["id"] in self.under_way() for e in c.episodes):
                group.sort(key=lambda c: c.score, reverse=True)
                if c.parsed.full_season:
                    await self.season(self.one(c.episodes[0]["series_id"]), group)
                else:
                    if hints.read(c.row)["points"] < hints.BOTH:       # perhaps another one, that just isn't among the latest, has them
                        s = self.one(c.episodes[0]["series_id"])
                        more, _ = await self.look(s, self.parts(s["id"]), c.episodes, whole=False)
                        known = {(x.row["title"], x.row.get("source")) for x in group}
                        ids = {e["id"] for e in c.episodes}
                        group += [x for x in more if x.ok and {e["id"] for e in x.episodes} == ids and (x.row["title"], x.row.get("source")) not in known]
                        group.sort(key=lambda c: c.score, reverse=True)
                    await self.best(group)

    async def upkeep(self) -> None:
        if not self.tidying.locked():
            async with self.tidying:
                await self._upkeep()

    async def _upkeep(self) -> None:
        if self.mode == "trial":
            await self.compare_choices()
        for s in self.store.all("SELECT id, maze, ended, refreshed FROM series ORDER BY refreshed"):
            if time.time() - s["refreshed"] > (7 * 86400 if s["ended"] and s["maze"] else HALF_DAY):
                if not s["maze"]:
                    try:
                        await self.look_again(s["id"])
                    except ConnectorError:
                        pass                # its own list works without TVmaze
                try:
                    await self.refresh(s["id"])
                    await self.look_at_files(s["id"])
                except ConnectorError as e:
                    if "TVmaze" in str(e):
                        break
        there = await asyncio.to_thread(self.posters.names)
        for s in self.store.all("SELECT tvdb, poster FROM series WHERE poster IS NOT NULL"):
            if self.posters.name("series", s["tvdb"], s["poster"]) not in there:
                await self.posters.keep("series", s["tvdb"], s["poster"])
        # an episode that aired and didn't come by in the news gets a search of its own
        old = self.store.all("SELECT DISTINCT e.series_id FROM episodes e JOIN series s ON s.id=e.series_id WHERE e.monitored AND s.monitored AND e.file IS NULL AND e.season>0 "
                             "AND COALESCE(e.stamp, e.date) BETWEEN ? AND ? AND e.searched < ?", (datetime.now(timezone.utc) - timedelta(days=14)).isoformat(),
                             (datetime.now(timezone.utc) - timedelta(hours=6)).isoformat(), time.time() - 86400)
        for r in old[:10]:
            ids = [e["id"] for e in self.parts(r["series_id"]) if e["aired"] and not e["file"] and e["monitored"] and time.time() - e["searched"] > 86400]
            await self.search(r["series_id"], only=ids)
        # an upload may have gone by unseen: then everything that is missing is searched for once, a few at a time
        if missed := self.latest.missed_until():
            rest: dict[int, list[int]] = {}
            for e in self.store.all("SELECT e.id, e.series_id, e.stamp, e.date FROM episodes e JOIN series s ON s.id=e.series_id WHERE e.monitored AND s.monitored AND e.file IS NULL AND e.season>0 AND e.searched < ? "
                                    "ORDER BY COALESCE(e.stamp, e.date) DESC", min(missed, time.time() - 86400)):
                if aired(e) and e["id"] not in self.under_way() and sum(map(len, rest.values())) < 10:
                    rest.setdefault(e["series_id"], []).append(e["id"])
            for id, ids in rest.items():
                await self.search(id, only=ids)
        if self.mode == "on" and self.root.is_dir():
            async with self.disk:
                gone = await asyncio.to_thread(files.empty_bin, self.root)
            if gone:
                self.note("", f"Deleted from the bin after 30 days: {len(gone)}", ", ".join(gone))

    async def keep(self) -> None:
        self.store.run("UPDATE grabs SET state='downloading' WHERE state='importing'")
        upkeep = strays = owed = sweep = 0.0
        if self.store.get("series_owed") is None:           # before this was remembered, a restart could lose a search
            self.store.put("series_owed", {})
            self.owe([r["id"] for r in self.store.all("SELECT e.id FROM episodes e JOIN series s ON s.id=e.series_id WHERE e.monitored AND s.monitored AND e.file IS NULL AND e.season>0 AND e.searched > ?", time.time() - 2 * 86400)])
        while True:
            try:
                # what was started before a switch back to Sonarr is still finished and cleared
                await self.follow_downloads()
                await self.clear_up()
                if self.mode == "on" and time.monotonic() > strays:
                    strays = time.monotonic() + STRAY / 2
                    await self.find_strays()
                if self.mode == "on" and time.monotonic() > owed:
                    owed = time.monotonic() + 30
                    self.later(self.mover.recover())
                    self.later(self.search_owed())
                    self.line.go()
                if self.mode == "on" and time.monotonic() > sweep:
                    sweep = time.monotonic() + QUARTER * 2
                    self.later(self.sweep())
                if self.mode != "off":
                    if time.monotonic() > self.next_news:
                        self.next_news = time.monotonic() + QUARTER
                        self.later(self.news())
                    if time.monotonic() > upkeep:
                        upkeep = time.monotonic() + QUARTER * 2
                        self.later(self.upkeep())
            except ConnectorError:
                pass
            except Exception as e:          # this loop must never end
                print("Series:", repr(e), flush=True)
                note.failed("series, unexpected", e)
            # while something comes in: look often, so a failed download is followed by the next one right away
            await asyncio.sleep(3 if self.under_way() else 10)

    # ---- taking over from Sonarr
    async def copy_from(self, sonarr) -> None:
        """Copies the list from Sonarr, and compares. Reads only: nothing in Sonarr or on disk changes."""
        await self.check(write=False)
        if self.copying and not self.copying["ended"]:
            raise ConnectorError("The list is being copied already.")
        shows, self._profiles = await sonarr.get("series"), {p["id"]: p for p in await sonarr.get("qualityprofile")}
        if shows and not any((self.root / self.folder_of(x)).is_dir() for x in shows):
            raise ConnectorError("None of Sonarr's series folders are in the series folder of Thuisbios. The line in your compose file points to another folder.")
        self.copying = {"total": len(shows), "at": 0, "copied": 0, "skipped": [], "ended": False}
        self.later(self._copy(sonarr, shows, self.copying))

    @staticmethod
    def folder_of(x: dict) -> str:
        return str(x.get("path") or "").replace("\\", "/").rstrip("/").rsplit("/", 1)[-1] or "-"

    async def _copy(self, sonarr, shows: list[dict], job: dict) -> None:
        try:
            for x in shows:
                job["at"] += 1
                tvdb = x.get("tvdbId") or 0
                if self.store.one("SELECT 1 FROM series WHERE tvdb=?", tvdb):
                    continue
                id = None
                try:
                    theirs = await sonarr.get("episode", seriesId=x["id"])
                    id, there, problem, _ = await self.bring(sonarr, x, theirs, self.profile_like(x, self._profiles), bool(x.get("monitored")))
                    if not problem and any(e.get("hasFile") for e in theirs) and not (self.root / self.folder_of(x)).is_dir():
                        problem = f"Folder not found: Sonarr keeps it in {x.get('path')}, and that isn't in the series folder of Thuisbios. So Thuisbios doesn't follow it."
                    self.leave_known(id, theirs, x["title"])
                    if problem:
                        self.store.run("UPDATE series SET warning=?, monitored=0 WHERE id=?", problem, id)
                    job["copied"] += 1
                except ConnectorError as e:
                    if id:
                        self.store.run("DELETE FROM series WHERE id=?", id)
                    job["skipped"].append(f"{x['title']}: {e}")
            self.note("", f"Copied {job['copied']} series from Sonarr", "; ".join(job["skipped"]))
        finally:
            job["ended"] = True

    async def before_moving(self, sonarr) -> dict:
        return {p["id"]: p for p in await sonarr.get("qualityprofile")}

    async def take_in(self, sonarr, x: dict, profiles: dict) -> tuple[int, str]:
        """One series of Sonarr, not followed yet. Changes nothing in Sonarr or on disk. An error means that it has to stay there."""
        folder = self.folder_of(x)
        if self.store.one("SELECT 1 FROM series WHERE path=?", folder):
            raise ConnectorError(f"Another series in Thuisbios uses the folder {folder}.")
        theirs = await sonarr.get("episode", seriesId=x["id"])
        id, there, problem, said = await self.bring(sonarr, x, theirs, self.profile_like(x, profiles), False)
        if problem:
            raise ConnectorError(problem)
        if any(e.get("hasFile") for e in theirs):
            if not (self.root / folder).is_dir():
                raise ConnectorError(f"Folder not found: Sonarr keeps it in {x.get('path')}, and that isn't in the series folder of Thuisbios.")
            if not there:
                raise ConnectorError(f"Thuisbios doesn't recognise any of the episodes in the folder {folder}.")
        lost = self.leave_known(id, theirs, x["title"])
        await self.leave_content(sonarr, id, theirs, (profiles.get(x.get("qualityProfileId")) or {}).get("upgradeAllowed"), x["id"])
        if lost:
            said.append(f"Episodes that weren't recognised: {lost}. Thuisbios doesn't look for these.")
        return id, " ".join(said)

    async def bring(self, sonarr, x: dict, theirs: list[dict], profile: int, monitored: bool) -> tuple[int, int, str, list[str]]:
        """Puts a series of Sonarr in the library and looks at its files. Gives its id, how many episodes have a file, why it
        can't be followed (or nothing), and what to tell the owner about what was taken over from Sonarr."""
        tvdb, today = x.get("tvdbId") or 0, time.strftime("%Y-%m-%d")
        found = await self.guide.search(f"tvdb:{tvdb}") if tvdb else []
        show = found[0] if found else await self.by_name(x, kept.rows(theirs), today) if tvdb else None
        if not show and not (tvdb and theirs):
            raise ConnectorError("TVmaze doesn't have this series, so Thuisbios can't follow it.")
        missing = not show
        show = (show or kept.show_from(x, poster_of(x))) | {"kind": x.get("seriesType") or (show or {}).get("kind") or "standard"}
        data = {"show": show | {"names": show.get("names") or [], "imdb": x.get("imdbId") or ""}, "folder": self.folder_of(x), "files": {}}
        before, id = self.kept_of(tvdb), None
        try:
            # first TVmaze as it is, unless it doesn't have the series. Without TheTVDB's number it is kept in any case, to add it again.
            self.keep_of(tvdb, None if found else data | kept.take(theirs, {e["seasonNumber"] for e in theirs} if missing else set(), today))
            id = self.insert(show, profile, self.folder_of(x), monitored)

            async def look() -> tuple[int, list[str]]:
                await self.refresh(id)
                self.follow_like(id, theirs)
                return await self.look_at_files(id)

            there, lost = await look()
            problem = self.compare_numbers(id, theirs)
            own: set[int] = set()
            # found by name: then even one episode that isn't where Sonarr has it comes from Sonarr's list
            if problem or not found and not missing and numbering.differing(self.parts(id), kept.rows(theirs), today):
                seasons = {e["seasonNumber"] for e in theirs if e["seasonNumber"]}
                # the seasons that differ come from Sonarr; if that isn't enough, all of them
                for own in (numbering.differing(self.parts(id), kept.rows(theirs), today), seasons):
                    self.keep_of(tvdb, data | kept.take(theirs, own, today))
                    self.store.run("DELETE FROM episodes WHERE series_id=?", id)          # just made, so nothing is lost
                    there, lost = await look()
                    if not (problem := self.compare_numbers(id, theirs)):
                        break
            matched = 0
            if lost and theirs:
                folder = self.root / self.one(id)["path"]
                unread = {str((self.root / p).relative_to(folder)) for p in lost}
                if linked := kept.links(theirs, await sonarr.get("episodefile", seriesId=x["id"]), unread):
                    now = self.kept_of(tvdb) or data | kept.take(theirs, set(), today)
                    self.keep_of(tvdb, now | {"files": linked})
                    there, lost = await self.look_at_files(id)
                    matched = len(linked)
        except BaseException:
            if id:
                self.store.run("DELETE FROM series WHERE id=?", id)
            self.keep_of(tvdb, before)
            raise
        said = []
        if missing:
            said.append("TVmaze doesn't have it, so Thuisbios keeps Sonarr's list of episodes.")
            if not show["ended"]:
                said.append("New episodes won't show up by themselves.")
        elif own and not problem:
            running = not show["ended"] and x.get("status") != "ended"
            said.append("Where TVmaze counts differently, Thuisbios took over Sonarr's numbering.")
            last = max((e["seasonNumber"] for e in theirs if (e.get("airDate") or "9999") < today), default=0)
            if running and last in own:
                said.append(f"New episodes of season {last} may not show up by themselves.")
        if matched:
            said.append(f"Files that Sonarr matched to their episode: {matched}.")
        return id, there, problem, said

    async def look_again(self, id: int) -> None:
        """For a series that TVmaze didn't have when it came over: perhaps it has now, and then new episodes can come."""
        s, today = self.one(id), time.strftime("%Y-%m-%d")
        data = self.kept_of(s["tvdb"])
        if not data:
            return
        x = {"title": s["title"], "year": s["year"], "tvdbId": s["tvdb"]}
        found = await self.guide.search(f"tvdb:{s['tvdb']}")
        show = found[0] if found else await self.by_name(x, data["episodes"], today)
        if not show:
            return
        _, eps, _ = await self.guide.details(show["maze"])
        with self.store.transaction():
            self.keep_of(s["tvdb"], kept.linked(data, show, eps, today))
            self.store.run("UPDATE series SET maze=? WHERE id=?", show["maze"], id)
        self.note(s["title"], "Found at TVmaze", "New episodes can show up by themselves from now on.")

    async def by_name(self, x: dict, eps_there: list[dict], today: str) -> dict | None:
        """TVmaze sometimes has a series without TheTVDB's number. Found by name, it must have the same episodes as Sonarr has."""
        for r in await self.guide.maze("/search/shows", q=kept.bare(x["title"])) or []:
            s = self.guide.show(r["show"])
            years = x.get("year") and s["year"] and abs(x["year"] - s["year"]) > 1
            if s["tvdb"] not in (0, x["tvdbId"]) or years or not kept.same_name(s["title"], x["title"]):
                continue
            _, eps, other = await self.guide.details(s["maze"])
            if kept.same_show(eps, eps_there, today):
                return s | {"tvdb": x["tvdbId"], "names": other}
        return None

    async def leave_content(self, sonarr, id: int, theirs: list[dict], upgrades: bool | None, their_id: int) -> None:
        """A file that Sonarr was content with isn't downloaded again in another quality."""
        better = {f["id"] for f in await sonarr.get("episodefile", seriesId=their_id) if f.get("qualityCutoffNotMet")} if upgrades else set()
        waits = {(e["seasonNumber"], e["episodeNumber"]) for e in theirs if e.get("episodeFileId") in better}
        for e in self.parts(id):
            if e["file"] and (e["season"], e["number"]) not in waits:
                self.store.run("UPDATE episodes SET file=? WHERE id=?", json.dumps(e["file"] | {"content": True}), e["id"])

    def change_profile(self, id: int, profile: int) -> None:
        self.store.run("UPDATE series SET profile=? WHERE id=?", profile, id)
        for e in self.parts(id):            # from now on this counts, also for files that came from Sonarr
            if e["file"] and e["file"].pop("content", None):
                self.store.run("UPDATE episodes SET file=? WHERE id=?", json.dumps(e["file"]), e["id"])

    async def settle_copy(self, sonarr, id: int, x: dict, profiles: dict) -> None:
        """A series that was copied with the whole list stays here."""
        theirs = await sonarr.get("episode", seriesId=x["id"])
        await self.leave_content(sonarr, id, theirs, (profiles.get(x.get("qualityProfileId")) or {}).get("upgradeAllowed"), x["id"])

    async def compare_choices(self) -> None:
        """In the trial: what did Sonarr take, and what would we have taken?"""
        sonarr = self.sonarr()
        if not sonarr:
            return
        until = time.time() - 2700              # gives both of them time to see it
        since = self.store.get("series_compared") or until
        rows = await sonarr.get("history/since", date=datetime.fromtimestamp(since, timezone.utc).isoformat(), eventType="grabbed", includeSeries="true", includeEpisode="true")
        took: dict[str, list[dict]] = {}
        for h in rows:
            if since < datetime.fromisoformat(h["date"].replace("Z", "+00:00")).timestamp() <= until:
                took.setdefault(h["sourceTitle"], []).append(h)
        every = {s["tvdb"]: s for s in self.every()}
        for release, group in took.items():
            s = every.get((group[0].get("series") or {}).get("tvdbId"))
            if not s or s["warning"]:
                continue
            codes = {(h["episode"]["seasonNumber"], h["episode"]["episodeNumber"]) for h in group if h.get("episode")}
            ids = {e["id"] for e in self.parts(s["id"]) if (e["season"], e["number"]) in codes}
            ours = [g["release"] for g in self.store.all("SELECT * FROM grabs WHERE state='trial' AND series_id=?", s["id"]) if ids & set(json.loads(g["episodes"]))]
            if release in ours:
                self.note(s["title"], "Same choice as Sonarr", release)
            elif ours:
                self.note(s["title"], "Another choice than Sonarr", f"Sonarr: {release}. Thuisbios: {ours[-1]}")
            else:
                c = self.judge({"title": release, "size": 0, "protocol": "usenet", "source": ""})
                right = {e["id"] for e in c.episodes} == ids
                why = c.why[0] if c.why else "It read the name well, but didn't come across this release." if right else "It takes this for other episodes."
                self.note(s["title"], "Only Sonarr took this", f"{release}. {why}")
        self.store.put("series_compared", until)

    @staticmethod
    def profile_like(x: dict, profiles: dict) -> int:
        """Our profile that looks most like theirs: by the resolutions it allows."""
        def allowed(items):
            for i in items or []:
                if i.get("allowed"):
                    yield from ([q["quality"] for q in i["items"]] if i.get("items") else [i["quality"]] if i.get("quality") else [])
        sizes = {q.get("resolution") or 0 for q in allowed((profiles.get(x.get("qualityProfileId")) or {}).get("items"))} - {0}
        if not sizes:
            return 5
        low, high = min(sizes), max(sizes)
        return 1 if low < 720 <= high else 2 if high < 720 else 6 if low == 2160 else 1 if high == 2160 else 3 if high == 720 else 4 if low == 1080 else 5

    def follow_like(self, id: int, theirs: list[dict]) -> None:
        on = {(e["seasonNumber"], e["episodeNumber"]): e.get("monitored") for e in theirs}
        for e in self.parts(id):
            self.store.run("UPDATE episodes SET monitored=? WHERE id=?", int(bool(on.get((e["season"], e["number"]), e["season"] > 0 and not e["aired"]))), e["id"])

    def leave_known(self, id: int, theirs: list[dict], title: str) -> int:
        """What Sonarr has and we can't find or read on disk must not be downloaded again."""
        there = {(e["seasonNumber"], e["episodeNumber"]) for e in theirs if e.get("hasFile")}
        lost = [e for e in self.parts(id) if (e["season"], e["number"]) in there and not e["file"]]
        for e in lost:
            self.store.run("UPDATE episodes SET monitored=0 WHERE id=?", e["id"])
        if lost:
            names_ = ", ".join(f"S{e['season']:02}E{e['number']:02}" for e in lost[:10])
            self.note(title, f"{len(lost)} episodes that Sonarr has were not recognised", f"{names_}. Thuisbios doesn't look for these, so they won't be downloaded again.")
        return len(lost)

    def compare_numbers(self, id: int, theirs: list[dict]) -> str:
        """TVmaze and TheTVDB sometimes divide seasons or order episodes differently. Then ours can't be trusted for this series."""
        rows = [{"season": e["seasonNumber"], "number": e["episodeNumber"], "title": e.get("title"), "date": e.get("airDate")} for e in theirs]
        wrong, checked = numbering.compare(self.parts(id), rows, time.strftime("%Y-%m-%d"))
        if wrong:
            return f"Numbering differs from Sonarr's for {wrong} of {checked} episodes, so Thuisbios doesn't follow it. Leave this one to Sonarr."
        return ""

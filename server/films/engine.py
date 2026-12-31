"""The library of films: what Radarr does, inside Huisbios.

Works through the same Library contract as the Radarr connector. During the trial both work side by side: films that
were added here are done here, and the ones that Radarr has stay with Radarr. For those Huisbios only decides what it
would have done. A number from FIRST up is a film of our own, and a lower one is Radarr's.
"""
from __future__ import annotations

import asyncio
import json
import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .. import picked
from ..connectors.base import ConnectorError, Library, QueueItem, Title, Unreachable, own_days
from ..diary import note, speed
from ..moving import Mover
from ..posters import Posters
from ..series import files as shared
from ..series import hints, names, subs, tracks
from ..series.choose import CHOICES
from ..series.engine import HALF_DAY, INCOMING, QUARTER, RETRY, SHARE_DAYS, SHARED, STALLED, STRAY, BuiltinSeries
from ..searches import HOW, Kept, Line, News, Reuse, Searches, found_earlier, started_by, twice
from ..stats import about_grab, keep_came, keep_why, record
from ..store import Store
from . import choose, files
from .info import Films

FIRST = 1_000_000_000
DAY = 86400
SCHEMA = """
CREATE TABLE IF NOT EXISTS films (
  id INTEGER PRIMARY KEY, tmdb INTEGER NOT NULL UNIQUE, imdb TEXT NOT NULL DEFAULT '', title TEXT NOT NULL, original TEXT NOT NULL DEFAULT '', year INTEGER, years TEXT NOT NULL DEFAULT '[]', names TEXT NOT NULL DEFAULT '[]',
  language TEXT NOT NULL DEFAULT '', runtime INTEGER NOT NULL DEFAULT 0, overview TEXT NOT NULL DEFAULT '', poster TEXT, cinema TEXT, digital TEXT, disc TEXT, collection INTEGER, collection_title TEXT NOT NULL DEFAULT '',
  path TEXT NOT NULL, profile INTEGER NOT NULL, start TEXT NOT NULL DEFAULT 'digital', edition TEXT NOT NULL DEFAULT '', wanted_language TEXT NOT NULL DEFAULT '', monitored INTEGER NOT NULL DEFAULT 1,
  upgrade INTEGER NOT NULL DEFAULT 1, keeper TEXT NOT NULL DEFAULT '', file TEXT, added REAL NOT NULL, refreshed REAL NOT NULL DEFAULT 0, searched REAL NOT NULL DEFAULT 0, retry REAL, tries INTEGER NOT NULL DEFAULT 0,
  hold REAL NOT NULL DEFAULT 0, warning TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS film_grabs (
  id INTEGER PRIMARY KEY, film_id INTEGER NOT NULL REFERENCES films(id) ON DELETE CASCADE, release TEXT NOT NULL, protocol TEXT NOT NULL, job TEXT NOT NULL, source TEXT NOT NULL DEFAULT '', size INTEGER NOT NULL DEFAULT 0,
  state TEXT NOT NULL DEFAULT 'downloading', problem TEXT NOT NULL DEFAULT '', created REAL NOT NULL, moved REAL NOT NULL, done INTEGER NOT NULL DEFAULT 0, manual INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS collections (id INTEGER PRIMARY KEY, title TEXT NOT NULL, follow INTEGER NOT NULL DEFAULT 0, keeper TEXT NOT NULL DEFAULT '', known TEXT NOT NULL DEFAULT '[]', profile INTEGER, looked REAL NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS film_log (id INTEGER PRIMARY KEY, created REAL NOT NULL, series TEXT NOT NULL, what TEXT NOT NULL, detail TEXT NOT NULL DEFAULT '', trial INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS refused_releases (release TEXT NOT NULL, source TEXT NOT NULL, why TEXT NOT NULL, created REAL NOT NULL, PRIMARY KEY (release, source));
CREATE TABLE IF NOT EXISTS leftovers (protocol TEXT NOT NULL, job TEXT NOT NULL, PRIMARY KEY (protocol, job));
"""         # the last two are the same ones that the series engine uses
ACTIVE = "('downloading','importing','attention')"
FACTS = ("imdb", "title", "original", "year", "years", "names", "language", "runtime", "overview", "poster", "cinema", "digital", "disc", "collection", "collection_title")


class BuiltinFilms(Library):
    label, kind, needs = "Thuisbios", "film", ()

    def __init__(self, store: Store, browser, vpn, usenet, radarr=lambda: None, root: str | None = None, ready=lambda kind: None, filed=lambda kind, items: None):
        super().__init__({})
        self.store, self.browser, self.vpn, self.usenet = store, browser, vpn, usenet
        self.root = Path(root or os.environ.get("FILMS_DIR", "/films"))
        self.downloads = Path(os.environ.get("DOWNLOADS", "/downloads"))
        self.info, self.radarr, self.ready, self.filed = Films(store), radarr, ready, filed            # radarr() is the connector, while that is connected
        self.posters = Posters(Path(os.environ.get("CONFIG_DIR", "/config")) / "posters")
        self.copying: dict | None = None
        self.mover = Mover(self, radarr, "films", "tmdb")
        with store.lock:
            store.db.executescript(SCHEMA)
        self.past, self.latest = Searches(store, "film_searches", "films"), News(store, "films_news")
        self.kept, self.line = Kept(browser), Line(self)
        self.disk, self.tidying, self.sweeping, self.comparing, self.tasks = asyncio.Lock(), asyncio.Lock(), asyncio.Lock(), asyncio.Lock(), set()
        self.searching: set[int] = set()
        self.stopped: set[int] = set()
        self.at_work: set[int] = set()
        self.last = store.one("SELECT MAX(id) n FROM film_grabs")["n"] or 0
        self.copied: dict[int, list] = {}       # as in the series engine
        self.strays: dict[tuple, float] = {}
        self.watched: dict[int, float] = {}
        self.next_news = 0.0

    # ---- settings
    @property
    def mode(self) -> str:
        """off, trial or on"""
        return self.store.get("film_mode", "off")

    @property
    def works(self) -> bool:
        return self.mode in ("trial", "on")

    async def switch(self, mode: str) -> None:
        before = self.mode
        if mode == before:
            return
        if before == "on":
            self.mover.may_leave()
        if mode != "off":
            await self.check()
        if mode == "on":
            async with self.comparing:
                await self.take_over(before == "trial")
        elif before == "on":            # Radarr takes back what it has
            await self.give_back()
        self.store.put("film_mode", mode)
        note("films: mode", now=mode, before=before)

    async def take_over(self, synced: bool) -> None:
        """Starts with what is really there, so that nothing is downloaded twice."""
        radarr = self.radarr()
        try:
            if radarr and synced:
                await self.sync(radarr)
            if radarr:
                for q in await radarr.queue():          # Radarr may still finish these
                    m = next((t for t in await radarr.titles() if t.id == q.title_id), None)
                    if m:
                        self.store.run("UPDATE films SET hold=? WHERE tmdb=? AND keeper='radarr'", time.time() + DAY, int(m.ref.split(":")[1]))
        except ConnectorError as e:
            note("films: Radarr couldn't be asked at the switch", error=str(e))
        self.store.run("DELETE FROM film_grabs WHERE state='trial'")
        for f in self.every():
            if f["keeper"]:
                await self.look_at_file(f["id"])
        self.store.run("UPDATE films SET keeper=''")
        self.store.run("UPDATE collections SET keeper=''")

    async def give_back(self) -> None:
        radarr = self.radarr()
        try:
            has = {t.ref for t in await radarr.titles()} if radarr else set()
        except ConnectorError:
            raise ConnectorError("Radarr isn't answering, so it can't take over. Start it first.") from None
        for f in self.every():
            if f"tmdb:{f['tmdb']}" in has:
                self.store.run("UPDATE films SET keeper='radarr' WHERE id=?", f["id"])

    def largest(self) -> dict:
        return choose.LARGEST | self.store.get("film_sizes", {})

    def wait(self) -> int:
        """Days after the cinema release before a film without another date is looked for."""
        return self.store.get("film_wait", choose.WAIT)

    def bluray_first(self) -> bool:
        """At the same resolution: does Bluray beat WEB even without subtitles? By itself subtitles decide first."""
        return bool(self.store.get("film_bluray_first", False))

    def order(self) -> list[str]:
        kept = self.store.get("film_order", choose.ORDER)
        return kept if sorted(kept) == sorted(choose.ORDER) else choose.ORDER

    def note(self, film: str, what: str, detail: str = "", trial: bool = False) -> None:
        note(f"films: {what}", film=film, detail=detail)
        self.store.run("INSERT INTO film_log (created,series,what,detail,trial) VALUES (?,?,?,?,?)", time.time(), film, what, detail[:600], int(trial))
        self.store.run("DELETE FROM film_log WHERE id < (SELECT MAX(id) FROM film_log) - 3000")

    log_table = "film_log"
    log = BuiltinSeries.log

    def later(self, work) -> None:
        async def run():
            try:
                await work
            except ConnectorError as e:
                self.note("", "Problem", str(e))
            except Exception as e:
                print("Films:", repr(e), flush=True)
                note.failed("films, unexpected", e)
        t = asyncio.create_task(run())
        self.tasks.add(t)
        t.add_done_callback(self.tasks.discard)

    # ---- reading
    def _film(self, r: dict) -> dict:
        f = r | {"wait": self.wait(), "names": json.loads(r["names"]), "years": json.loads(r["years"]), "file": json.loads(r["file"]) if r["file"] else None}
        return f | {"clean": choose.known_as(f)}

    def every(self, mine: bool = False) -> list[dict]:
        return [self._film(r) for r in self.store.all(f"SELECT * FROM films {'WHERE keeper=' + chr(39) * 2 if mine else ''} ORDER BY title")]

    def one(self, id: int) -> dict:
        r = self.store.one("SELECT * FROM films WHERE id=?", id)
        if not r:
            raise ConnectorError("This film is no longer in the library.")
        return self._film(r)

    def theirs(self):
        """Radarr, while the two work side by side."""
        return self.radarr() if self.mode == "trial" else None

    def at_radarr(self, id: int):
        """The connector when this film is Radarr's, and nothing when it is ours."""
        if id >= FIRST:
            return None
        if not (r := self.theirs()):
            raise ConnectorError("This film is no longer in the library.")
        return r

    def busy(self, f: dict) -> bool:
        states = "('trial')" if f["keeper"] else ACTIVE
        return f["hold"] > time.time() or self.store.one(f"SELECT 1 FROM film_grabs WHERE film_id=? AND state IN {states}", f["id"]) is not None

    def state(self, f: dict) -> str:
        return "available" if f["file"] else "wanted" if choose.started(f) else "unreleased"

    def about(self, id: int) -> dict | None:
        """What can be chosen for a film of our own."""
        if id < FIRST:
            return None
        f, when = self.one(id), choose.starts(self.one(id))
        return {k: f[k] for k in ("profile", "language", "wanted_language", "start", "edition", "warning")} | {
            "languages": CHOICES, "profiles": self.profiles(), "starts": when.strftime("%Y-%m-%d") if when and when.year > 1900 else None, "file": f["file"] and {k: f["file"].get(k) for k in ("quality", "editions", "subs", "path")},
            "collection": f["collection"] and {"id": f["collection"], "title": f["collection_title"]}}

    @staticmethod
    def profiles() -> list[dict]:
        return [{"id": k, "name": v[0]} for k, v in choose.PROFILES.items()]

    # ---- the Library contract
    async def check(self, write: bool = True) -> str:
        if not self.root.is_dir() or not os.access(self.root, os.X_OK | (os.W_OK if write else os.R_OK)):
            raise ConnectorError("The films folder is missing or can't be written to. See Films in the README for the line in your compose file.")
        if not self.info.key:
            raise ConnectorError("Thuisbios needs a TMDB key for films. Fill it in under Settings, Films without Radarr.")
        return "built in"

    async def warnings(self) -> list[str]:
        out = [f"{r['title']}: {r['warning']}" for r in self.store.all("SELECT title, warning FROM films WHERE warning != ''")]
        return out + [f"{g['release']}: {g['problem']}" for g in self.store.all("SELECT release, problem FROM film_grabs WHERE state='attention'")]

    async def titles(self) -> list[Title]:
        there, out = await asyncio.to_thread(self.posters.names), []
        for f in self.every(mine=True):
            size = f["file"]["size"] if f["file"] else 0
            out.append(self.found(f | {"poster": self.posters.link("film", f["tmdb"], f["poster"], there)}, id=f["id"], state=self.state(f), have=int(bool(f["file"])), total=1, size=size, monitored=bool(f["monitored"]),
                                  added=datetime.fromtimestamp((f["file"] or {}).get("added") or f["added"], timezone.utc).isoformat()))
        if radarr := self.theirs():
            mine = {t.ref for t in out}
            out += [t for t in await self.along(radarr.titles) if t.ref not in mine]
        return out

    async def along(self, ask) -> list:
        """What Radarr adds to a list while the two work side by side. Nothing when it is off and you asked not to be told."""
        try:
            return await ask()
        except Unreachable:
            if self.store.get("quiet.film"):
                return []
            raise

    @staticmethod
    def found(f: dict, **more) -> Title:
        return Title("film", f"tmdb:{f['tmdb']}", f["title"], f["year"], f["overview"], f["poster"], dates={k: f[k] for k in ("cinema", "digital", "disc") if f.get(k)}, **more)

    async def lookup(self, term: str) -> list[Title]:
        return [self.found(f, known=f.get("known", 0)) for f in await self.info.search(term)]

    async def options(self) -> dict:
        free = None
        try:
            free = os.statvfs(self.root).f_bavail * os.statvfs(self.root).f_frsize
        except OSError:
            pass
        return {"profiles": self.profiles(), "folders": [{"path": str(self.root), "free": free}], "starts": choose.STARTS, "editions": choose.EDITIONS, "profile": self.store.get("film_profile", choose.STANDARD), "folder": str(self.root)}

    async def add(self, ref, scope="all", profile=None, folder=None, start: str = "digital", edition: str = "") -> int:
        await self.check()
        tmdb = int(ref.split(":")[1])
        if self.store.one("SELECT 1 FROM films WHERE tmdb=? AND keeper=''", tmdb) or (radarr := self.theirs()) and any(t.ref == ref for t in await radarr.titles()):
            raise ConnectorError("This film is already in the library.")
        found = await self.info.details(tmdb)
        if not found:
            raise ConnectorError("TMDB doesn't have this film any more.")
        self.store.run("DELETE FROM films WHERE tmdb=?", tmdb)            # an old copy of what Radarr had
        id = self.insert(found, profile or self.store.get("film_profile", choose.STANDARD), start=start, edition=edition)
        await self.posters.keep("film", tmdb, found["poster"])
        await self.look_at_file(id)
        await self.lift(id)
        f = self.one(id)
        self.note(f["title"], "Added", "" if choose.started(f) else "The search starts later: the film isn't out yet.")
        self.later(self.search(id))
        return id

    def insert(self, f: dict, profile: int, path: str | None = None, **more) -> int:
        path = path or files.folder_name(f, self.store.get("film_names", {}).get("folder", files.FOLDER))
        if self.store.one("SELECT 1 FROM films WHERE path=?", path):
            path = f"{path} [{f['tmdb']}]"
        id = max(FIRST, (self.store.one("SELECT MAX(id) n FROM films")["n"] or 0) + 1)
        row = {"id": id, "tmdb": f["tmdb"], "path": path, "profile": profile if profile in choose.PROFILES else choose.STANDARD, "added": time.time(), "refreshed": time.time()} | self.facts(f) | more
        self.store.run(f"INSERT INTO films ({','.join(row)}) VALUES ({','.join('?' * len(row))})", *row.values())
        return id

    @staticmethod
    def facts(f: dict) -> dict:
        return {k: json.dumps(f[k]) if k in ("years", "names") else f[k] for k in FACTS}

    async def refresh(self, id: int) -> None:
        f = self.one(id)
        new = await self.info.details(f["tmdb"])
        if not new:
            self.store.run("UPDATE films SET refreshed=? WHERE id=?", time.time(), id)
            return
        facts = self.facts(new)
        self.store.run(f"UPDATE films SET {','.join(k + '=?' for k in facts)}, refreshed=? WHERE id=?", *facts.values(), time.time(), id)
        await self.posters.keep("film", f["tmdb"], new["poster"])

    async def change(self, id: int, profile: int | None = None, language: str | None = None, start: str | None = None, edition: str | None = None) -> None:
        f = self.one(id)
        for key, value in (("profile", profile), ("wanted_language", language), ("start", start), ("edition", edition)):
            if value is not None and value != f[key]:
                self.store.run(f"UPDATE films SET {key}=? WHERE id=?", value, id)
                if key in ("profile", "edition"):               # from now on this counts, also for a file that came from Radarr
                    self.store.run("UPDATE films SET upgrade=1 WHERE id=?", id)
                self.note(f["title"], "You changed what you want of this film", f"{key}: {value or '-'}")
        self.later(self.search(id))

    async def want_all(self, id) -> None:
        if r := self.at_radarr(id):
            return await r.want_all(id)
        self.store.run("UPDATE films SET monitored=1 WHERE id=?", id)
        await self.lift(id)
        await self.search_now(id)

    async def watch(self, id, on) -> None:
        if r := self.at_radarr(id):
            return await r.watch(id, on)
        f = self.one(id)
        if bool(f["monitored"]) != on:
            self.store.run("UPDATE films SET monitored=?, retry=NULL, tries=0 WHERE id=?", int(on), id)
            self.note(f["title"], "You follow this film" if on else "You stopped following this film")

    async def remove(self, id, delete_files) -> None:
        if r := self.at_radarr(id):
            return await r.remove(id, delete_files)
        f = self.one(id)
        for g in self.store.all("SELECT * FROM film_grabs WHERE film_id=? AND state!='cleared'", id):
            self.stopped.add(g["id"])
            self.discard(g)
        if delete_files:
            def work():
                folder = self.root / f["path"]
                for p in files.belongings(folder):
                    if p.exists():              # subtitles go along with their video
                        files.recycle(p, self.root)
                files.empty_folders(folder, self.root)
            async with self.disk:
                await asyncio.to_thread(work)
            self.ready("film")
        self.store.run("DELETE FROM films WHERE id=?", id)
        self.note(f["title"], "Removed from the library", "The files went to the bin folder." if delete_files else "The files are still there.")

    async def search_now(self, id, season=None) -> None:
        if r := self.at_radarr(id):
            return await r.search_now(id)
        self.one(id)
        self.later(started_by("asked", self.search(id, again=True)))

    async def search_many(self, wanted) -> None:
        self.line.add(wanted)

    async def search_ticked(self, id: int, only: list[int] | None = None) -> None:
        await self.lift(id)
        if r := self.at_radarr(id):
            return await r.search_now(id)
        await started_by("asked", self.search(id, again=True))

    async def releases(self, id, season=None, episode_id=None) -> list[dict]:
        return (await self.by_hand(id))[0]

    async def by_hand(self, id, season=None, episode_id=None) -> tuple[list[dict], list[str]]:
        """Everything the indexers have for this film, also what wouldn't be chosen."""
        if r := self.at_radarr(id):
            return [x | {"subs": hints.read({"title": x["title"]})} for x in await r.releases(id)], []
        f = self.one(id)
        choices, errors = await self.look(f, by_hand=True)
        self.past.add(id, "shown", [c for c in choices if choose.tail_for(c.row["title"], f) is not None], errors, how="list")
        there = [await asyncio.to_thread(tracks.look, self.root / f["file"]["path"])] if f["file"] and any(hints.read(c.row)["points"] > 1 for c in choices) else []
        rows = []
        for c in choices:
            known = hints.read(c.row)
            rows.append({"guid": self.browser.ticket(c.row | {"film_id": id}), "indexer_id": 0, "indexer": c.row.get("source"), "title": c.row["title"], "size": c.row["size"], "age": BuiltinSeries.age(c.row),
                         "quality": c.parsed.quality.label, "languages": [x for x in c.parsed.languages if x != "Unknown"], "protocol": c.row["protocol"], "seeders": c.row.get("seeds"), "score": 0, "ok": c.ok, "why": c.why,
                         "clear": choose.tail_for(c.row["title"], f) is not None, "subs": known | {"missing": hints.missing(known, there), "files": len(there)}})
        return sorted(rows, key=lambda r: (not r["ok"], not r["clear"])), errors

    async def grab(self, guid, indexer_id) -> None:
        hit = self.browser.found.get(guid)
        if not hit or not hit[1].get("film_id"):
            if r := self.theirs():
                return await r.grab(guid, indexer_id)
            raise ConnectorError("This result is too old. Search again.")
        f = self.one(hit[1]["film_id"])
        await self.take(self.judge(hit[1], [f], f), by_hand=True)

    async def queue(self) -> list[QueueItem]:
        out, jobs = [], await self.jobs()
        for g in self.store.all("SELECT g.*, f.title, f.year FROM film_grabs g JOIN films f ON f.id=g.film_id WHERE state NOT IN ('done','cleared','trial') ORDER BY g.id"):
            j = jobs.get(g["job"], {})
            size = j.get("size") or g["size"]
            left = max(0, size - (j.get("done") or 0))
            pace = 0
            if g["state"] == "importing":
                at, total, _, _, pace = self.copied.get(g["id"], (0, 0, 0, 0, 0))
                size, left = total or size, max(0, total - at)          # while it waits it is simply all there
            state = {"importing": ("importing" + (f" at {pace / 1048576:.0f} MB/s" if pace else "")) if g["id"] in self.copied else "waiting for another import" if self.disk.locked() else "about to be imported", "attention": "import waiting"}.get(g["state"], j.get("state") or "queued")
            out.append(QueueItem(g["id"], f"film-{g['id']}", g["film_id"], f"{g['title']} ({g['year']})" if g["year"] else g["title"], g["release"], size, 0 if g["state"] == "attention" else left, state,
                                 "Torrents" if g["protocol"] == "torrent" else "NZB", g["protocol"], [g["problem"]] if g["problem"] else []))
        if radarr := self.theirs():
            try:
                out += await self.along(radarr.queue)
            except ConnectorError:
                if not out:             # our own downloads are shown anyway
                    raise
        return out

    def jobs_listed(self) -> set[str]:
        """The downloads that queue() shows."""
        return {g["job"] for g in self.store.all("SELECT job FROM film_grabs WHERE state NOT IN ('done','cleared','trial')")}

    def filing(self) -> set[str]:
        return {g["job"] for g in self.store.all("SELECT job FROM film_grabs WHERE state IN ('importing','attention')")}

    def torrents(self) -> set[str]:
        return {g["job"] for g in self.store.all("SELECT job FROM film_grabs WHERE protocol='torrent' AND state IN ('downloading','importing','attention','done')")}

    def removed(self, protocol: str, job: str) -> bool:
        """Taken out by hand in the list of downloads. Says whether it belonged to a film."""
        g = self.store.one("SELECT * FROM film_grabs WHERE protocol=? AND job=? AND state IN ('downloading','importing','attention','done')", protocol, job)
        if not g:
            return False
        self.discard(g)
        if g["state"] == "done":            # filed already, and only sharing: the library has its own copy
            self.store.run("UPDATE film_grabs SET state='cleared' WHERE id=?", g["id"])
            return True
        self.stopped.add(g["id"])
        self.refuse(g, "You removed it.")
        self.store.run("DELETE FROM film_grabs WHERE id=?", g["id"])
        self.note(self.one(g["film_id"])["title"], "You removed a download", g["release"])
        return True

    async def drop(self, queue_id, retry) -> None:
        if r := self.at_radarr(queue_id):
            return await r.drop(queue_id, retry)
        g = self.store.one("SELECT * FROM film_grabs WHERE id=?", queue_id)
        if not g:
            raise ConnectorError("This download is no longer in the list.")
        self.stopped.add(g["id"])
        self.discard(g)
        self.store.run("DELETE FROM film_grabs WHERE id=?", queue_id)
        self.note(self.one(g["film_id"])["title"], "You removed a download", g["release"])
        await self.clear_up()
        if retry:
            self.refuse(g, "You chose to try another one.")
            self.later(self.search(g["film_id"], again=True))

    async def calendar(self, start, end) -> list[dict]:
        out, (first, last) = [], own_days(start, end)
        for f in self.every(mine=True):
            for key, text in (("cinema", "In cinemas"), ("digital", "Digital release"), ("disc", "Disc release")):
                if f[key] and f["monitored"] and first <= f[key][:10] <= last:
                    out.append(self._row(f, text, f[key][:10]))
        return out + (await self.along(lambda: r.calendar(start, end)) if (r := self.theirs()) else [])

    @staticmethod
    def _row(f: dict, detail: str, when: str | None) -> dict:
        return {"kind": "film", "title_id": f["id"], "title": f["title"], "detail": detail, "date": when, "have": bool(f["file"])}

    async def missing(self, limit=50) -> dict:
        gone = [f for f in self.every(mine=True) if f["monitored"] and not f["file"] and choose.started(f)]
        last = self.past.last(f["id"] for f in gone)
        mine = [self._row(f, str(f["year"] or ""), f["digital"] or f["disc"]) | {"looked": {"at": f["searched"] or None, "last": last.get(f["id"])}} for f in gone]
        theirs = await r.missing(limit) if (r := self.theirs()) else {"total": 0, "items": []}
        return {"total": len(mine) + theirs["total"], "items": (mine + theirs["items"])[:limit]}

    # ---- files
    async def look_at_file(self, id: int) -> bool:
        """Which file on disk is this film? Changes nothing there. Says whether there is one."""
        f = self.one(id)
        # an empty films folder means that the disk isn't there, not that everything is gone
        if not self.root.is_dir() or not any(not p.name.startswith(".") for p in self.root.iterdir()):
            return bool(f["file"])

        def look() -> dict | None:
            folder = self.root / f["path"]
            found = files.films_in(folder) if folder.is_dir() else []
            if f["file"] and (now := self.root / f["file"]["path"]) in found:
                return f["file"] | {"size": now.stat().st_size}
            return self.describe(found[0], f) if found else None
        async with self.disk:
            new = await asyncio.to_thread(look)
        if new != f["file"]:
            self.store.run("UPDATE films SET file=? WHERE id=?", json.dumps(new) if new else None, id)
        return bool(new)

    def describe(self, path: Path, f: dict, p: names.Parsed | None = None, editions: set[str] | None = None, release: str = "") -> dict:
        tail = choose.tail_for(path.name, f) or choose.rest_of(path.name)
        p = p or choose.parse(path.name, tail)
        there = tracks.look(path)
        return shared.describe(path, self.root, p.quality, p.group, p.languages, release) | {
            "editions": sorted(choose.editions(tail) if editions is None else editions), "subs": sorted({x["language"].split("-")[0] for x in [*(there["built_in"] or []), *there["separate"]] if x["language"] and not x["forced"]})}

    async def in_bin(self) -> list[dict]:
        return [{k: v for k, v in x.items() if k != "parts"} for x in await asyncio.to_thread(shared.in_bin, self.root, files.KEEP_DAYS)] if self.root.is_dir() else []

    async def delete_from_bin(self, paths: list[str]) -> int:
        """For good, as in the series engine."""
        gone, problem = await asyncio.to_thread(shared.delete_from_bin, self.root, paths)
        for x in gone:
            note("deleted from the bin", path=x["path"], size=f"{x['size'] // 1048576}MB", subtitles=x["subtitles"])
        if gone:
            self.note("", f"You deleted from the bin: {len(gone)}", ", ".join(Path(x["path"]).name for x in gone))
        if problem:
            raise ConnectorError(f"Not everything could be deleted: {problem}")
        return len(gone)

    async def sweep(self) -> None:
        """Once a day: what a crash or a removed download left behind, and belongs to nothing any more."""
        if self.sweeping.locked():
            return
        async with self.sweeping:
            done = self.store.get("films_swept", {})
            due = lambda what: time.time() - done.get(what, 0) > DAY
            for what, client in (("usenet", self.usenet), ("torrent", self.vpn)):
                if due(what):
                    try:
                        gone = await client.ask("POST", "/sweep")
                    except ConnectorError:
                        continue                    # the VPN is off, for example; next time then
                    done[what] = time.time()
                    self.store.put("films_swept", done)
                    if gone:
                        self.note("", f"Cleaned up {sum(x['size'] for x in gone) / 1e9:.1f} GB of leftovers", ", ".join(x["name"] for x in gone))
            if due("files") and self.root.is_dir():
                for f in self.every(mine=True):
                    async with self.disk:
                        found = await asyncio.to_thread(files.left_halfway, self.root / f["path"], self.root)
                    if found:
                        self.note(f["title"], "Tidied up after filing that stopped halfway", ", ".join(found))
                    await self.look_at_file(f["id"])
                done["files"] = time.time()
                self.store.put("films_swept", done)

    # ---- choosing
    def judge(self, row: dict, every: list[dict], target: dict | None = None, by_hand: bool = False) -> choose.Choice:
        hit = choose.match(row, every)
        f, tail = hit or (target, None)
        return choose.judge(row, f, tail, blocked=self.blocked, busy=bool(f) and self.busy(f), wanted_only=not by_hand, order=self.order(), largest=self.largest(), bluray_first=self.bluray_first())

    blocked = BuiltinSeries.blocked             # one list: a release is of a film or of a series
    refuse = BuiltinSeries.refuse

    async def lift(self, id: int) -> None:
        """Someone wants this after all: every release that was refused before may be tried again."""
        if r := self.at_radarr(id):
            return await r.lift(id)
        f, count = self.one(id), 0
        for r in self.store.all("SELECT release, source FROM refused_releases"):
            if choose.match({"title": r["release"]}, [f]):
                self.store.run("DELETE FROM refused_releases WHERE release=? AND source=?", r["release"], r["source"])
                count += 1
        if count:
            self.note(f["title"], "Asked for again", f"{count} refused release{'s' if count != 1 else ''} may be tried again.")

    @staticmethod
    def questions(f: dict) -> list[str]:
        titles = [BuiltinSeries.plain_title({"title": t}) for t in (f["title"], f["original"]) if t]
        return list(dict.fromkeys(f"{t} {f['year'] or ''}".strip() for t in titles if any(c.isascii() and c.isalnum() for c in t)))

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
                r, e = await self.browser.find("all", query, "films", protocol)
                rows, errors = rows + r, errors + e
                if not e:                   # without the answer of one indexer it isn't the whole choice
                    self.kept.put(query, protocol, asked, r)
            except ConnectorError as e:
                errors.append(str(e))
            note("searched for a film", protocol=protocol, query=query or "(newest)", results=len(rows) - before, seconds=round(time.monotonic() - t, 1), errors=errors[-3:])
        return rows, errors

    async def look(self, f: dict, by_hand: bool = False, more: list[dict] = [], reuse: Reuse | None = None) -> tuple[list[choose.Choice], list[str]]:
        seen, errors = {(r["title"], r.get("source")): r for r in more}, []
        for q in self.questions(f):
            rows, e = await self.find(q, reuse)
            errors += e
            for r in rows:
                seen.setdefault((r["title"], r.get("source")), r)
        for r in self.kept.newest(reuse):
            seen.setdefault((r["title"], r.get("source")), r)
        every = [f] if by_hand else self.every()
        choices = [self.judge(r, every, f if by_hand else None, by_hand) for r in seen.values()]
        if not by_hand:                 # what is clearly another film says nothing about this one
            choices = [c for c in choices if c.film and c.film["id"] == f["id"]]
        return sorted(choices, key=lambda c: (c.ok, c.score or (-1,)), reverse=True), list(dict.fromkeys(errors))

    async def search(self, id: int, more: list[dict] = [], again: bool = False) -> bool:
        """Looks for one film, when it is time. Says whether something was taken. With again the results of the last hour come first."""
        if id in self.searching:
            return False
        self.searching.add(id)
        try:
            f = self.one(id)
            if not f["monitored"] or choose.finished(f) or not choose.started(f) or self.busy(f):
                self.store.run("UPDATE films SET retry=NULL, tries=0 WHERE id=?", id)
                return False
            # stays on the list until it is settled, so a restart doesn't lose it
            self.store.run("UPDATE films SET retry=?, tries=tries+1 WHERE id=?", time.time() + min(3600, 60 * 2 ** min(f["tries"], 6)), id)
            choices, errors = [], []

            async def work(reuse: Reuse | None) -> bool:
                nonlocal choices, errors
                choices, errors = await self.look(f, more=more, reuse=reuse)
                return await self.best(choices, errors)
            got = await twice(work, again)
            if not got and (errors and not choices or any(c.ok for c in choices)):         # nobody could be asked, or a downloader is still starting
                if not f["tries"]:
                    self.note(f["title"], "The search is tried again later", " ".join(errors) or "The downloader didn't take it.", bool(f["keeper"]))
                self.past.add(id, "later", choices, errors)
                return False
            self.store.run("UPDATE films SET retry=NULL, tries=0, searched=? WHERE id=?", time.time(), id)
            if not got:
                self.past.add(id, "unsuitable" if choices else "nothing", choices, errors)
            if not got and not f["file"]:
                why = choices[0].why[0] if choices and choices[0].why else "Nothing was found."
                self.note(f["title"], "Nothing suitable yet", " ".join([f"{len(choices)} results. Best: {choices[0].row['title']}. {why}" if choices else why, *errors]), bool(f["keeper"]))
            return got
        finally:
            self.searching.discard(id)

    async def best(self, choices: list[choose.Choice], errors: list[str] = []) -> bool:
        """Takes the best one, and the next when that one can't be fetched."""
        for c in [c for c in choices if c.ok][:4]:
            try:
                await self.take(c, among=choices, errors=errors)
                return True
            except ConnectorError as e:
                self.note(c.film["title"], "Could not start", f"{c.row['title']}: {e}")
        return False

    async def take(self, c: choose.Choice, by_hand: bool = False, among: list[choose.Choice] = [], errors: list[str] = []) -> None:
        f, state, job = c.film, "downloading", ""
        if f["keeper"] or not self.works:           # Radarr's film: only what would have been chosen
            if by_hand:
                raise ConnectorError("Radarr takes care of this film.")
            state = "trial"
        else:
            job = await self.download(c.row)
        self.begin(f["id"], c.row["title"], c.row["protocol"], job, c.row.get("source") or "", c.row["size"], state, by_hand)
        if state != "trial":
            event = record(self.store, "grab", "film", f["title"], size=c.row["size"], source=c.row.get("source"), protocol=c.row["protocol"], release=c.row["title"])
            try:
                why = picked.of_film(c, among or [c], self.order(), "hand" if by_hand else HOW.get(), self.bluray_first())
                keep_why(self.store, event, why | {"errors": [str(e)[:300] for e in errors[:5]]})
            except Exception as e:          # it is being downloaded, and that is what counts
                note.failed("films: why it was chosen", e)
        self.past.add(f["id"], "trial" if state == "trial" else "taken", row=c.row, how="list" if by_hand else "")
        self.note(f["title"], "Would download it" if state == "trial" else "Downloading the film", f"{c.row['title']} from {c.row.get('source')}" + (". You chose this one." if by_hand else found_earlier(c.row)), state == "trial")

    def begin(self, film: int, release: str, protocol: str, job: str, source: str, size: int, state: str = "downloading", manual: bool = False) -> None:
        self.last = max(self.last, FIRST - 1)
        id, now = self.number(), time.time()
        self.store.run("INSERT INTO film_grabs (id,film_id,release,protocol,job,source,size,state,created,moved,manual) VALUES (?,?,?,?,?,?,?,?,?,?,?)", id, film, release, protocol, job, source, size, state, now, now, int(manual))

    # ---- downloads
    download, landed, number = BuiltinSeries.download, BuiltinSeries.landed, BuiltinSeries.number
    borrowed = staticmethod(lambda protocol, job: False)

    async def jobs(self) -> dict[str, dict]:
        out = {}
        waiting = {g["protocol"] for g in self.store.all("SELECT DISTINCT protocol FROM film_grabs WHERE state IN ('downloading','attention')")}
        for protocol, client, path in (("usenet", self.usenet, "/jobs"), ("torrent", self.vpn, "/torrents")):
            if protocol in waiting:
                try:
                    out |= {j.get("id") or j["hash"]: j for j in await client.ask("GET", path)}
                    out[protocol] = {"seen": True}
                except ConnectorError:
                    pass
        return out

    discard = BuiltinSeries.discard

    async def clear_up(self) -> None:
        """Nothing that was downloaded automatically stays behind. Torrents share first, up to the ratio or the number of days."""
        ours = self.store.all("SELECT * FROM film_grabs WHERE state='done' AND protocol='torrent'")
        if ours:
            try:
                jobs = {j["hash"]: j for j in await self.vpn.ask("GET", "/torrents")}
            except ConnectorError:
                jobs = None
            days = self.store.get("series_share_days", SHARE_DAYS)          # one setting for both
            for g in ours if jobs is not None else []:
                j = jobs.get(g["job"])
                if not j or j["state"] == "done" or time.time() - g["moved"] > days * DAY:
                    self.discard(g)
                    self.store.run("UPDATE film_grabs SET state='cleared' WHERE id=?", g["id"])
        await BuiltinSeries.clear_leftovers(self)

    async def follow_downloads(self) -> None:
        for g in self.store.all("SELECT * FROM film_grabs WHERE state='importing'"):
            if g["id"] not in self.at_work:             # shouldn't happen, but then it may not stay like that forever
                note("filing ended without a result", number=g["id"], release=g["release"], stopped=g["id"] in self.stopped)
                self.store.run("UPDATE film_grabs SET state='attention', problem='Filing stopped halfway.', moved=? WHERE id=?", time.time(), g["id"])
        self.store.run("UPDATE film_grabs SET state='downloading' WHERE state='attention' AND moved < ?", time.time() - RETRY)
        asked = time.time()
        jobs = await self.jobs()
        for g in self.store.all("SELECT * FROM film_grabs WHERE state='downloading'"):
            if g["created"] >= asked or g["protocol"] not in jobs:
                continue                    # started this very moment, or that client doesn't answer now
            j = jobs.get(g["job"])
            if not j:
                note("a download is gone from its downloader", number=g["id"], release=g["release"])
                self.store.run("DELETE FROM film_grabs WHERE id=?", g["id"])      # taken out by hand
                continue
            # time in which nobody looked (VPN down, container off) doesn't count as standing still
            unseen = time.monotonic() - self.watched.get(g["id"], -1e9) > 300
            self.watched[g["id"]] = time.monotonic()
            if unseen or (j.get("done") or 0) > g["done"] or j["state"] in ("queued", "paused", "waiting", "checking"):
                self.store.run("UPDATE film_grabs SET done=?, moved=? WHERE id=?", j.get("done") or 0, time.time(), g["id"])
            elif g["protocol"] == "torrent" and j["state"] in ("downloading", "finding details") and time.time() - g["moved"] > (hours := self.store.get("series_stalled", STALLED)) * 3600:
                await self.failed(g, f"Nothing came in for {hours} hour{'s' if hours != 1 else ''}.")
                continue
            if j["state"] in ("failed", "error"):
                await self.failed(g, j.get("message") or j.get("error") or "The download failed.")
            elif source := self.landed(g["protocol"], j):
                self.file_later(g, source, move=g["protocol"] == "usenet")          # a torrent keeps sharing

    def file_later(self, g: dict, source: Path, move: bool) -> None:
        self.store.run("UPDATE film_grabs SET state='importing' WHERE id=?", g["id"])
        note("ready to be filed", number=g["id"], release=g["release"], source=source, busy=self.disk.locked())

        async def work():
            try:
                await self.bring_in(g, source, move)
            except BaseException:
                self.store.run("UPDATE film_grabs SET state='attention', problem='Filing stopped halfway.', moved=? WHERE id=? AND state='importing'", time.time(), g["id"])
                raise
            finally:
                self.copied.pop(g["id"], None)
                self.at_work.discard(g["id"])
            await self.clear_up()
        self.at_work.add(g["id"])
        self.later(work())

    async def find_strays(self) -> None:
        """Downloads for a film that no longer belong to anything here would stay in the list forever."""
        now, seen = time.monotonic(), {}
        for protocol, client, path in (("usenet", self.usenet, "/jobs"), ("torrent", self.vpn, "/torrents")):
            try:
                rows = await client.ask("GET", path)
            except ConnectorError:
                seen |= {k: t for k, t in self.strays.items() if k[0] == protocol}
                continue
            for j in rows:
                key = protocol, j.get("id") or j["hash"]
                if (j.get("place") or j.get("folder")) != "Movie Downloads" or any(self.store.one(f"SELECT 1 FROM {t} WHERE protocol=? AND job=?", *key) for t in ("film_grabs", "leftovers")) or self.borrowed(*key):
                    continue
                seen[key] = self.strays.get(key, now)
                if now - seen[key] < STRAY:
                    continue                # may have been started this very moment
                if hit := choose.match({"title": j["name"]}, self.every(mine=True)):
                    note("a download without a film was taken back in", release=j["name"], job=key[1])
                    self.begin(hit[0]["id"], j["name"], protocol, key[1], "", j.get("size") or 0)
                elif j["state"] == "failed":
                    self.discard({"protocol": protocol, "job": key[1]})
        self.strays = seen

    async def failed(self, g: dict, why: str) -> None:
        self.refuse(g, why)
        self.discard(g)
        self.store.run("DELETE FROM film_grabs WHERE id=?", g["id"])
        f = self.one(g["film_id"])
        about_grab(self.store, "failed", "film", f["title"], g, why)
        self.note(f["title"], "Download failed" + (", looking for another" if self.works else ""), f"{g['release']}: {why}")
        if self.works:
            self.store.run("UPDATE films SET retry=? WHERE id=?", time.time() + 60, f["id"])         # also when the search below doesn't get to run
            self.later(self.search(f["id"], again=True))

    async def bring_in(self, g: dict, source: Path, move: bool) -> None:
        f = self.one(g["film_id"])
        try:
            async with self.disk:
                filed = await asyncio.to_thread(self.import_film, g, f, source, move)
        except (shared.Stopped, shared.ImportProblem, OSError) as e:
            if g["id"] in self.stopped:
                note("not filed, because it was removed", number=g["id"], release=g["release"])
                return
            if isinstance(e, shared.Unusable):
                await self.failed(g, str(e))
                return
            # something here, like a full disk; tried again later
            self.store.run("UPDATE film_grabs SET state='attention', problem=?, moved=? WHERE id=?", str(e), time.time(), g["id"])
            if g["problem"] != str(e):
                self.note(f["title"], "Downloaded, but not filed yet", f"{g['release']}: {e}")
            return
        self.store.run("UPDATE film_grabs SET state=?, problem='', moved=? WHERE id=?", "done" if g["protocol"] == "torrent" else "cleared", time.time(), g["id"])
        self.store.run("UPDATE films SET retry=NULL, tries=0 WHERE id=?", f["id"])
        if g["protocol"] == "usenet":
            self.discard(g)
        self.note(f["title"], "Filed the film" if filed else "Not filed: what you have is as good", g["release"])
        if filed:
            about_grab(self.store, "filed", "film", f["title"], g)
            self.ready("film")
            self.filed("film", [f["id"]])

    def import_film(self, g: dict, f: dict, source: Path, move: bool) -> bool:
        if not source.exists():
            there = any(p.is_dir() and any(p.iterdir()) for p in (self.downloads / "NzbDownloads", self.downloads / "Torrent downloads"))
            raise (shared.Unusable if there else shared.ImportProblem)("The downloaded files can't be found.")
        found = files.films_in(source)
        if not found:
            raise shared.Unusable("There is no video in this download.")
        path = self.the_film(found, f)
        tail = choose.tail_for(g["release"], f)
        p = choose.parse(g["release"], tail if tail is not None else choose.rest_of(g["release"]))
        if p.quality.source_from != "Name":             # the release name says little, perhaps the file says more
            inner = choose.tail_for(path.name, f)
            other = choose.parse(path.name, inner if inner is not None else choose.rest_of(path.name))
            p = other if other.quality.source_from == "Name" else p
        editions = choose.editions(p.release_title)
        hours, size = (f["runtime"] or 0) / 60, path.stat().st_size
        if not g["manual"]:
            said = choose.splits(path.name)
            if said and choose.tail_for(path.name, f) is None and not any(abs(y - (f["year"] or y)) <= 1 for _, y, _ in said):
                raise shared.Unusable(f"The file in it is called {path.name[:120]}, which is another film.")
            if hours and p.quality.name != "Unknown" and size / choose.GB / hours < choose.SMALLEST[choose.group(p.quality.name)]:
                raise shared.Unusable("The video in it is too small to be the whole film.")
            if (old := f["file"]) and (self.root / old["path"]).exists():
                fits, fitted = choose.fits_edition(f["edition"], editions), choose.fits_edition(f["edition"], old.get("editions", ()))
                if old.get("manual") or fitted and not fits or fits == fitted and choose.weight(p.quality.name) <= choose.weight(old["quality"]):
                    return False

        def going(n: int = 0) -> None:
            if g["id"] in self.stopped:
                raise shared.Stopped
            c, now = self.copied[g["id"]], time.monotonic()
            c[0] += n
            if now - c[2] >= 3:                 # the speed of the last few seconds
                c[4], c[2], c[3] = (c[0] - c[3]) / (now - c[2]), now, c[0]
                note.seldom("copy speed", 10, "copying", done=f"{c[0] // 1048576}MB", of=f"{c[1] // 1048576}MB", speed=speed(c[4], 1))
        self.copied[g["id"]] = [0, size, time.monotonic(), 0, 0.0]
        going()
        more = subs.from_folders(source, [path], {path: [f["title"]]}, g["release"]).get(path, [])
        came = picked.came_with(path, more)         # while it is all still where it was downloaded
        form = self.store.get("film_names", {}).get("file", files.FILE)
        label = " ".join(choose.TAGS[e] for e in sorted(editions) if choose.TAGS[e])
        target = files.place(path, f, files.file_name(f, p.quality, p.group or "", label, Path(g["release"]).name, form), self.root, move, going, more)
        self.store.run("UPDATE films SET file=? WHERE id=?", json.dumps(self.describe(target, f, p, editions, g["release"]) | ({"manual": True} if g["manual"] else {})), f["id"])
        keep_came(self.store, "film", g["release"], came)
        return True

    @staticmethod
    def the_film(found: list[Path], f: dict) -> Path:
        """The largest video, unless there are several that could be it."""
        large = [p for p in found if p.stat().st_size > found[0].stat().st_size * .6]
        if len(large) == 1:
            return large[0]
        if all(choose.PARTS.search(p.stem) for p in large):
            raise shared.Unusable("The film is cut into parts.")
        named = [p for p in large if choose.tail_for(p.name, f) is not None] or [p for p in large if choose.tail_for(p.parent.name, f) is not None]
        if len(named) != 1:
            raise shared.Unusable("There are several films in it, and it isn't clear which one this is.")
        return named[0]

    async def retry_import(self, id: int) -> None:
        self.store.run("UPDATE film_grabs SET state='downloading', problem='' WHERE id=? AND state='attention'", id)

    # ---- collections
    async def collection(self, id: int) -> dict:
        """All films of a collection, and which of them are here."""
        c = await self.info.collection(id)
        if not c:
            raise ConnectorError("TMDB doesn't have this collection any more.")
        here = {t.ref: t for t in await self.titles()}
        row = self.store.one("SELECT follow, keeper FROM collections WHERE id=?", id)
        parts = []
        for p in c["parts"]:
            t = here.get(f"tmdb:{p['tmdb']}") or self.found(p)
            parts.append({"ref": t.ref, "title": t.title, "year": t.year, "poster": t.poster, "date": p["date"], "id": t.id, "state": t.state})
        return {"id": id, "title": c["title"], "follow": bool(row and row["follow"]), "radarr": bool(row and row["follow"] and row["keeper"]), "parts": parts}

    async def follow(self, id: int, on: bool) -> None:
        c = await self.info.collection(id)
        if not c:
            raise ConnectorError("TMDB doesn't have this collection any more.")
        today = time.strftime("%Y-%m-%d")
        known = [p["tmdb"] for p in c["parts"] if p["date"] and p["date"] <= today]          # what is out already is yours to choose
        self.store.run("INSERT INTO collections (id,title,follow,known) VALUES (?,?,?,?) ON CONFLICT(id) DO UPDATE SET title=excluded.title, follow=excluded.follow, known=excluded.known, keeper='', looked=0",
                       id, c["title"], int(on), json.dumps(known))
        self.note(c["title"], "You follow this collection" if on else "You no longer follow this collection")
        if on:
            self.later(self.new_parts())

    async def at_theirs(self) -> set[str]:
        """What Radarr has. When it doesn't answer, what it had the last time, just like Hub.theirs."""
        if not (radarr := self.radarr()):
            return set()
        try:
            return {t.ref for t in await radarr.titles()}
        except ConnectorError:
            return {ref for ref, _ in self.store.get("theirs.film", [])}

    async def new_parts(self) -> None:
        """Adds what was announced since the last time."""
        theirs = None
        for row in self.store.all("SELECT * FROM collections WHERE follow=1 AND keeper='' AND looked < ?", time.time() - DAY):
            c = await self.info.collection(row["id"])
            self.store.run("UPDATE collections SET looked=? WHERE id=?", time.time(), row["id"])
            known = set(json.loads(row["known"]))
            here = {t.ref for t in await self.titles()}
            theirs = await self.at_theirs() if theirs is None else theirs
            for p in c["parts"] if c else []:
                if p["tmdb"] in known or f"tmdb:{p['tmdb']}" in theirs:          # what Radarr has, Radarr downloads
                    continue
                if f"tmdb:{p['tmdb']}" not in here:
                    try:
                        await self.add(f"tmdb:{p['tmdb']}", profile=row["profile"])
                    except ConnectorError as e:
                        self.note(p["title"], "Could not be added", str(e))
                        continue
                    self.note(p["title"], "Added because you follow its collection", row["title"])
                known.add(p["tmdb"])            # also after you remove it, it doesn't come back by itself
                self.store.run("UPDATE collections SET known=? WHERE id=?", json.dumps(sorted(known)), row["id"])

    # ---- everything that happens by itself
    async def news(self) -> None:
        """The latest uploads of all indexers, held against what is wanted."""
        every = self.every()
        if not any(f["monitored"] and not choose.finished(f) and choose.started(f) for f in every):
            self.latest.forget()
            return
        rows, _ = await self.latest.check(self.browser, "films")
        self.next_news = self.latest.next()
        self.kept.saw(rows)
        good: dict[int, list[dict]] = {}
        for n, r in enumerate(rows):
            if n % 20 == 19:
                await asyncio.sleep(0)          # after a long time off there can be many
            c = self.judge(r, every)
            if c.ok:
                good.setdefault(c.film["id"], []).append(r)
        for id, found in good.items():          # there may be a better one that isn't among the latest
            await started_by("news", self.search(id, more=found))

    async def search_owed(self) -> None:
        for f in self.store.all("SELECT id FROM films WHERE retry IS NOT NULL AND retry <= ? LIMIT 5", time.time()):
            await self.search(f["id"])

    def own_search(self, f: dict, missed: float | None = None) -> float:
        """From when a film that is out gets a search of its own again: right when it comes out, then every day for a month, and after that now and then."""
        since = choose.starts(f).timestamp()
        if f["searched"] < since and since > f["added"]:
            return since
        wait = DAY if time.time() - max(since, f["added"]) < 30 * DAY else 14 * DAY
        at = f["searched"] + (30 * DAY if f["file"] else wait)
        missed = self.latest.missed_until() if missed is None else missed
        return min(at, max(missed, f["searched"] + DAY)) if f["searched"] < missed else at          # an upload may have gone by unseen

    def plan(self, f: dict) -> dict:
        """What happens next for a film, and from when."""
        if f["id"] in self.searching:
            return {"state": "now", "at": None}
        if not f["monitored"]:
            return {"state": "unwatched", "at": None}
        if choose.finished(f):
            return {"state": "done", "at": None}
        if self.busy(f):
            return {"state": "busy", "at": None}
        if not choose.started(f):
            when = choose.starts(f)
            return {"state": "waiting", "at": when and when.timestamp()}
        at = 0 if str(f["id"]) in self.line.waiting else f["retry"] if f["retry"] is not None else self.own_search(f)
        return {"state": "planned" if at > time.time() else "soon", "at": at}

    def looked(self, id: int) -> dict | None:
        """When this film was last searched for, what that came to, and what comes next."""
        if id < FIRST:
            return None
        f = self.one(id)
        return {"at": f["searched"] or None, "last": self.past.last([id]).get(id), "next": self.plan(f), "news": self.latest.about(self.browser), "indexers": any(x["on"] for x in self.browser.indexers())}

    def due(self) -> list[int]:
        """Films that get a search of their own now."""
        out, now, missed = [], time.time(), self.latest.missed_until()
        for f in self.every():
            if not f["monitored"] or choose.finished(f) or not choose.started(f) or f["retry"] is not None:
                continue
            if self.own_search(f, missed) < now:
                out.append((f["searched"], f["id"]))
        return [id for _, id in sorted(out)]

    async def upkeep(self) -> None:
        if not self.tidying.locked():
            async with self.tidying:
                await self._upkeep()

    async def _upkeep(self) -> None:
        if (radarr := self.theirs()) and not self.comparing.locked():
            async with self.comparing:
                try:
                    if self.store.one("SELECT 1 FROM films WHERE keeper='radarr'"):          # only after the list was copied
                        await self.sync(radarr)
                    await self.compare_choices(radarr)
                except ConnectorError as e:
                    note("films: Radarr couldn't be asked", error=str(e))
        there = await asyncio.to_thread(self.posters.names)
        for f in self.every():
            recent = not f["file"] or not f["digital"] or f["digital"] > (datetime.now(timezone.utc) - timedelta(days=60)).strftime("%Y-%m-%d")
            if time.time() - f["refreshed"] > (2 * HALF_DAY if recent and not f["keeper"] else 30 * DAY):
                await self.refresh(f["id"])
                await self.look_at_file(f["id"])
            elif f["poster"] and self.posters.name("film", f["tmdb"], f["poster"]) not in there:
                await self.posters.keep("film", f["tmdb"], f["poster"])
        for id in self.due()[:10]:
            await self.look_at_file(id)
            await self.search(id)
            await asyncio.sleep(1)
        await self.new_parts()
        if self.root.is_dir():
            async with self.disk:
                gone = await asyncio.to_thread(shared.empty_bin, self.root, files.KEEP_DAYS)
            if gone:
                self.note("", f"Deleted from the bin after {files.KEEP_DAYS} days: {len(gone)}", ", ".join(gone))

    async def keep(self) -> None:
        self.store.run("UPDATE film_grabs SET state='downloading' WHERE state='importing'")
        upkeep = strays = owed = sweep = 0.0
        while True:
            try:
                # what was started before a switch back to Radarr is still finished and cleared
                await self.follow_downloads()
                await self.clear_up()
                if self.works and self.info.key:
                    now = time.monotonic()
                    if now > strays:
                        strays = now + STRAY / 2
                        await self.find_strays()
                    if now > owed:
                        owed = now + 30
                        self.later(self.mover.recover())
                        self.later(self.search_owed())
                        self.line.go()
                    if now > sweep:
                        sweep = now + QUARTER * 2
                        self.later(self.sweep())
                    if now > self.next_news:
                        self.next_news = now + QUARTER
                        self.later(self.news())
                    if now > upkeep:
                        upkeep = now + QUARTER * 2
                        self.later(self.upkeep())
            except ConnectorError:
                pass
            except Exception as e:          # this loop must never end
                print("Films:", repr(e), flush=True)
                note.failed("films, unexpected", e)
            await asyncio.sleep(3 if self.jobs_listed() else 10)

    # ---- taking over from Radarr
    async def copy_from(self, radarr) -> None:
        """Copies the list from Radarr. Reads only: nothing in Radarr or on disk changes."""
        await self.check(write=False)
        if self.copying and not self.copying["ended"]:
            raise ConnectorError("The list is being copied already.")
        movies = await radarr.get("movie")
        if movies and not any((self.root / self.folder_of(m)).is_dir() for m in movies):
            raise ConnectorError("None of Radarr's film folders are in the films folder of Thuisbios. The line in your compose file points to another folder.")
        self.copying = {"total": len(movies), "at": 0, "copied": 0, "skipped": [], "ended": False}
        self.later(self._copy(radarr, movies, self.copying))

    def folder_of(self, m: dict) -> str:
        """Where a film of Radarr is in our folder. The last part of its path, or two when films are sorted into folders."""
        parts = [p for p in str(m.get("path") or "").replace("\\", "/").split("/") if p not in ("", ".", "..")] or ["-"]
        for n in (1, 2, 3):
            if (self.root / "/".join(parts[-n:])).is_dir():
                return "/".join(parts[-n:])
        return parts[-1]

    async def _copy(self, radarr, movies: list[dict], job: dict) -> None:
        async with self.comparing:
            try:
                profiles = {p["id"]: p for p in await radarr.get("qualityprofile")}
                await self.names_like(radarr)
                for m in movies:
                    job["at"] += 1
                    if self.store.one("SELECT 1 FROM films WHERE tmdb=?", m.get("tmdbId") or 0):
                        continue
                    try:
                        await self.copy_one(m, profiles)
                        job["copied"] += 1
                    except ConnectorError as e:
                        job["skipped"].append(f"{m['title']}: {e}")
                await self.copy_collections(radarr, profiles)
                if self.mode == "on":           # copied after the switch: from now on these are ours as well
                    await self.take_over(False)
                self.note("", f"Copied {job['copied']} films from Radarr", "; ".join(job["skipped"]))
            finally:
                job["ended"] = True

    async def before_moving(self, radarr) -> dict:
        if not self.store.get("film_names"):
            await self.names_like(radarr)
        return {p["id"]: p for p in await radarr.get("qualityprofile")}

    async def take_in(self, radarr, m: dict, profiles: dict) -> tuple[int, str]:
        """One film of Radarr, not followed yet. Changes nothing in Radarr or on disk. An error means that it has to stay there."""
        folder = self.folder_of(m)
        if self.store.one("SELECT 1 FROM films WHERE path=?", folder):
            raise ConnectorError(f"Another film in Thuisbios uses the folder {folder}.")
        id = await self.copy_one(m | {"monitored": False}, profiles, "")
        if self.one(id)["warning"]:
            raise ConnectorError(f"Radarr has a file of this film in {m.get('path')}, and Thuisbios can't find it in the films folder.")
        f = self.one(id)                # the same start as for every other film, whatever Radarr had
        if f["file"] or not m.get("monitored") or choose.started(f):
            return id, ""
        when = choose.starts(f)
        return id, f"Not out at home yet. Thuisbios starts looking on {when.day}-{when.month}-{when.year}." if when else "It has no release date yet, so Thuisbios doesn't look for it yet."

    async def settle_copy(self, radarr, id: int, m: dict, profiles: dict) -> None:
        """Copying took everything over already."""

    async def names_like(self, radarr) -> None:
        form = await radarr.get("config/naming")
        self.store.put("film_names", {"folder": form.get("movieFolderFormat") or files.FOLDER, "file": (form.get("standardMovieFormat") or files.FILE) if form.get("renameMovies") else "{Original Filename}"})

    async def copy_one(self, m: dict, profiles: dict, keeper: str = "radarr") -> int:
        found = await self.info.details(m.get("tmdbId") or 0)
        if not found:
            raise ConnectorError("TMDB doesn't have it.")
        profile = profiles.get(m.get("qualityProfileId")) or {}
        id = self.insert(found, self.profile_like(profile), self.folder_of(m), start="digital", monitored=int(bool(m.get("monitored"))), keeper=keeper)
        await self.posters.keep("film", found["tmdb"], found["poster"])
        await self.see(id, m, profile)
        return id

    async def see(self, id: int, m: dict, profile: dict) -> None:
        """Matches the file on disk with what Radarr says about it."""
        # a file that Radarr was content with isn't downloaded again
        content = bool(m.get("hasFile")) and not (profile.get("upgradeAllowed") and (m.get("movieFile") or {}).get("qualityCutoffNotMet"))
        self.store.run("UPDATE films SET upgrade=? WHERE id=?", int(not content), id)
        there, f = await self.look_at_file(id), self.one(id)
        if there and f["file"]["quality"] == "Unknown":
            theirs = ((((m.get("movieFile") or {}).get("quality") or {}).get("quality")) or {}).get("name", "")
            theirs = theirs.replace("Remux-", "Bluray-") + " Remux" if theirs.startswith("Remux-") else theirs
            if known := next((q for q, label in names.LABELS.items() if label == theirs), None):
                self.store.run("UPDATE films SET file=? WHERE id=?", json.dumps(f["file"] | {"quality": known}), id)
        lost = bool(m.get("hasFile")) and not there
        text = "Radarr has a file of this film, and Thuisbios can't find it in the films folder. So Thuisbios doesn't look for it, and it won't be downloaded again."
        if lost != (f["warning"] == text):
            self.store.run("UPDATE films SET warning=?, monitored=? WHERE id=?", text if lost else "", int(not lost and bool(m.get("monitored"))), id)

    async def sync(self, radarr) -> None:
        """During the trial Radarr goes on by itself. This follows what changed there."""
        movies = {m["tmdbId"]: m for m in await radarr.get("movie") if m.get("tmdbId")}
        profiles = {p["id"]: p for p in await radarr.get("qualityprofile")}
        rows = {f["tmdb"]: f for f in self.every()}
        for tmdb, m in movies.items():
            f = rows.get(tmdb)
            if not f:
                try:
                    await self.copy_one(m, profiles)
                except ConnectorError as e:
                    note("films: not copied", title=m["title"], error=str(e))
            elif f["keeper"]:
                if bool(m.get("hasFile")) != bool(f["file"]) or f["file"] and not (self.root / f["file"]["path"]).exists():
                    await self.see(f["id"], m, profiles.get(m.get("qualityProfileId")) or {})
                if not f["warning"] and bool(m.get("monitored")) != bool(f["monitored"]):
                    self.store.run("UPDATE films SET monitored=? WHERE id=?", int(bool(m.get("monitored"))), f["id"])
            else:
                text = "This film is in Radarr as well, so both may download it. Remove it from one of the two."
                if not f["warning"]:
                    self.store.run("UPDATE films SET warning=? WHERE id=?", text, f["id"])
        for tmdb, f in rows.items():
            if tmdb not in movies and f["keeper"] and movies:
                self.store.run("DELETE FROM films WHERE id=?", f["id"])
            elif tmdb not in movies and f["warning"].startswith("This film is in Radarr as well"):
                self.store.run("UPDATE films SET warning='' WHERE id=?", f["id"])

    async def copy_collections(self, radarr, profiles: dict) -> None:
        try:
            rows = await radarr.get("collection")
        except ConnectorError:              # a version without them
            return
        for c in rows:
            if c.get("monitored") and c.get("tmdbId"):
                # what is missing now was left out on purpose
                self.store.run("INSERT OR IGNORE INTO collections (id,title,follow,keeper,known,profile) VALUES (?,?,1,'radarr',?,?)", c["tmdbId"], c.get("title") or "",
                               json.dumps([m["tmdbId"] for m in c.get("movies") or [] if m.get("tmdbId")]), self.profile_like(profiles.get(c.get("qualityProfileId")) or {}))

    async def compare_choices(self, radarr) -> None:
        """In the trial: what did Radarr take, and what would we have taken?"""
        until = time.time() - 2700              # gives both of them time to see it
        since = self.store.get("films_compared") or until
        rows = await radarr.get("history/since", date=datetime.fromtimestamp(since, timezone.utc).isoformat(), eventType="grabbed", includeMovie="true")
        every = {f["tmdb"]: f for f in self.every() if f["keeper"]}
        for h in rows:
            if not since < datetime.fromisoformat(h["date"].replace("Z", "+00:00")).timestamp() <= until or not (f := every.get((h.get("movie") or {}).get("tmdbId"))):
                continue
            release = h["sourceTitle"]
            ours = [g["release"] for g in self.store.all("SELECT release FROM film_grabs WHERE state='trial' AND film_id=? ORDER BY id", f["id"])]
            if release in ours:
                self.note(f["title"], "Same choice as Radarr", release, True)
            elif ours:
                self.note(f["title"], "Another choice than Radarr", f"Radarr: {release}. Thuisbios: {ours[-1]}", True)
            else:
                c = self.judge({"title": release, "size": 0, "protocol": "usenet", "source": ""}, [*every.values()])
                why = "It takes this for another film." if not c.film or c.film["id"] != f["id"] else next((w for w in c.why if "being downloaded" not in w), "It read the name well, but didn't come across this release.")
                self.note(f["title"], "Only Radarr took this", f"{release}. {why}", True)
            self.store.run("DELETE FROM film_grabs WHERE state='trial' AND film_id=?", f["id"])
        self.store.put("films_compared", until)

    @staticmethod
    def profile_like(profile: dict) -> int:
        """Our choice that looks most like theirs: the best picture that it allows."""
        def allowed(items):
            for i in items or []:
                if i.get("allowed"):
                    yield from ([q["quality"] for q in i["items"]] if i.get("items") else [i["quality"]] if i.get("quality") else [])
        most = max((q.get("resolution") or 0 for q in allowed(profile.get("items"))), default=1080)
        return next((k for k, (_, _, high) in choose.PROFILES.items() if most <= high), 6)

"""What was downloaded, from where and what failed, kept for the statistics page.

Every event is written down when it happens and stays, also after its film or series is removed. What Sonarr and Radarr
did is copied from their history, so that it stays when they are gone.
"""
from __future__ import annotations

import asyncio
import json
import re
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from .connectors.base import ConnectorError, Unreachable
from .diary import note
from .series import hints
from .store import Store

EVERY, SOON = 6 * 3600, 600         # seconds between two copies of the history, and at least before one for the page
PATIENCE = 6                # seconds that the page waits for that
OVERLAP = 86400             # read again each time, for what was written in the meantime
FAILED = 15                 # failed downloads that are shown
SHOWN = 100                 # downloads that the history gives at a time
OWN = "Thuisbios"
PROTOCOL = {"1": "usenet", "2": "torrent", "usenet": "usenet", "torrent": "torrent"}


def record(store: Store, what: str, kind: str, title: str, *, n: int = 1, size: int = 0, source: str = "", protocol: str = "", release: str = "", why: str = "",
           at: float | None = None, app: str = OWN, key: str | None = None, job: str = "") -> int:
    """what is grab, filed, failed, subtitle, or own for a link or file you added yourself, which only the history shows. For a subtitle, source is the site and
    release the language. The same key is only counted once. Gives the number of a new line."""
    return store.run("INSERT INTO events (at,what,kind,title,n,size,source,protocol,release,why,app,key,job) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(key) DO UPDATE SET n=MAX(n, excluded.n)",
              at or time.time(), what, kind, title, n, size or 0, source or "", protocol or "", release, why[:600], app, key, job).lastrowid


def keep_why(store: Store, event: int, about: dict) -> None:
    """Why the release of this line was taken (films/picked.py)."""
    store.run("INSERT OR REPLACE INTO picks (event,data) VALUES (?,?)", event, json.dumps(about))


def keep_came(store: Store, kind: str, release: str, came: dict) -> None:
    """Which subtitles were in that download after all."""
    row = store.one("SELECT p.event, p.data FROM picks p JOIN events e ON e.id=p.event WHERE e.kind=? AND e.release=? ORDER BY e.id DESC LIMIT 1", kind, release)
    if row:
        keep_why(store, row["event"], json.loads(row["data"]) | {"came": came})


def about_grab(store: Store, what: str, kind: str, title: str, g: dict, why: str = "", at: float | None = None) -> None:
    """For a row of the grabs of films or series."""
    record(store, what, kind, title, n=len(json.loads(g["episodes"])) if "episodes" in g else 1, size=g["size"], source=g["source"], protocol=g["protocol"], release=g["release"], why=why, at=at)


def day_of(t: float) -> date:
    return datetime.fromtimestamp(t).date()


def midnight(d: date) -> float:
    return datetime(d.year, d.month, d.day).timestamp()


def steps(first: date, last: date) -> tuple[str, list[date]]:
    """In what steps a chart of these days goes, and where each one starts."""
    days = (last - first).days + 1
    if days <= 31:
        return "day", [first + timedelta(days=i) for i in range(days)]
    if days <= 183:
        start = first - timedelta(days=first.weekday())
        return "week", [start + timedelta(days=i) for i in range(0, (last - start).days + 1, 7)]
    if days <= 3 * 366:
        months = range(first.year * 12 + first.month - 1, last.year * 12 + last.month)
        return "month", [date(m // 12, m % 12 + 1, 1) for m in months]
    return "year", [date(y, 1, 1) for y in range(first.year, last.year + 1)]


class Stats:
    def __init__(self, store: Store, apps=lambda: []):
        self.store, self.apps = store, apps             # apps() gives the connectors of Sonarr and Radarr that are connected
        self.copying = asyncio.Lock()
        self.looked: dict[str, float] = {}
        self.problems: dict[str, str] = {}
        self.away: set[str] = set()     # of those problems, the apps that gave no answer at all
        if not store.get("stats_filled"):
            try:
                with store.transaction():
                    self.look_back()
                    store.put("stats_filled", time.time())
            except Exception as e:              # the app starts without it, and tries again the next time
                note.failed("statistics: what happened before", e)

    # ---- what happened before this was kept
    def look_back(self) -> None:
        """From the lists of downloads, the log of each engine and the subtitles that were placed."""
        there = {r["name"] for r in self.store.all("SELECT name FROM sqlite_master WHERE type='table'")}
        for kind, grabs, parent, key, log in (("series", "grabs", "series", "series_id", "series_log"), ("film", "film_grabs", "films", "film_id", "film_log")):
            if log not in there:
                continue
            known: dict[str, dict] = {}
            lines = self.store.all(f"SELECT * FROM {log} WHERE NOT trial ORDER BY id")
            start = lines[0]["created"] if lines else float("inf")          # what happened before that is only in the list
            for g in self.store.all(f"SELECT g.*, t.title title FROM {grabs} g JOIN {parent} t ON t.id=g.{key} WHERE g.state!='trial' ORDER BY g.id"):
                known[g["release"]] = g
                if g["source"]:             # without one it was found again among the downloads, and started before
                    about_grab(self.store, "grab", kind, g["title"], g, at=g["created"])
                if g["state"] in ("done", "cleared") and g["moved"] < start:
                    about_grab(self.store, "filed", kind, g["title"], g, at=g["moved"])
            for x in lines:
                if x["what"].startswith("Downloading "):
                    m = re.fullmatch(r"(.+) from (.+?)(?:\. You chose this one\.|\. Found earlier, .*)?", x["detail"])
                    if not m:
                        continue
                    old = known.get(m[1])
                    if old and old["source"] and abs(old["created"] - x["created"]) < 60:
                        continue
                    more = re.search(r" and (\d+) more$", x["what"])
                    g = {"release": m[1], "source": "" if m[2] == "None" else m[2], "protocol": "", "size": 0, "n": len(re.findall(r"S\d+E\d+", x["what"])) + int(more[1] if more else 0) or 1}
                    known.setdefault(m[1], g)
                    record(self.store, "grab", kind, x["series"], n=g["n"], source=g["source"], release=m[1], at=x["created"])
                elif x["what"].startswith("Download failed"):
                    release, _, why = x["detail"].partition(": ")
                    g = known.get(release) or {}
                    record(self.store, "failed", kind, x["series"], source=g.get("source", ""), protocol=g.get("protocol", ""), size=g.get("size", 0), release=release, why=why, at=x["created"])
                elif x["what"].startswith("Filed "):
                    release = x["detail"].split(". Not an episode that was asked for:")[0]
                    g, count = known.get(release) or {}, re.search(r"\d+", x["what"])
                    record(self.store, "filed", kind, x["series"], n=int(count[0]) if count else 1, source=g.get("source", ""), protocol=g.get("protocol", ""), size=g.get("size", 0), release=release, at=x["created"])
        for x in self.store.all("SELECT * FROM subtitle_seen WHERE file!=''") if "subtitle_seen" in there else ():
            kind, _, path = x["video"].partition("/")
            language = re.search(r"\.(nl|en)\b[^/]*$", x["file"])
            record(self.store, "subtitle", kind, Path(path).stem, source=x["found"].split(":")[0], release=language[1] if language else "", at=x["created"])

    # ---- Sonarr and Radarr
    async def keep(self) -> None:
        while True:
            await self.copy()
            await asyncio.sleep(EVERY)

    async def copy(self) -> None:
        async with self.copying:
            for app in self.apps():
                self.looked[app.label] = time.monotonic()
                self.away.discard(app.label)
                try:
                    await self.history(app)
                    self.problems.pop(app.label, None)
                except ConnectorError as e:
                    self.problems[app.label] = str(e)
                    if isinstance(e, Unreachable):
                        self.away.add(app.label)
                    note.seldom(f"statistics {app.label}", 3600, "statistics: history not read", app=app.label, error=e)
                except Exception as e:          # an answer that looks different than expected
                    self.problems[app.label] = f"{app.label} gave an answer that Thuisbios can't read."
                    note.failed(f"statistics: history of {app.label}", e)

    async def history(self, app) -> None:
        name, key, id = app.label, f"stats_{app.label.lower()}", "seriesId" if app.kind == "series" else "movieId"
        since = self.store.get(key, 0)
        rows = await app.get("history/since", timeout=120, date=datetime.fromtimestamp(max(0, since - OVERLAP), timezone.utc).isoformat())
        if not rows:
            return
        titles = {x["id"]: x["title"] for x in await app.get(app.path, timeout=60)}
        when = lambda h: datetime.fromisoformat(h["date"].replace("Z", "+00:00")).timestamp()
        rows.sort(key=when)
        # a season is one download, with a line for each of its episodes
        together: dict[tuple, list[dict]] = {}
        for h in rows:
            what = {"grabbed": "grab", "downloadFolderImported": "filed", "downloadFailed": "failed"}.get(h.get("eventType"))
            if what:
                one = h.get("downloadId") if what != "filed" else None
                together.setdefault((what, one or f"#{h['id']}"), []).append(h)
        with self.store.transaction():
            for (what, one), group in together.items():
                h, data = group[0], {k.lower(): v for k, v in (group[0].get("data") or {}).items()}
                job = h.get("downloadId") or ""
                g = job and what != "grab" and self.store.one("SELECT * FROM events WHERE app=? AND what='grab' AND job=? ORDER BY id DESC LIMIT 1", name, job) or {"source": "", "protocol": "", "size": 0, "n": 1}
                size = int(data.get("size") or 0) or g["size"] // (g["n"] if what == "filed" else 1)
                record(self.store, what, app.kind, titles.get(h.get(id), ""), n=len(group), size=size, source=re.sub(r" \(Prowlarr\)$", "", data.get("indexer") or "") or g["source"], protocol=PROTOCOL.get(str(data.get("protocol")).lower(), "") or g["protocol"],
                       release=h.get("sourceTitle") or "", why=data.get("message") or "", at=when(h), app=name, key=f"{name}:{what}:{one}", job=job)
            self.store.put(key, when(rows[-1]))
        note("statistics: history read", app=name, lines=len(rows), events=len(together))

    # ---- the pages
    def told(self) -> list[str]:
        """The problems to show. An app that is off is left out when you asked for that."""
        return [self.problems[a.label] for a in self.apps()
                if a.label in self.problems and not (a.label in self.away and self.store.get(f"quiet.{a.kind}"))]

    async def fresh(self) -> None:
        if any(time.monotonic() - self.looked.get(app.label, -SOON) >= SOON for app in self.apps()):
            task = asyncio.create_task(self.copy())
            await asyncio.wait({task}, timeout=PATIENCE)            # goes on by itself when it takes longer

    async def page(self, first: date | None, last: date | None) -> dict:
        await self.fresh()
        return self.about(first, last) | {"reading": self.copying.locked()}

    def downloads(self, kind: str = "", q: str = "", before: int = 0) -> dict:
        """Each download once, the newest first, with how it ended. before is the id of the last one that was already shown."""
        found: list[dict] = []
        started: dict[tuple, dict] = {}
        for r in self.store.all("SELECT * FROM events WHERE what IN ('grab','own','filed','failed') ORDER BY at, id"):
            key = (r["app"], r["job"]) if r["job"] else (r["app"], r["kind"], r["release"])
            x = started.get(key) if r["what"] in ("filed", "failed") else None
            if x is None:
                x = {k: r[k] for k in ("id", "at", "kind", "title", "n", "size", "source", "protocol", "release", "app")} | {"state": "started", "why": "", "ended": None,
                     "subtitles": r["what"] == "grab" and r["why"] == "subtitles"}
                found.append(x)
                if r["what"] in ("grab", "own"):
                    started[key] = x
            if r["what"] == "filed":                # a season of Sonarr is filed one episode at a time
                x |= {"state": "done", "ended": r["at"], "why": ""}
            elif r["what"] == "failed" and x["state"] != "done":
                x |= {"state": "failed", "ended": r["at"], "why": r["why"]}
        kept = {r["event"] for r in self.store.all("SELECT event FROM picks")}
        for x in found:
            # of what another app took there is only the name to go by, but that it chose is worth knowing
            x["explained"] = x["id"] in kept or x["app"] != OWN and x["kind"] != "other"
        q = q.strip().lower()
        found = [x for x in reversed(found) if (not kind or x["kind"] == kind) and (not q or q in f"{x['title']} {x['release']} {x['source']}".lower())]
        found.sort(key=lambda x: -x["at"])
        start = next((i + 1 for i, x in enumerate(found) if x["id"] == before), 0) if before else 0
        return {"rows": found[start:start + SHOWN], "more": len(found) > start + SHOWN, "problems": self.told(),
                "reading": self.copying.locked()}

    def why(self, id: int) -> dict | None:
        """Why the release of this download was taken, or nothing when there is no such download."""
        e = self.store.one("SELECT title, release, app, kind FROM events WHERE id=?", id)
        if not e:
            return None
        row = self.store.one("SELECT data FROM picks WHERE event=?", id)
        return e | {"pick": json.loads(row["data"]) if row else None, "subs": hints.read({"title": e["release"]})}

    def about(self, first: date | None, last: date | None) -> dict:
        start = {r["app"]: r["at"] for r in self.store.all("SELECT app, MIN(at) at FROM events GROUP BY app ORDER BY app=? DESC, app", OWN)}
        today = date.today()
        last = min(last or today, today)
        first = min(first or (day_of(min(start.values())) if start else today), last)
        unit, starts = steps(first, last)
        span = midnight(first), midnight(last + timedelta(days=1))
        rows = self.store.all("SELECT * FROM events WHERE what!='own' AND at>=? AND at<? ORDER BY at", *span)
        columns = [{"from": max(a, first).isoformat(), "until": min(b - timedelta(days=1), last).isoformat(), "film": 0, "series": 0, "subtitle": 0, "failed": 0} for a, b in zip(starts, [*starts[1:], last + timedelta(days=1)])]
        limits, at = [midnight(d) for d in starts[1:]], 0
        total = {"film": 0, "series": 0, "subtitle": 0, "failed": 0, "grab": 0, "size": 0}
        indexers: dict[str, dict] = {}
        sites: dict[str, dict] = {}
        shows = set()
        for r in rows:
            while at < len(limits) and r["at"] >= limits[at]:
                at += 1
            what, n = (r["kind"], r["n"]) if r["what"] == "filed" else (r["what"], 1)
            total[what] += n
            if what in columns[at]:
                columns[at][what] += n
            if r["what"] == "filed":
                total["size"] += r["size"]
                if r["kind"] == "series":
                    shows.add(r["title"])
            elif r["what"] == "subtitle":
                x = sites.setdefault(r["source"], {"id": r["source"], "nl": 0, "en": 0, "n": 0})
                x["n"] += 1
                if r["release"] in ("nl", "en"):
                    x[r["release"]] += 1
            else:
                x = indexers.setdefault(r["source"].lower(), {"name": r["source"], "protocol": "", "grab": 0, "failed": 0})
                x[r["what"]] += 1
                x["protocol"] = r["protocol"] or x["protocol"]
        return {"first": first.isoformat(), "last": last.isoformat(), "unit": unit, "columns": columns, "total": total | {"shows": len(shows)},
                "indexers": sorted(indexers.values(), key=lambda x: (not x["name"], -x["grab"], -x["failed"], x["name"].lower())), "sites": sorted(sites.values(), key=lambda x: -x["n"]),
                "failed": [{k: r[k] for k in ("at", "title", "release", "source", "why", "app")} for r in reversed(rows) if r["what"] == "failed"][:FAILED],
                "since": [{"app": k, "at": v} for k, v in start.items()], "problems": self.told()}

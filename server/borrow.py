"""Dutch or English subtitles out of another release: downloads one that is known to have them, for its subtitles only.

The video in it is never used and never comes in the library. An NZB download goes right after it was read, a torrent is
shared first, like the ones that were chosen for the library.
"""
from __future__ import annotations

import time
from pathlib import Path

from .connectors import ConnectorError
from .diary import note
from .series import choose, files, hints, lines, subs, tracks
from .series.engine import SHARE_DAYS, STALLED
from .stats import record

SCHEMA = """
CREATE TABLE IF NOT EXISTS subtitle_loans (id INTEGER PRIMARY KEY, kind TEXT NOT NULL, item INTEGER NOT NULL, title INTEGER NOT NULL, label TEXT NOT NULL, release TEXT NOT NULL, protocol TEXT NOT NULL, job TEXT NOT NULL,
  size INTEGER NOT NULL, created REAL NOT NULL, moved REAL NOT NULL, done INTEGER NOT NULL DEFAULT 0, state TEXT NOT NULL DEFAULT 'downloading', source TEXT NOT NULL DEFAULT '', automatic INTEGER NOT NULL, more INTEGER NOT NULL);
"""         # the state goes from downloading to ready and, for a torrent, sharing
MOST = 10                   # GB, until the owner chooses another number
GB = 1024 ** 3
SITE = "release"            # its name in the order, next to the sites


class Borrow:
    def __init__(self, store, engine):
        self.store, self.engine = store, engine         # engine: which one goes with a kind
        self.watched: dict[int, float] = {}
        with store.lock:
            store.db.executescript(SCHEMA)

    def setup(self) -> dict:
        return {"on": True, "most": MOST} | self.store.get("subtitle_release", {})

    def has(self, protocol: str, job: str) -> bool:
        """So that nobody takes it for a download that lost its film or episode."""
        return self.store.one("SELECT 1 FROM subtitle_loans WHERE protocol=? AND job=?", protocol, job) is not None

    def under_way(self, kind: str, item: int) -> dict | None:
        return self.store.one("SELECT * FROM subtitle_loans WHERE kind=? AND item=? AND state!='sharing'", kind, item)

    def list(self) -> list[dict]:
        return [{"label": r["label"], "release": r["release"], "size": r["size"], "done": r["done"]} for r in self.store.all("SELECT * FROM subtitle_loans WHERE state!='sharing' ORDER BY id")]

    async def offers(self, want, languages: list[str]) -> list[dict]:
        """Releases of only this film or episode that are known to have subtitles in one of these languages. One that has both goes
        first, then those of which the indexer looked inside, and then the smallest."""
        engine, most = want.engine, self.setup()["most"] * GB
        if want.kind == "film":
            film = engine.one(want.item)
            choices = [c for c in (await engine.look(film, by_hand=True))[0] if c.film and c.film["id"] == want.item]
        else:
            id = self.store.one("SELECT series_id FROM episodes WHERE id=?", want.item)["series_id"]
            series, eps = engine.one(id), engine.parts(id)
            wanted = [e for e in eps if e["id"] == want.item]
            choices = [c for c in (await engine.look(series, eps, wanted, whole=False, by_hand=True))[0] if [e["id"] for e in c.episodes] == [want.item]]
        rows = []
        for r in (c.row for c in choices):
            known = hints.read(r)
            has = {x for x in languages if x in known["listed"] + known["named"]}
            if has and 0 < (r["size"] or 0) <= most and not r.get("locked") and not (r["protocol"] == "torrent" and r.get("seeds") == 0) and not choose.BURNED_IN.search(r["title"]) and not engine.blocked(r):
                rows.append((-len(has), not has <= {*known["listed"]}, r["size"], r))
        return [r for *_, r in sorted(rows, key=lambda x: x[:3])]

    async def start(self, want, title: int, row: dict, automatic: bool, more: bool) -> None:
        job, now = await want.engine.download(row), time.time()
        self.store.run("INSERT INTO subtitle_loans (kind,item,title,label,release,protocol,job,size,created,moved,automatic,more) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", want.kind, want.item, title, want.label, row["title"], row["protocol"], job, row["size"], now, now, int(automatic), int(more))
        record(self.store, "grab", want.kind, want.label, size=row["size"], source=row.get("source"), protocol=row["protocol"], release=row["title"], why="subtitles")
        note("subtitles: another release for its subtitles", video=want.label, release=row["title"], source=row.get("source"), size=row["size"], protocol=row["protocol"])

    async def follow(self, ended) -> None:
        """Looks how the downloads go. Calls ended with each one that is ready or failed, and why it failed."""
        for kind in ("series", "film"):
            loans = self.store.all("SELECT * FROM subtitle_loans WHERE kind=?", kind)
            for protocol, client, path in (("usenet", self.engine(kind).usenet, "/jobs"), ("torrent", self.engine(kind).vpn, "/torrents")) if loans else ():
                mine = [r for r in loans if r["protocol"] == protocol]
                if not mine:
                    continue
                asked = time.time()
                try:
                    jobs = {j.get("id") or j["hash"]: j for j in await client.ask("GET", path)}
                except ConnectorError:
                    continue                # the VPN is off, for example
                for r in mine:
                    if r["created"] < asked:
                        self._one(r, jobs.get(r["job"]), ended)

    def _one(self, r: dict, j: dict | None, ended) -> None:
        if r["state"] == "ready":           # the search had to wait, or the app stopped
            ended(r, "")
        elif r["state"] == "sharing":
            if not j or j["state"] == "done" or time.time() - r["moved"] > self.store.get("series_share_days", SHARE_DAYS) * 86400:
                self.give_back(r)
        elif not j:
            ended(r, "You removed the download.")
        elif j["state"] in ("failed", "error"):
            ended(r, j.get("message") or j.get("error") or "The download failed.")
        elif source := self.engine(r["kind"]).landed(r["protocol"], j):
            self.store.run("UPDATE subtitle_loans SET state='ready', source=?, moved=? WHERE id=?", str(source), time.time(), r["id"])
            ended(r | {"source": str(source)}, "")
        else:
            # time in which nobody looked doesn't count as standing still
            unseen = time.monotonic() - self.watched.get(r["id"], -1e9) > 300
            self.watched[r["id"]] = time.monotonic()
            if unseen or (j.get("done") or 0) > r["done"] or j["state"] in ("queued", "paused", "waiting", "checking"):
                self.store.run("UPDATE subtitle_loans SET done=?, size=?, moved=? WHERE id=?", j.get("done") or 0, j.get("size") or r["size"], time.time(), r["id"])
            elif r["protocol"] == "torrent" and time.time() - r["moved"] > (hours := self.store.get("series_stalled", STALLED)) * 3600:
                ended(r, f"Nothing came in for {hours} hour{'s' if hours != 1 else ''}.")

    def give_back(self, r: dict, share: bool = False) -> None:
        """Its files go, but a torrent that was complete is shared first."""
        if share and r["protocol"] == "torrent":
            self.store.run("UPDATE subtitle_loans SET state='sharing', moved=? WHERE id=?", time.time(), r["id"])
            return
        self.engine(r["kind"]).discard(r)
        self.store.run("DELETE FROM subtitle_loans WHERE id=?", r["id"])
        note("subtitles: other release cleaned up", release=r["release"])

    @staticmethod
    def read(source: Path, release: str, languages: list[str]) -> dict[str, list[tuple[bool, lines.Said]]]:
        """For each of these languages the full subtitles with text in a download, those for the hard of hearing last."""
        out: dict[str, list[tuple[bool, lines.Said]]] = {x: [] for x in languages}
        found = files.videos(source)
        if not found:
            return out
        video = max(found, key=lambda p: p.stat().st_size)
        wanted = lambda t: t["language"].split("-")[0] in out and not t["forced"] and not t["image"]
        inside = {n: t for n, t in lines.in_video(video) if wanted(t)}
        if inside:
            try:
                for n, said in lines.of_video(video, set(inside)).items():
                    out[inside[n]["language"].split("-")[0]].append((inside[n]["hi"], said))
            except tracks.Unreadable:
                pass
        apart = [(t["language"].split("-")[0], t["hi"], video.parent / t["file"]) for t in tracks.separate(video) if wanted(t)]
        for p, tag in subs.from_folders(source, found, {video: []}, release).get(video, []):
            said = tag.split(".")
            if said[0].split("-")[0] in out and "forced" not in said:
                apart.append((said[0].split("-")[0], "sdh" in said, p))
        for language, hi, p in apart:
            if p.suffix.lower() in lines.WITH_TEXT:
                try:
                    out[language].append((hi, lines.of_file(p)))
                except (tracks.Unreadable, OSError):
                    pass
        return {x: sorted(y, key=lambda z: z[0]) for x, y in out.items()}

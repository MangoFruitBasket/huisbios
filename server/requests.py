"""Requests from friends: rules, approval and progress."""
from __future__ import annotations

import sqlite3
import time

from .connectors import ConnectorError
from .hub import Hub
from .store import Store

WEEK = 7 * 86400


class RequestError(Exception):
    """code is translated by the friends app; the text is for the owner's interface."""

    def __init__(self, code: str, text: str):
        super().__init__(text)
        self.code = code


class Requests:
    def __init__(self, store: Store, hub: Hub):
        self.store, self.hub = store, hub
        self.push = None        # sends the notifications, set at the start

    async def fill_airing(self) -> None:
        """Once after a start: requests from before it was kept whether a series has ended. What can't be found now is tried again after the next start."""
        for r in self.store.all("SELECT DISTINCT ref FROM requests WHERE kind='series' AND airing IS NULL"):
            try:
                title = next((t for t in await self.hub.library("series").lookup(r["ref"]) if t.ref == r["ref"]), None)
            except ConnectorError:
                continue
            if title and title.airing:
                self.store.run("UPDATE requests SET airing=? WHERE ref=? AND airing IS NULL", title.airing, r["ref"])

    def used(self, user_id: int) -> int:
        return self.store.one("SELECT COUNT(*) n FROM request_people p JOIN requests r ON r.id=p.request_id "
                              "WHERE p.user_id=? AND p.created>? AND r.status!='declined'",
                              user_id, time.time() - WEEK)["n"]

    async def create(self, user: dict, kind: str, ref: str, scope: str) -> dict:
        have = {t.ref: t for t in await self.hub.titles(kind)}
        known = have.get(ref)
        if ref in await self.hub.outside(kind):
            raise RequestError("already_there", f"This title is already in {self.hub.connected(kind).label}.")
        # asking again for something that is still missing gives it a new chance
        waiting = known and known.state == "wanted" and known.id not in await self.hub.busy(kind)
        if known and known.state != "partial" and not waiting:
            raise RequestError("already_there", "This title is already in the library.")
        if known:
            scope, title = "all", known
        else:
            title = next((t for t in await self.hub.library(kind).lookup(ref) if t.ref == ref), None)
            if not title:
                raise RequestError("not_found", "This title can't be found.")
        if kind == "film":
            scope = "all"
        try:
            with self.store.transaction():
                mine = self.store.one("SELECT 1 FROM requests r JOIN request_people p ON p.request_id=r.id WHERE "
                                      "r.ref=? AND p.user_id=? AND r.status IN ('pending','working')", ref, user["id"])
                if mine:
                    raise RequestError("already_asked", "You already asked for this.")
                if user["weekly_limit"] and self.used(user["id"]) >= user["weekly_limit"]:
                    raise RequestError("limit", "Weekly limit reached.")
                now = time.time()
                row = self.store.one("SELECT id FROM requests WHERE ref=? AND status IN ('pending','working')", ref)
                if row:
                    rid = row["id"]
                    # two people, two different wishes: ask for everything
                    self.store.run("UPDATE requests SET scope='all' WHERE id=? AND scope!=? AND status='pending'",
                                   rid, scope)
                else:
                    rid = self.store.run(
                        "INSERT INTO requests (kind,ref,title,year,poster,overview,scope,created,airing) VALUES (?,?,?,?,?,?,?,?,?)",
                        kind, ref, title.title, title.year, title.poster, title.overview, scope, now, title.airing).lastrowid
                self.store.run("INSERT INTO request_people VALUES (?,?,?)", rid, user["id"], now)
        except sqlite3.IntegrityError:
            raise RequestError("already_asked", "You already asked for this.") from None
        if user["auto_approve"]:
            try:
                await self.approve(rid, by=user["id"])
            except (ConnectorError, RequestError):
                pass          # stays in line for the owner
        if self.push:
            self.push.asked(rid, user)
        return self.store.one("SELECT * FROM requests WHERE id=?", rid)

    async def approve(self, rid: int, scope: str | None = None, profile: int | None = None,
                      folder: str | None = None, by: int | None = None) -> None:
        # claims the request first, so a double tap can't add it twice
        if not self.store.run("UPDATE requests SET status='working' WHERE id=? AND status='pending'", rid).rowcount:
            raise RequestError("decided", "This request was already handled.")
        r = self.store.one("SELECT * FROM requests WHERE id=?", rid)
        done = False
        try:
            library = self.hub.library(r["kind"])
            self.hub.forget(r["kind"])
            known = next((t for t in await self.hub.titles(r["kind"]) if t.ref == r["ref"]), None)
            if known:
                await library.want_all(known.id)
            else:
                await self.hub.add(r["kind"], r["ref"], scope or r["scope"], profile, folder)
            done = True
        finally:
            self.hub.forget(r["kind"])
            if done:
                self.store.run("UPDATE requests SET status='approved', decided=? WHERE id=?", time.time(), rid)
                if self.push:
                    self.push.accepted(rid, by)
            else:
                self.store.run("UPDATE requests SET status='pending' WHERE id=?", rid)

    def decline(self, rid: int, reason: str) -> None:
        if not self.store.run("UPDATE requests SET status='declined', reason=?, decided=? WHERE id=? AND "
                              "status='pending'", reason, time.time(), rid).rowcount:
            raise RequestError("decided", "This request was already handled.")
        if self.push:
            self.push.declined(rid, reason)

    def withdraw(self, rid: int, user_id: int) -> None:
        with self.store.transaction():
            if not self.store.one("SELECT 1 FROM requests r JOIN request_people p ON p.request_id=r.id "
                                  "WHERE r.id=? AND p.user_id=? AND r.status='pending'", rid, user_id):
                raise RequestError("decided", "This request was already handled.")
            self.store.run("DELETE FROM request_people WHERE request_id=? AND user_id=?", rid, user_id)
            self.store.run("DELETE FROM requests WHERE id=? AND NOT EXISTS "
                           "(SELECT 1 FROM request_people WHERE request_id=?)", rid, rid)

    async def watched(self, rid: int, user_id: int, done: bool) -> None:
        """Someone says they are finished with what they asked for, or takes that back."""
        r = self.store.one("SELECT r.ref, r.kind FROM requests r JOIN request_people p ON p.request_id=r.id "
                           "WHERE r.id=? AND p.user_id=? AND r.status='approved'", rid, user_id)
        if not r:
            raise RequestError("decided", "This request was already handled.")
        have = None
        if done and r["kind"] == "series":
            try:            # how many episodes there were: with more, there is something left to watch again
                t = next((t for t in await self.hub.titles(r["kind"]) if t.ref == r["ref"]), None)
                t = t or (await self.hub.outside(r["kind"])).get(r["ref"])
                have = t and t.have
            except ConnectorError:
                pass
        with self.store.transaction():
            # the same title can have been asked for twice, for example the rest of a series
            for x in self.store.all("SELECT r.id FROM requests r JOIN request_people p ON p.request_id=r.id "
                                    "WHERE r.ref=? AND p.user_id=? AND r.status='approved'", r["ref"], user_id):
                self.store.run("DELETE FROM watched WHERE request_id=? AND user_id=?", x["id"], user_id)
                if done:
                    self.store.run("INSERT INTO watched VALUES (?,?,?,?)", x["id"], user_id, time.time(), have)

    async def done_titles(self) -> list[dict]:
        """What someone said they are finished with and you haven't decided about yet, newest first."""
        if not self.store.one("SELECT 1 FROM watched"):
            return []
        titles = {}
        for r in await self.listing(watched=True):
            if r["status"] == "declined" or r["progress"] == "removed":
                continue
            # one line per title, also when it was asked for twice
            x = titles.setdefault(r["ref"], {k: r[k] for k in ("id", "kind", "ref", "title", "year", "poster", "overview",
                                                                "scope", "status", "progress")} | {"done": {}, "busy": set()})
            for f in r["finished"]:
                x["done"][f["name"]] = max(f["at"], x["done"].get(f["name"], 0))
            x["busy"].update(r["watching"])
        decided = {d["ref"]: d["at"] for d in self.store.all("SELECT * FROM decided")}
        found = []
        for x in titles.values():
            # whoever still has something open for this title isn't finished with it
            done = [{"name": n, "at": at} for n, at in x["done"].items() if n not in x["busy"]]
            if done and max(d["at"] for d in done) > decided.get(x["ref"], 0):
                found.append(x | {"done": done, "busy": sorted(x["busy"])})
        return sorted(found, key=lambda x: max(d["at"] for d in x["done"]), reverse=True)

    def decide(self, ref: str) -> None:
        """You chose to keep or remove it: it leaves the list, until someone says it again."""
        self.store.run("INSERT OR REPLACE INTO decided VALUES (?,?)", ref, time.time())

    async def mine(self, user_id: int) -> list[dict]:
        """A friend's own list. What was deleted and then asked for again shows once, as the newer request."""
        seen, out = set(), []
        for r in await self.listing(user_id):          # the newest first
            if r["progress"] != "removed" or r["ref"] not in seen:
                out.append(r)
            seen.add(r["ref"])
        return out

    async def listing(self, user_id: int | None = None, watched: bool = False) -> list[dict]:
        """watched: all requests for the titles that someone said something about, however old."""
        where = "WHERE id IN (SELECT request_id FROM request_people WHERE user_id=?)" if user_id else ""
        if watched:
            where = "WHERE ref IN (SELECT r.ref FROM requests r JOIN watched w ON w.request_id=r.id)"
        rows = self.store.all(f"SELECT * FROM requests {where} ORDER BY created DESC LIMIT {-1 if watched else 200}",
                              *([user_id] if user_id else []))
        known, busy, outside = {}, {}, {}
        for kind in {r["kind"] for r in rows if r["status"] == "approved"}:
            try:
                known[kind] = {t.ref: t for t in await self.hub.titles(kind)}
                busy[kind] = await self.hub.busy(kind)
                outside[kind] = await self.hub.outside(kind)
            except ConnectorError:
                pass
        marks = {(m["request_id"], m["user_id"]): m for m in self.store.all("SELECT * FROM watched")}
        for r in rows:
            r["progress"] = r["status"] if r["status"] != "working" else "pending"
            have = None             # episodes there are now, when that is known
            if r["status"] == "approved" and r["kind"] in known:
                t = known[r["kind"]].get(r["ref"])
                there = t or outside.get(r["kind"], {}).get(r["ref"])
                if there and r["kind"] == "series":
                    have = there.have
                r["poster"] = t and t.poster or r["poster"]
                r["airing"] = there and there.airing or r["airing"]
                if not t:           # what was asked for before Thuisbios took over can still be in the other app
                    there = outside.get(r["kind"], {}).get(r["ref"])
                    r["progress"] = there and there.state or "removed"
                elif t.id in busy[r["kind"]]:
                    r["progress"] = "downloading"
                elif t.state == "partial" and t.have >= t.total and r["scope"] != "all":
                    r["progress"] = "available"     # every season that was asked for is there
                else:
                    r["progress"] = t.state
            if user_id:
                r["done"] = finished(marks.get((r["id"], user_id)), have)
            else:
                people = self.store.all("SELECT u.id, u.name FROM request_people p JOIN users u ON u.id=p.user_id "
                                        "WHERE p.request_id=? ORDER BY p.created", r["id"])
                r["people"] = [p["name"] for p in people]
                at = {p["name"]: finished(marks.get((r["id"], p["id"])), have) for p in people}
                r["finished"] = [{"name": n, "at": when} for n, when in at.items() if when]
                r["watching"] = [n for n, when in at.items() if not when]
        return rows


def finished(mark: dict | None, have: int | None) -> float | None:
    """When someone said they were finished, if that still counts: not once new episodes have come in."""
    if not mark:
        return None
    return None if have is not None and mark["have"] is not None and have > mark["have"] else mark["done"]

"""One list of everything that needs you: what stands still, what waits for your answer and what went wrong.

A line appears once a problem has lasted a while, and goes by itself when it is solved. Lines are kept in the database,
so a restart doesn't start the waiting time again. Requests are not kept: the page reads them as they are.
"""
from __future__ import annotations

import asyncio
import json
import os
import time

from .connectors import ConnectorError
from .diary import note

EVERY = 60              # seconds between two rounds
APPS = 300              # the connected apps are asked less often
SETTLE = 60             # after a start the VPN and the downloaders need a moment, and that is no problem yet
DAY = 86400
# seconds a problem has to last before it shows
AFTER = {"disk": 600, "write": 600, "folder": 600, "setup": 600, "vpn": 900, "usenet": 1800, "provider": 1800,
         "filed": 3600, "app": 900, "warning": 0, "doubles": 0}
# what makes downloading or filing stand still → what the phone hears about it. Everything else needs you, but can wait.
URGENT = {"disk": "disk", "write": "disk", "folder": "folder", "vpn": "vpn", "usenet": "usenet"}
FULL = "The disk is full."
GROUPED = 3             # more warnings than this are one line


def line(key: str, what: str, parts: list[str] | None = None, **facts) -> dict:
    """parts: what the problem consists of now. A line you hid comes back when there is something new in it."""
    return {"key": key, "what": what, "facts": facts, "parts": parts or []}


class Inbox:
    def __init__(self, store, hub, vpn, usenet, push):
        self.store, self.hub, self.vpn, self.usenet, self.push = store, hub, vpn, usenet, push
        # what is on this computer, and so is looked at in every round and when the page is opened
        self.sources = {"usenet": self.look_usenet, "vpn": self.look_vpn, "folder": self.look_folders,
                        "filed": self.look_unfiled, "warning": self.look_warnings, "doubles": self.look_doubles}
        self.lock = asyncio.Lock()
        self.wake = asyncio.Event()
        self.started = time.monotonic()
        self.apps_due = 0.0
        store.run("CREATE TABLE IF NOT EXISTS notices (key TEXT PRIMARY KEY, source TEXT NOT NULL, what TEXT NOT NULL, data TEXT NOT NULL, "
                  "since REAL NOT NULL, shown REAL NOT NULL DEFAULT 0, hidden TEXT NOT NULL DEFAULT '', pushed REAL NOT NULL DEFAULT 0)")

    # ---- the sources: each gives what is wrong now, or None when it didn't look this time
    async def look_usenet(self) -> list[dict]:
        if not self.usenet.servers():
            return []
        status, jobs = await self.usenet.ask("GET", "/status"), await self.usenet.ask("GET", "/jobs")
        out = []
        if status["problem"]:
            what = "disk" if status["problem"] == FULL else "write"
            out.append(line(f"usenet:{what}", what, problem=status["problem"]))
        # a provider's problem is only cleared by a new connection, so it only counts while something waits for one
        if status["paused"] or not any(j["state"] in ("queued", "checking", "downloading") for j in jobs):
            return out
        broken = [s for s in status["servers"] if s["problem"]]
        if broken and len(broken) == len(status["servers"]):
            out.append(line("usenet:all", "usenet", problems=sorted({s["problem"] for s in broken})))
        else:
            out += [line(f"usenet:provider:{s['host']}", "provider", [s["problem"]], host=s["host"], problem=s["problem"]) for s in broken]
        return out

    async def look_vpn(self) -> list[dict]:
        # it switches between waiting and connecting, so only "on" is solved
        if self.vpn.mode != "on" or not self.vpn.config().get("on") or self.vpn.state == "on":
            return []
        return [line("vpn", "vpn", message=self.vpn.message)]

    async def look_folders(self) -> list[dict]:
        out = []
        for engine in self.hub.engines():
            if not self.hub.built_in(engine.kind):
                continue
            try:
                await engine.check()
            except ConnectorError as e:
                there = engine.root.is_dir() and os.access(engine.root, os.X_OK | os.W_OK)
                # with the folder in order it is something else, such as the TMDB key: nothing stands still for that
                what = "setup" if there else "folder"
                out.append(line(f"folder:{engine.kind}:{what}", what, [str(e)], kind=engine.kind, problem=str(e)))
        return out

    async def look_unfiled(self) -> list[dict]:
        out = []
        for kind, grabs, titles, column in (("series", "grabs", "series", "series_id"), ("film", "film_grabs", "films", "film_id")):
            if not self.hub.built_in(kind):
                continue
            # a retry puts it back to downloading for a moment, with the problem still there: the line stays then
            for g in self.store.all(f"SELECT g.id, g.release, g.problem, g.state, t.id title_id, t.title FROM {grabs} g JOIN {titles} t "
                                    f"ON t.id=g.{column} WHERE g.problem!='' AND g.state IN ('attention','downloading','importing')"):
                out.append(line(f"filed:{kind}:{g['id']}", "filed", [g["problem"]], kind=kind, id=g["id"], title_id=g["title_id"],
                                title=g["title"], release=g["release"], problem=g["problem"]))
        return out

    async def look_warnings(self) -> list[dict]:
        out = []
        for kind, table in (("series", "series"), ("film", "films")):
            if not self.hub.built_in(kind):
                continue
            out += [line(f"warning:{kind}:{t['id']}", "warning", [t["warning"]], kind=kind, title_id=t["id"], title=t["title"], problem=t["warning"])
                    for t in self.store.all(f"SELECT id, title, warning FROM {table} WHERE warning!='' ORDER BY title")]
        return out

    async def look_apps(self) -> list[dict]:
        rows = await self.hub.health()          # leaves out an app that is off and that you don't want to hear about
        self.apps_due = time.monotonic() + APPS
        out = []
        for r in rows:
            if r.get("built_in"):               # its folder, warnings and downloads have lines of their own
                continue
            if not r["ok"]:
                out.append(line(f"app:{r['role']}:{r['name']}", "app", ["away"], role=r["role"], name=r["name"], problem=r["error"]))
            elif r["data"]["warnings"]:
                out.append(line(f"app:{r['role']}:{r['name']}", "app", r["data"]["warnings"], role=r["role"], name=r["name"],
                                warnings=r["data"]["warnings"]))
        return out

    async def look_doubles(self) -> list[dict]:
        found = self.hub.own_series.doubles() if self.hub.built_in("series") else []
        return [line("doubles", "doubles", [x["path"] for x in found], n=len(found))] if found else []

    # ---- keeping the list
    def settling(self) -> bool:
        return time.monotonic() - self.started < SETTLE

    async def ask(self, source: str, ask) -> None:
        """A source that fails keeps the lines it had."""
        try:
            self.file(source, await ask())
        except ConnectorError:
            pass
        except Exception as e:
            note.failed(f"inbox: {source}", e)

    async def look(self) -> None:
        """One round of what is on this computer."""
        if self.settling():
            return
        async with self.lock:
            for source, ask in self.sources.items():
                await self.ask(source, ask)
            self.alert()

    async def look_outside(self) -> None:
        """The connected apps. Apart from the rest, because one that is off can take a while to say nothing."""
        if self.settling() or time.monotonic() < self.apps_due:
            return
        self.apps_due = time.monotonic() + APPS
        await self.ask("app", self.look_apps)
        self.alert()

    def file(self, source: str, found: list[dict]) -> None:
        now = time.time()
        rows = {r["key"]: r for r in self.store.all("SELECT * FROM notices WHERE source=?", source)}
        for x in found:
            data = json.dumps({"facts": x["facts"], "parts": x["parts"]})
            row = rows.pop(x["key"], None)
            if not row:
                self.store.run("INSERT OR REPLACE INTO notices (key,source,what,data,since) VALUES (?,?,?,?,?)", x["key"], source, x["what"], data, now)
                row = {"since": now, "shown": 0, "hidden": ""}
            else:
                self.store.run("UPDATE notices SET data=? WHERE key=?", data, x["key"])
                if row["hidden"] and set(x["parts"]) - set(json.loads(row["hidden"])):
                    self.store.run("UPDATE notices SET hidden='' WHERE key=?", x["key"])
                    note("inbox: back, because it changed", key=x["key"])
            if not row["shown"] and now - row["since"] >= AFTER[x["what"]]:
                self.store.run("UPDATE notices SET shown=? WHERE key=?", now, x["key"])
                note("inbox: new line", key=x["key"], facts=json.dumps(x["facts"])[:600])
        for key, row in rows.items():
            self.store.run("DELETE FROM notices WHERE key=?", key)
            if row["shown"]:
                note("inbox: solved", key=key, after=f"{now - row['since']:.0f}s")

    def alert(self) -> None:
        """An urgent line also goes to your own phone: once per problem, and at most once a day for the same kind."""
        if not self.store.get("alerts", True):
            return
        now, sent = time.time(), self.store.get("inbox_alerted", {})
        for row in self.store.all("SELECT key, what FROM notices WHERE shown>0 AND pushed=0 ORDER BY since"):
            code = URGENT.get(row["what"])
            if not code or now - sent.get(code, 0) < DAY:
                continue
            if not self.push.alert(code):
                continue            # no phone to send it to yet: tried again the next round
            sent[code] = now
            self.store.put("inbox_alerted", sent)
            self.store.run("UPDATE notices SET pushed=? WHERE key=?", now, row["key"])
            note("inbox: sent to the phone", key=row["key"])

    def again(self) -> None:
        """Something changed in the settings of the connected apps: look now."""
        self.apps_due = 0.0
        self.wake.set()

    async def keep(self) -> None:
        await asyncio.sleep(SETTLE)
        while True:
            try:
                await self.look()
                await self.look_outside()
            except Exception as e:
                note.failed("inbox", e)
            try:
                await asyncio.wait_for(self.wake.wait(), EVERY)
            except TimeoutError:
                pass
            self.wake.clear()

    # ---- for the page
    def lines(self) -> list[dict]:
        """What shows now, urgent first, then the oldest first."""
        out = []
        for r in self.store.all("SELECT * FROM notices WHERE shown>0 AND hidden='' ORDER BY since, key"):
            urgent = r["what"] in URGENT
            out.append(json.loads(r["data"])["facts"] | {"key": r["key"], "what": r["what"], "group": "urgent" if urgent else "needs",
                                                         "since": r["since"]})
        return sorted(out, key=lambda x: x["group"] != "urgent")

    def count(self) -> dict:
        """How many lines the page shows, requests not included."""
        lines = self.lines()
        warnings = sum(x["what"] == "warning" for x in lines)
        return {"n": len(lines) - (warnings - 1 if warnings > GROUPED else 0), "urgent": any(x["group"] == "urgent" for x in lines)}

    def hide(self, keys: list[str]) -> None:
        """Until something new comes into it. Urgent lines can't be hidden."""
        for key in keys:
            r = self.store.one("SELECT what, data FROM notices WHERE key=? AND shown>0", key)
            if r and r["what"] not in URGENT:
                self.store.run("UPDATE notices SET hidden=? WHERE key=?", json.dumps(json.loads(r["data"])["parts"]), key)
                note("inbox: hidden", key=key)

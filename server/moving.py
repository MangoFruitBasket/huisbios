"""Moves titles one by one between the app of your own and Thuisbios.

Only one of the two may look for a title. So Thuisbios takes it in without following it, checks that it
fits, turns monitoring off in the other app, and only then follows it itself. Nothing is deleted there or on disk.
"""
from __future__ import annotations

from .connectors.base import ConnectorError
from .diary import note


class Mover:
    def __init__(self, engine, app, table: str, key: str):
        self.engine, self.app, self.table, self.key = engine, app, table, key         # app() is the connector, while that is connected
        self.store, self.kind = engine.store, engine.kind
        self.job: dict | None = None
        self.mending = False
        self.changed = lambda: None             # called when the library is different

    @property
    def moved(self) -> dict[str, dict]:
        """What was moved, and whether the other app followed it: that is what it gets back."""
        return self.store.get(f"{self.kind}_moved", {})

    @property
    def busy(self) -> bool:
        return bool(self.job and not self.job["ended"])

    def mine(self, ref: str) -> dict | None:
        return self.store.one(f"SELECT id, title FROM {self.table} WHERE {self.key}=?", int(ref.split(":")[1]))

    def here(self) -> list[dict]:
        """Moved, and still in the library."""
        rows = [{"ref": ref, "title": own["title"]} for ref in self.moved if (own := self.mine(ref))]
        return sorted(rows, key=lambda x: x["title"].casefold())

    def may_leave(self) -> None:
        """Going back to the other app as a whole would leave these with nobody."""
        if self.busy:
            raise ConnectorError("Titles are still being moved. Wait until that is done.")
        if (app := self.app()) and (n := len(self.here())):
            raise ConnectorError(f"First move back what you moved from {app.label}: {n}. Otherwise nothing looks for those any more.")

    async def listed(self) -> list[dict]:
        """What only the other app has."""
        app = self.connected()
        found, moved = await app.titles(), self.moved
        busy = await app.busy_with()
        rows = [{"ref": t.ref, "title": t.title, "year": t.year, "poster": t.poster, "have": t.have, "total": t.total, "size": t.size, "state": t.state,
                 "followed": moved.get(t.ref, {}).get("on", t.monitored), "busy": t.id in busy} for t in found if not self.mine(t.ref)]
        return sorted(rows, key=lambda x: x["title"].casefold())

    def connected(self):
        if not (app := self.app()):
            raise ConnectorError(f"{'Sonarr' if self.kind == 'series' else 'Radarr'} is not connected yet.")
        return app

    async def start(self, refs: list[str], back: bool = False) -> None:
        app = self.connected()
        if self.engine.mode != "on":
            raise ConnectorError("Switch to Thuisbios first.")
        if self.busy or self.engine.copying and not self.engine.copying["ended"]:
            raise ConnectorError("Titles are still being moved. Wait until that is done.")
        if self.store.get(f"{self.kind}_moving"):
            raise ConnectorError(f"The last move was cut off, and Thuisbios is still putting that right with {app.label}. Try again in a minute.")
        await self.engine.check()
        self.job = {"back": back, "total": len(refs), "at": 0, "title": "", "done": [], "left": [], "ended": False}
        self.engine.later(self._work(app, list(dict.fromkeys(refs)), back, self.job))

    async def _work(self, app, refs: list[str], back: bool, job: dict) -> None:
        try:
            theirs = {f"{app.prefix}:{x.get(app.prefix + 'Id')}": x for x in await app.get(app.path)}
            tools = {} if back else await self.engine.before_moving(app)
            for ref in refs:
                x, own = theirs.get(ref), self.mine(ref)
                job["at"] += 1
                job["title"] = title = (x or own or {}).get("title", ref)
                try:
                    if not x:
                        raise ConnectorError(f"It is no longer in {app.label}.")
                    remark = await (self._back(app, ref, x, own) if back else self._over(app, ref, x, own, tools))
                    job["done"].append({"title": title, "why": remark})
                    self.engine.note(title, f"Moved back to {app.label}" if back else f"Moved from {app.label} to Thuisbios", remark)
                except Exception as e:
                    if not isinstance(e, ConnectorError):
                        note.failed(f"moving {self.kind}, unexpected", e)
                    why = str(e) if isinstance(e, ConnectorError) else "Something went wrong."
                    job["left"].append({"title": title, "why": why})
                    self.engine.note(title, "Not moved", why)
                    if self.store.get(f"{self.kind}_moving"):           # couldn't be put right: that comes first
                        job["left"][-1]["why"] += f" Thuisbios puts this right as soon as {app.label} answers. The rest wasn't moved."
                        break
                finally:
                    self.changed()
        except ConnectorError as e:
            job["left"].append({"title": app.label, "why": str(e)})
            raise
        finally:
            job["ended"] = True

    async def _over(self, app, ref: str, x: dict, own: dict | None, tools: dict) -> str:
        if own:
            raise ConnectorError("It is in Thuisbios already.")
        if x["id"] in await app.busy_with():
            raise ConnectorError(f"{app.label} is still busy with a download of it. Try again when that is done.")
        on = bool(self.moved.get(ref, {}).get("on", x.get("monitored")))
        # written down first, so that a restart halfway can't leave it with both or with nobody
        self.store.put(f"{self.kind}_moving", {"ref": ref, "id": x["id"], "on": bool(x.get("monitored")), "back": False})
        try:
            id, remark = await self.engine.take_in(app, x, tools)
            await app.watch(x["id"], False)
            if x["id"] in await app.busy_with():            # it started one in the meantime
                raise ConnectorError(f"{app.label} is still busy with a download of it. Try again when that is done.")
            with self.store.transaction():
                self.store.run(f"UPDATE {self.table} SET monitored=? WHERE id=?", int(on), id)
                self.store.put(f"{self.kind}_moved", self.moved | {ref: {"id": x["id"], "on": on}})
                self._settled()
            return remark
        except Exception:
            await self._undo(app)
            raise

    async def _back(self, app, ref: str, x: dict, own: dict | None) -> str:
        if ref not in self.moved or not own:
            raise ConnectorError(f"It didn't come from {app.label}.")
        if self.engine.working_on(own["id"]):
            raise ConnectorError("Thuisbios is still busy with a download of it. Try again when that is done.")
        self.store.put(f"{self.kind}_moving", {"ref": ref, "id": x["id"], "on": self.moved[ref]["on"], "back": True, "was": self.store.one(f"SELECT monitored FROM {self.table} WHERE id=?", own["id"])["monitored"]})
        await self._give_back(app)
        return ""

    async def _give_back(self, app) -> None:
        r = self.store.get(f"{self.kind}_moving")
        own = self.mine(r["ref"])
        if own:             # nothing new may start here while the other one takes over
            self.store.run(f"UPDATE {self.table} SET monitored=0 WHERE id=?", own["id"])
        try:
            await app.rescan(r["id"])               # so that it knows what Thuisbios added
            await app.watch(r["id"], r["on"])
        except ConnectorError:
            # when the other app didn't take it, it stays here; when it may have, that is found out later
            if await self._follows(app, r["id"]) is False:
                if own:
                    self.store.run(f"UPDATE {self.table} SET monitored=? WHERE id=?", r["was"], own["id"])
                self._settled()
            raise
        if own:
            await self.engine.remove(own["id"], False)
        self.store.put(f"{self.kind}_moved", {k: v for k, v in self.moved.items() if k != r["ref"]})
        self._settled()

    @staticmethod
    async def _follows(app, id: int) -> bool | None:
        """False as well when it isn't there any more, and nothing when it doesn't answer."""
        try:
            return any(x["id"] == id and x.get("monitored") for x in await app.get(app.path))
        except ConnectorError:
            return None

    @staticmethod
    async def _there(app, id: int) -> bool:
        try:
            return any(x["id"] == id for x in await app.get(app.path))
        except ConnectorError:
            return True

    async def _undo(self, app) -> None:
        """A move that didn't work out: the other app keeps it, as it was."""
        r = self.store.get(f"{self.kind}_moving")
        self.store.run(f"DELETE FROM {self.table} WHERE {self.key}=?", int(r["ref"].split(":")[1]))
        try:
            await app.watch(r["id"], r["on"])
        except ConnectorError as e:
            if await self._follows(app, r["id"]) is not False or await self._there(app, r["id"]):
                note(f"moving {self.kind}: not put right yet", ref=r["ref"], error=str(e))
                return
        self._settled()

    def _settled(self) -> None:
        self.store.run("DELETE FROM settings WHERE key=?", f"{self.kind}_moving")

    async def recover(self) -> None:
        """After a restart halfway, or when the other app stopped answering."""
        r, app = self.store.get(f"{self.kind}_moving"), self.app()
        if not r or self.busy or self.mending:
            return
        self.mending = True
        try:
            await self._mend(r, app)
        except ConnectorError as e:             # tried again in half a minute
            note(f"moving {self.kind}: not put right yet", ref=r["ref"], error=str(e))
        finally:
            self.mending = False

    async def _mend(self, r: dict, app) -> None:
        if not app:                 # disconnected for good
            if not r["back"]:
                self.store.run(f"DELETE FROM {self.table} WHERE {self.key}=?", int(r["ref"].split(":")[1]))
            self._settled()
        elif r["back"]:
            await self._give_back(app)
        else:
            await self._undo(app)
        if not self.store.get(f"{self.kind}_moving"):
            note(f"moving {self.kind}: put right", ref=r["ref"], back=r["back"])
            self.changed()

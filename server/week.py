"""A secret link that shows what comes out in the next seven days, for something that reads it by itself, such as a morning report.

It is on the port of the friends app and gives titles, episodes and dates, and nothing else.
"""
from __future__ import annotations

import secrets
import string
import time
from datetime import datetime
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Request

from .diary import note
from .hub import Hub
from .push import private
from .store import Store
from .web import Limiter

DAYS = 7                            # after today
CODE = "week_secret"                # what is kept under a name with secret in it never gets into the log, see secrets_of
LETTERS = string.ascii_letters + string.digits


class WeekLink:
    def __init__(self, store: Store, hub: Hub):
        self.store, self.hub = store, hub
        self.wrong = Limiter(30, 900)
        if not store.get(CODE):
            self.renew()

    def renew(self) -> None:
        self.store.put(CODE, "".join(secrets.choice(LETTERS) for _ in range(40)))
        self.store.put("week_used", None)

    @property
    def on(self) -> bool:
        return self.store.get("week_on", True)

    def about(self) -> dict:
        """For Settings. The link is only there when it can work from outside; otherwise problem says why not."""
        url = self.store.get("friends_url", "")
        problem = "address" if not url else "https" if urlsplit(url).scheme != "https" else "home" if private(url) else None
        return {"on": self.on, "problem": problem, "link": None if problem else f"{url}/week/{self.store.get(CODE)}", "used": self.store.get("week_used")}

    async def read(self) -> dict:
        found = await self.hub.cached("week", 60, lambda: self.hub.ahead(DAYS))
        days: dict[str, list] = {}
        for i in found["items"]:
            if i["kind"] == "film":     # a day and no time
                days.setdefault(i["date"][:10], []).append({"kind": "film", "title": i["title"], "release": i["detail"]})
            else:
                at = datetime.fromisoformat(i["date"]).astimezone()
                days.setdefault(at.date().isoformat(), []).append({"kind": "series", "title": i["title"], "episode": i["detail"], "time": f"{at:%H:%M}"})
        # without the reason: that can hold an address in your home
        return {"today": found["first"], "until": found["last"], "complete": not found["errors"],
                "days": [{"date": d, "weekday": f"{datetime.fromisoformat(d):%A}", "items": items} for d, items in sorted(days.items())]}

    def route(self, app: FastAPI) -> None:
        @app.get("/week/{code}")
        async def week(code: str, request: Request):
            # The right code is looked at first, so that someone who keeps guessing can't shut out your own link.
            if not (self.on and secrets.compare_digest(code.encode(), self.store.get(CODE).encode())):
                if self.wrong.full("all"):
                    note.seldom("week blocked", 900, "calendar link: too many wrong codes, blocked for now")
                    raise HTTPException(429)
                self.wrong.hit("all")
                note.seldom("week wrong", 60, "calendar link: refused", on=self.on)
                raise HTTPException(404)        # the same as for a page that doesn't exist
            if request.url.scheme != "https" and request.headers.get("x-forwarded-proto") != "https":
                note.seldom("week http", 60, "calendar link: refused, not over HTTPS")
                raise HTTPException(403, "HTTPS only")
            out = await self.read()
            self.store.put("week_used", time.time())
            note.seldom("week read", 60, "calendar link: read", days=len(out["days"]), complete=out["complete"])
            return out

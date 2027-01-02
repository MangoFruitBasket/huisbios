"""The inbox: a line appears once a problem has lasted a while, and goes by itself when it is solved."""
import asyncio
import time

import pytest

from server import inbox
from server.connectors import ConnectorError
from server.films.engine import SCHEMA as FILMS
from server.hub import Hub
from server.inbox import Inbox
from server.series.engine import SCHEMA as SERIES
from server.store import Store


class Engine:
    def __init__(self, kind, root):
        self.kind, self.root, self.wrong = kind, root, ""

    async def check(self):
        if self.wrong or not self.root.is_dir():
            raise ConnectorError(self.wrong or "The series folder is missing.")


class World:
    def __init__(self, tmp_path):
        self.store = Store(tmp_path)
        self.store.db.executescript(SERIES + FILMS)
        self.clock = 1_000_000.0
        self.used, self.alerts, self.phone = {"series"}, [], True
        self.folder = tmp_path / "tv"
        self.folder.mkdir()
        self.series, self.films = Engine("series", self.folder), Engine("film", self.folder)
        self.twice, self.health = [], []
        self.usenet_status = {"paused": False, "problem": "", "servers": [{"host": "news.one", "problem": ""}]}
        self.jobs, self.usenet_down = [], False
        self.vpn_state, self.vpn_on = "on", True
        w = self

        class TheHub:
            def engines(self):
                return [w.series, w.films]

            def built_in(self, role):
                return role in w.used

            @property
            def own_series(self):
                return type("Own", (), {"doubles": lambda _: w.twice})()

            async def health(self):
                return w.health

        class Usenet:
            def servers(self):
                return w.usenet_status["servers"]

            async def ask(self, method, path):
                if w.usenet_down:
                    raise ConnectorError("The NZB downloader doesn't answer.")
                return w.usenet_status if path == "/status" else w.jobs

        class Vpn:
            mode, message = "on", "No answer from the server."

            @property
            def state(self):
                return w.vpn_state

            def config(self):
                return {"on": w.vpn_on}

        class Push:
            def alert(self, code):
                if w.phone:
                    w.alerts.append(code)
                return w.phone
        self.hub, self.usenet, self.vpn, self.push = TheHub(), Usenet(), Vpn(), Push()
        self.inbox = self.start()

    def start(self):
        """Again, as after a restart."""
        self.inbox = Inbox(self.store, self.hub, self.vpn, self.usenet, self.push)
        return self.inbox

    def look(self, later: float = 0) -> list[str]:
        """The keys of the lines that show, after this many seconds."""
        self.clock += later

        async def round():
            self.inbox.apps_due = 0
            await self.inbox.look()
            await self.inbox.look_outside()
        asyncio.run(round())
        return [x["key"] for x in self.inbox.lines()]


@pytest.fixture
def w(tmp_path, monkeypatch):
    monkeypatch.setattr(inbox, "SETTLE", 0)
    w = World(tmp_path)
    monkeypatch.setattr(inbox.time, "time", lambda: w.clock)
    return w


def test_after_a_while_and_gone_when_solved(w):
    w.vpn_state = "waiting"
    assert w.look() == []
    w.vpn_state = "connecting"                  # switching between the two is the same problem
    assert w.look(899) == [] and w.alerts == []
    assert w.look(1) == ["vpn"]
    assert w.inbox.lines()[0] == {"key": "vpn", "what": "vpn", "group": "urgent", "since": 1_000_000.0, "message": "No answer from the server."}
    assert w.inbox.count() == {"n": 1, "urgent": True}
    w.vpn_state = "on"
    assert w.look(60) == [] and w.inbox.count() == {"n": 0, "urgent": False}
    w.vpn_state = "waiting"
    assert w.look(60) == []                     # the waiting time starts again


def test_a_vpn_that_is_off_is_no_problem(w):
    w.vpn_state, w.vpn_on = "off", False
    assert w.look() == [] and w.look(9000) == []


def test_survives_a_restart(w):
    w.vpn_state = "waiting"
    w.look()
    w.clock += 600
    w.start()
    assert w.look(300) == ["vpn"]


def test_nothing_right_after_a_start(w, monkeypatch):
    w.vpn_state = "waiting"
    monkeypatch.setattr(inbox, "SETTLE", 60)
    w.inbox.started = time.monotonic()
    assert w.look(9000) == [] and w.store.all("SELECT * FROM notices") == []


def test_disk_and_folder(w):
    w.usenet_status["problem"] = "The disk is full."
    w.folder.rmdir()
    assert w.look() == []
    assert w.look(600) == ["folder:series:folder", "usenet:disk"]
    assert w.inbox.count() == {"n": 2, "urgent": True}


def test_other_trouble_with_a_library_is_not_urgent(w):
    w.used = {"film"}
    w.films.wrong = "Thuisbios needs a TMDB key for films."
    w.look()
    assert w.look(600) == ["folder:film:setup"]
    assert w.inbox.lines()[0]["group"] == "needs" and w.alerts == []


def test_a_provider_only_counts_while_something_waits_for_it(w):
    w.usenet_status["servers"] = [{"host": "news.one", "problem": "Wrong password."}]
    assert w.look() == [] and w.look(9000) == []        # left over: nothing is waiting
    w.jobs = [{"state": "downloading"}]
    assert w.look() == []
    assert w.look(1800) == ["usenet:all"] and w.alerts == ["usenet"]
    w.usenet_status["paused"] = True
    assert w.look() == []
    w.usenet_status["paused"] = False
    w.usenet_status["servers"].append({"host": "news.two", "problem": ""})
    w.look()
    assert w.look(1800) == ["usenet:provider:news.one"] and w.inbox.lines()[0]["group"] == "needs"
    assert w.alerts == ["usenet"]


def test_a_source_that_does_not_answer_keeps_its_lines(w):
    w.usenet_status["problem"] = "The disk is full."
    w.look()
    w.look(600)
    w.usenet_down = True
    assert w.look(600) == ["usenet:disk"]
    w.usenet_down, w.usenet_status["problem"] = False, ""
    assert w.look() == []


def grab(w, state="attention", problem="The disk is full."):
    w.store.run("INSERT OR IGNORE INTO series (id,tvdb,maze,title,kind,path,profile,added) VALUES (1,2,3,'Tide','standard','Tide',1,0)")
    w.store.run("INSERT OR REPLACE INTO grabs (id,series_id,episodes,release,protocol,job,quality,state,problem,created,moved) "
                "VALUES (7,1,'[]','Tide.S01E01','usenet','j','x',?,?,0,0)", state, problem)


def test_an_unfiled_download_does_not_flicker(w):
    grab(w)
    assert w.look() == []
    assert w.look(1800) == []
    grab(w, "downloading")                      # tried again every half hour
    assert w.look(1) == []
    grab(w, "importing")
    assert w.look(1800) == ["filed:series:7"]
    assert w.inbox.lines()[0] | {"since": 0} == {"key": "filed:series:7", "what": "filed", "group": "needs", "since": 0, "kind": "series", "id": 7,
                                                "title_id": 1, "title": "Tide", "release": "Tide.S01E01", "problem": "The disk is full."}
    grab(w, "cleared", "")
    assert w.look() == []


def warn(w, n, text="This series is gone from TVmaze."):
    w.store.run("INSERT OR REPLACE INTO series (id,tvdb,maze,title,kind,path,profile,added,warning) VALUES (?,?,?,?,'standard',?,1,0,?)",
                n, n, n, f"Show {n}", f"Show {n}", text)


def test_hidden_until_something_changes(w):
    warn(w, 1)
    assert w.look() == ["warning:series:1"]
    w.inbox.hide(["warning:series:1"])
    assert w.look(60) == [] and w.inbox.count()["n"] == 0
    w.start()
    assert w.look(60) == []
    warn(w, 1, "The folder of this series is gone.")
    assert w.look(60) == ["warning:series:1"]
    w.inbox.hide(["warning:series:1"])
    warn(w, 1, "")
    assert w.look() == []
    warn(w, 1, "The folder of this series is gone.")       # solved, and back again
    assert w.look() == ["warning:series:1"]


def test_many_warnings_count_as_one(w):
    for n in range(1, 4):
        warn(w, n)
    assert len(w.look()) == 3 and w.inbox.count()["n"] == 3
    warn(w, 4)
    assert len(w.look()) == 4 and w.inbox.count()["n"] == 1


def test_urgent_lines_cannot_be_hidden(w):
    w.vpn_state = "waiting"
    w.look()
    w.look(900)
    w.inbox.hide(["vpn"])
    assert w.look() == ["vpn"]


def test_connected_apps(w):
    w.health = [{"role": "series", "name": "Series", "built_in": True, "ok": False, "error": "x"},
                {"role": "indexers", "name": "Prowlarr", "built_in": False, "ok": True, "data": {"version": "1", "warnings": ["An indexer is off."]}},
                {"role": "downloader", "name": "NZBGet", "built_in": False, "ok": False, "error": "NZBGet doesn't answer."},
                {"role": "subtitles", "name": "Bazarr", "built_in": False, "ok": True, "data": {"version": "1", "warnings": []}}]
    assert w.look() == []
    assert w.look(900) == ["app:downloader:NZBGet", "app:indexers:Prowlarr"]
    w.inbox.hide(["app:indexers:Prowlarr"])
    assert w.look(60) == ["app:downloader:NZBGet"]
    w.health = []                               # off and silenced, or connected properly again: Hub.health leaves it out
    assert w.look(60) == []


def test_doubles(w):
    w.twice = [{"path": "Tide/a.mkv"}, {"path": "Tide/b.mkv"}]
    assert w.look() == ["doubles"] and w.inbox.lines()[0]["n"] == 2
    w.inbox.hide(["doubles"])
    w.twice = w.twice[:1]
    assert w.look() == []                       # fewer is nothing new
    w.twice = w.twice + [{"path": "Tide/c.mkv"}]
    assert w.look() == ["doubles"]


def test_health_says_which_rows_are_built_in(tmp_path):
    hub = Hub(Store(tmp_path))

    class Own:
        works = mode = "on"

        async def check(self):
            return "built in"

        async def warnings(self):
            return []
    hub.own_series = Own()
    assert [r["built_in"] for r in asyncio.run(hub.health())] == [True]

"""Friends saying they are finished with what they asked for."""
import asyncio
import time

import pytest

from server.connectors import ConnectorError, Title
from server.requests import RequestError, Requests
from server.store import Store


class Library:
    """The hub, as far as the requests need it."""

    def __init__(self):
        self.now: dict[str, Title] = {}
        self.broken = False

    def have(self, kind, ref, state="available", have=0, total=0):
        self.now[ref] = Title(kind, ref, ref, id=1, state=state, have=have, total=total)

    async def titles(self, kind):
        if self.broken:
            raise ConnectorError("down")
        return [t for t in self.now.values() if t.kind == kind]

    async def busy(self, kind):
        return set()

    async def outside(self, kind):
        return {}


@pytest.fixture
def w(tmp_path):
    store, hub = Store(tmp_path), Library()
    requests = Requests(store, hub)
    anna, ben = (store.add_user(n, "x" * 10, "friend") for n in ("anna", "ben"))

    def request(ref, *people, kind="film", status="approved", have=0):
        rid = store.run("INSERT INTO requests (kind,ref,title,status,created) VALUES (?,?,?,?,?)", kind, ref, ref, status, time.time()).lastrowid
        for p in people:
            store.run("INSERT INTO request_people VALUES (?,?,?)", rid, p, time.time())
        if status == "approved":
            hub.have(kind, ref, have=have, total=have)
        return rid

    mine = lambda who: {r["ref"]: r for r in asyncio.run(requests.listing(who))}
    all_ = lambda: {r["ref"]: r for r in asyncio.run(requests.listing())}
    say = lambda rid, who, done=True: asyncio.run(requests.watched(rid, who, done))
    return type("W", (), {"store": store, "hub": hub, "anna": anna, "ben": ben, "request": staticmethod(request), "mine": staticmethod(mine),
                          "all": staticmethod(all_), "say": staticmethod(say), "requests": requests})


def test_each_person_says_it_for_themselves(w):
    rid = w.request("tmdb:1", w.anna, w.ben)
    assert w.mine(w.anna)["tmdb:1"]["done"] is None
    w.say(rid, w.anna)
    assert w.mine(w.anna)["tmdb:1"]["done"] and not w.mine(w.ben)["tmdb:1"]["done"]
    r = w.all()["tmdb:1"]
    assert [f["name"] for f in r["finished"]] == ["anna"] and r["watching"] == ["ben"]
    w.say(rid, w.anna, False)
    assert w.all()["tmdb:1"]["finished"] == []


def test_only_your_own_request_that_was_accepted(w):
    rid, open_ = w.request("tmdb:1", w.anna), w.request("tmdb:2", w.anna, status="pending")
    for r, who in ((rid, w.ben), (open_, w.anna), (999, w.anna)):
        with pytest.raises(RequestError):
            w.say(r, who)


def test_asked_twice_counts_once(w):
    rid = w.request("tvdb:1", w.anna, kind="series")
    w.request("tvdb:1", w.anna, kind="series")          # the rest, asked for later
    w.say(rid, w.anna)
    assert w.all()["tvdb:1"]["watching"] == [] and len(w.store.all("SELECT * FROM watched")) == 2


def test_new_episodes_put_it_back(w):
    rid = w.request("tvdb:1", w.anna, kind="series", have=8)
    w.say(rid, w.anna)
    assert w.mine(w.anna)["tvdb:1"]["done"]
    w.hub.broken = True                                 # nothing known: what was said stays
    assert w.mine(w.anna)["tvdb:1"]["done"]
    w.hub.broken = False
    w.hub.have("series", "tvdb:1", have=9, total=9)
    assert not w.mine(w.anna)["tvdb:1"]["done"] and w.all()["tvdb:1"]["watching"] == ["anna"]


def test_goes_with_the_person(w):
    rid = w.request("tmdb:1", w.anna)
    w.say(rid, w.anna)
    w.store.run("DELETE FROM users WHERE id=?", w.anna)
    assert w.store.all("SELECT * FROM watched") == []


def test_the_list_until_you_decide(w):
    rid = w.request("tmdb:1", w.anna, w.ben)
    lists = lambda: asyncio.run(w.requests.done_titles())
    assert lists() == []
    w.say(rid, w.anna)
    x, = lists()
    assert [d["name"] for d in x["done"]] == ["anna"] and x["busy"] == ["ben"]
    w.requests.decide("tmdb:1")                             # kept or removed
    assert lists() == []
    w.say(rid, w.ben)                                       # someone else is done too: it comes back
    assert lists()[0]["busy"] == []
    w.hub.now.clear()                                       # removed from the library
    assert lists() == []


def test_asked_again_after_that_is_not_finished(w):
    rid = w.request("tvdb:1", w.anna, kind="series")
    w.say(rid, w.anna)
    w.request("tvdb:1", w.anna, kind="series", status="pending")          # the rest
    assert asyncio.run(w.requests.done_titles()) == []


def test_older_requests_learn_whether_the_series_ended(w):
    async def lookup(ref):
        return [Title("series", ref, ref, airing="ended")]
    w.hub.library = lambda kind: type("L", (), {"lookup": staticmethod(lookup)})()
    w.request("tvdb:1", w.anna, kind="series", status="pending")
    w.request("tmdb:2", w.anna, status="pending")
    asyncio.run(w.requests.fill_airing())
    rows = w.mine(w.anna)
    assert (rows["tvdb:1"]["airing"], rows["tmdb:2"]["airing"]) == ("ended", None)


def test_a_deleted_title_stays_away_until_it_is_asked_for_again(w):
    added = []

    async def lookup(ref):
        return [Title("film", ref, "Copper Sky")]

    async def add(*a, **kw):
        added.append(a)
    w.hub.library = lambda kind: type("L", (), {"lookup": staticmethod(lookup)})()
    w.hub.add = add
    w.request("tmdb:1", w.anna)
    del w.hub.now["tmdb:1"]           # you deleted it
    assert w.mine(w.anna)["tmdb:1"]["progress"] == "removed" and not added
    user = {"id": w.anna, "weekly_limit": 0, "auto_approve": 0}
    asyncio.run(w.requests.create(user, "film", "tmdb:1", "all"))
    rows = asyncio.run(w.requests.mine(w.anna))
    assert [r["progress"] for r in rows] == ["pending"] and not added

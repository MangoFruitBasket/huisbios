"""Who watched what, read from Plex and Jellyfin."""
import asyncio

import httpx
import pytest

from server.players import Players
from server.store import Store
from server.viewing import Viewing


@pytest.fixture
def w(tmp_path):
    store, asked = Store(tmp_path), []
    plays = [{"type": "movie", "ratingKey": "10", "accountID": 1, "viewedAt": 1000},
             {"type": "movie", "ratingKey": "10", "accountID": 7, "viewedAt": 2000},
             {"type": "episode", "ratingKey": "31", "grandparentKey": "/library/metadata/30", "parentIndex": 1, "index": 2, "accountID": 7, "viewedAt": 3000},
             {"type": "episode", "ratingKey": "32", "grandparentKey": "/library/metadata/30", "parentIndex": 1, "index": 2, "accountID": 7, "viewedAt": 3500},     # again
             {"type": "movie", "ratingKey": "99", "accountID": 1, "viewedAt": 500},          # not in a library any more
             {"type": "track", "ratingKey": "5", "accountID": 1, "viewedAt": 400}]
    libraries = {"1": [{"ratingKey": "10", "Guid": [{"id": "imdb://tt1"}, {"id": "tmdb://603"}]}],
                 "2": [{"ratingKey": "30", "Guid": [{"id": "tmdb://5"}, {"id": "tvdb://81189"}]}]}

    def answer(r: httpx.Request):
        path, q = r.url.path, r.url.params
        asked.append(str(r.url))
        box = lambda **k: httpx.Response(200, json={"MediaContainer": k})
        if r.url.host == "plex":
            if path == "/status/sessions/history/all":
                return box(Metadata=[p for p in plays if p["viewedAt"] > int(q.get("viewedAt>", 0))])
            if path == "/accounts":
                return box(Account=[{"id": 0, "name": ""}, {"id": 1, "name": "Siebe"}, {"id": 7, "name": "Laura"}])
            if path == "/library/sections":
                return box(Directory=[{"key": "1", "type": "movie"}, {"key": "2", "type": "show"}])
            return box(Metadata=libraries[path.split("/")[3]])
        if path == "/Users":
            return httpx.Response(200, json=[{"Id": "u1", "Name": "laura"}, {"Id": "u2", "Name": "Ben"}])
        if q["includeItemTypes"] == "Series":
            return httpx.Response(200, json={"Items": [{"Id": "s1", "Type": "Series", "ProviderIds": {"Tvdb": "81189"}}]})
        items = [] if q["userId"] == "u1" else [
            {"Type": "Movie", "ProviderIds": {"Tmdb": "603"}, "UserData": {"LastPlayedDate": "2026-12-30T20:00:00.1234567Z"}},
            {"Type": "Episode", "SeriesId": "s1", "ParentIndexNumber": 1, "IndexNumber": 3, "IndexNumberEnd": 4, "UserData": {}},
            {"Type": "Episode", "SeriesId": "unknown", "ParentIndexNumber": 1, "IndexNumber": 1}]
        return httpx.Response(200, json={"Items": items})

    players = Players(store, transport=httpx.MockTransport(answer))
    viewing = Viewing(store, players)

    def connect(name):
        store.put("players", players.saved() | {name: {"url": f"http://{name}", "api_key": "k"}})
    return type("W", (), {"store": store, "viewing": viewing, "connect": staticmethod(connect), "asked": asked, "plays": plays,
                          "read": staticmethod(lambda: asyncio.run(viewing.read()))})


def test_plex(w):
    w.connect("plex")
    w.read()
    assert w.viewing.of("tmdb:603") == {"0:0": ["Laura", "Siebe"]}
    assert w.viewing.of("tvdb:81189") == {"1:2": ["Laura"]}
    assert w.viewing.totals()["tvdb:81189"] == [{"name": "Laura", "n": 1, "at": 3500}]
    # from then on only what is new, and nothing is counted twice
    w.asked.clear()
    w.plays.append({"type": "episode", "grandparentKey": "/library/metadata/30", "parentIndex": 1, "index": 5, "accountID": 1, "viewedAt": 9000})
    w.read()
    assert "viewedAt%3E=" in w.asked[0] and w.viewing.of("tvdb:81189") == {"1:2": ["Laura"], "1:5": ["Siebe"]}


def test_jellyfin_and_both(w):
    w.connect("jellyfin")
    w.connect("plex")
    w.read()
    assert w.viewing.of("tmdb:603") == {"0:0": ["Ben", "Laura", "Siebe"]}
    assert w.viewing.of("tvdb:81189") == {"1:2": ["Laura"], "1:3": ["Ben"], "1:4": ["Ben"]}
    assert [(v["name"], v["n"]) for v in w.viewing.totals()["tvdb:81189"]] == [("Ben", 2), ("Laura", 1)]


def test_a_player_that_is_off_keeps_what_was_read(w):
    w.connect("plex")
    w.read()
    w.store.put("players", {"plex": {"url": "http://gone", "api_key": "k"}})          # answers something else
    w.read()
    assert w.viewing.of("tmdb:603") == {"0:0": ["Laura", "Siebe"]}


def test_nothing_connected(w):
    asyncio.run(w.viewing.fresh())
    assert w.asked == []

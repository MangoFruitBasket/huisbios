"""Who watched what or ticked it, read from Plex and Jellyfin."""
import asyncio

import httpx
import pytest

from server.players import Players
from server.store import Store
from server.viewing import Viewing, complete


@pytest.fixture
def w(tmp_path):
    store, asked = Store(tmp_path), []
    plays = [{"type": "movie", "ratingKey": "10", "accountID": 1, "viewedAt": 1000},
             {"type": "movie", "ratingKey": "10", "accountID": 7, "viewedAt": 2000},
             {"type": "episode", "ratingKey": "31", "grandparentKey": "/library/metadata/30", "parentIndex": 1, "index": 2, "accountID": 7, "viewedAt": 3000},
             {"type": "episode", "ratingKey": "32", "grandparentKey": "/library/metadata/30", "parentIndex": 1, "index": 2, "accountID": 7, "viewedAt": 3500},     # again
             {"type": "movie", "ratingKey": "99", "accountID": 1, "viewedAt": 500},          # not in a library any more
             {"type": "track", "ratingKey": "5", "accountID": 1, "viewedAt": 400}]
    marks = {}          # token > section > what that person has marked as watched
    plex_tv = {"status": 200}
    libraries = {"1": [{"ratingKey": "10", "Guid": [{"id": "imdb://tt1"}, {"id": "tmdb://603"}]}],
                 "2": [{"ratingKey": "30", "Guid": [{"id": "tmdb://5"}, {"id": "tvdb://81189"}]}]}

    def answer(r: httpx.Request):
        path, q = r.url.path, r.url.params
        asked.append(str(r.url))
        box = lambda **k: httpx.Response(200, json={"MediaContainer": k})
        if r.url.host == "plex.tv":
            assert path == "/api/servers/abc/shared_servers" and r.headers["x-plex-token"] == "k"
            return httpx.Response(plex_tv["status"], text='<MediaContainer><SharedServer userID="7" username="laura" accessToken="hers" email="l@x"/>'
                                                          '<SharedServer userID="8" username="Ben" accessToken="his"/></MediaContainer>')
        if r.url.host == "plex":
            if path == "/identity":
                return box(machineIdentifier="abc")
            if path == "/status/sessions/history/all":
                return box(Metadata=[p for p in plays if p["viewedAt"] > int(q.get("viewedAt>", 0))])
            if path == "/accounts":
                return box(Account=[{"id": 0, "name": ""}, {"id": 1, "name": "Siebe"}, {"id": 7, "name": "Laura"}])
            if path == "/library/sections":
                return box(Directory=[{"key": "1", "type": "movie"}, {"key": "2", "type": "show"}])
            section = path.split("/")[3]
            if "includeGuids" in q:
                return box(Metadata=libraries[section])
            assert q.get("unwatched") == "0" if section == "1" else q.get("episode.unwatched") == "0"
            if r.headers["x-plex-token"] == "his" and section == "2":
                return httpx.Response(401)                 # that library isn't shared with him
            return box(Metadata=marks.get(r.headers["x-plex-token"], {}).get(section, []))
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
    return type("W", (), {"store": store, "viewing": viewing, "connect": staticmethod(connect), "asked": asked, "plays": plays, "marks": marks, "plex_tv": plex_tv,
                          "of": staticmethod(lambda ref: viewing.in_window(ref, [])["viewers"]),
                          "read": staticmethod(lambda: asyncio.run(viewing.read()))})


def test_plex(w):
    w.connect("plex")
    w.read()
    assert w.of("tmdb:603") == {"0:0": ["Laura", "Siebe"]}
    assert w.of("tvdb:81189") == {"1:2": ["Laura"]}
    assert w.viewing.seen("requests")["tvdb:81189"] == {"Laura": {(1, 2): 3500}}
    # from then on only what is new, and nothing is counted twice
    w.asked.clear()
    w.plays.append({"type": "episode", "grandparentKey": "/library/metadata/30", "parentIndex": 1, "index": 5, "accountID": 1, "viewedAt": 9000})
    w.read()
    assert any("viewedAt%3E=" in url for url in w.asked) and w.of("tvdb:81189") == {"1:2": ["Laura"], "1:5": ["Siebe"]}


def test_jellyfin_and_both(w):
    w.connect("jellyfin")
    w.connect("plex")
    w.read()
    assert w.of("tmdb:603") == {"0:0": ["Ben", "Laura", "Siebe"]}
    assert w.of("tvdb:81189") == {"1:2": ["Laura"], "1:3": ["Ben"], "1:4": ["Ben"]}
    assert {name: len(parts) for name, parts in w.viewing.seen("requests")["tvdb:81189"].items()} == {"Ben": 2, "Laura": 1}


def test_a_player_that_is_off_keeps_what_was_read(w):
    w.connect("plex")
    w.read()
    w.store.put("players", {"plex": {"url": "http://gone", "api_key": "k"}})          # answers something else
    w.read()
    assert w.of("tmdb:603") == {"0:0": ["Laura", "Siebe"]}


def test_nothing_connected(w):
    assert w.viewing.fresh() is None
    assert w.asked == []


def test_a_page_does_not_wait_for_the_reading(w):
    w.connect("plex")

    async def open_twice():
        reading = w.viewing.fresh()
        assert not reading.done() and w.asked == []         # nothing was asked yet when the page goes on
        assert w.viewing.fresh() is reading                 # one reading at a time
        await reading
        w.asked.clear()
        w.viewing.fresh()                                   # just read: not again
        await asyncio.sleep(.05)
        assert w.asked == []

    asyncio.run(open_twice())
    assert w.of("tmdb:603") == {"0:0": ["Laura", "Siebe"]}


def test_ticked_as_watched_counts(w):
    film = {"type": "movie", "ratingKey": "10", "viewCount": 1}
    episode = {"type": "episode", "grandparentRatingKey": "30", "parentIndex": 2, "index": 1, "viewCount": 1, "lastViewedAt": 50}
    w.marks |= {"k": {"2": [episode]}, "hers": {"2": [episode | {"index": 2}, episode | {"index": 3, "viewCount": 0}]},
                "his": {"1": [film], "2": [episode]}}
    w.connect("plex")
    w.read()
    assert w.of("tmdb:603") == {"0:0": ["Ben", "Laura", "Siebe"]}           # Ben only ticked it
    assert w.of("tvdb:81189") == {"1:2": ["Laura"], "2:1": ["Siebe"], "2:2": ["Laura"]}
    # plex.tv is asked once an hour, and nothing of what it gave is kept on disk
    w.read()
    assert sum("plex.tv" in url for url in w.asked) == 1
    assert not any(secret in "".join(str(dict(r)) for r in w.store.all("SELECT * FROM settings WHERE key!='players'")) for secret in ("hers", "his", "l@x"))


def test_plex_tv_refusing_still_reads_the_rest(w):
    w.plex_tv["status"] = 401
    w.marks |= {"hers": {"1": [{"type": "movie", "ratingKey": "10", "viewCount": 1}]}}
    w.connect("plex")
    w.read()
    assert w.of("tmdb:603") == {"0:0": ["Laura", "Siebe"]} and w.viewing.refused
    assert next(p for p in w.viewing.public() if p["id"] == "plex")["ticks_refused"]


def test_switches_per_player_and_place(w):
    w.connect("plex")
    w.connect("jellyfin")
    w.read()
    w.viewing.switch("jellyfin", {"requests": False})
    assert "Ben" not in w.viewing.seen("requests")["tmdb:603"] and "Ben" in w.of("tmdb:603")["0:0"]
    w.viewing.switch("plex", {"requests": False, "library": False})
    assert w.viewing.seen("requests") == {} and w.of("tmdb:603") == {"0:0": ["Ben"]}
    # nothing is asked of a player that shows nowhere
    w.asked.clear()
    w.viewing.switch("jellyfin", {"library": False})
    w.read()
    assert w.asked == [] and w.viewing.seen("library") == {}


def test_all_episodes():
    past, later = "2020-01-01", "2999-01-01"
    episodes = [{"season": s, "number": n, "date": d, "have": False} for s, n, d in ((0, 1, past), (1, 1, past), (1, 2, past), (2, 1, past), (2, 2, later))]
    assert complete(episodes, "all", {(1, 1), (1, 2), (2, 1)})            # no special, nothing that hasn't aired
    assert not complete(episodes, "all", {(1, 1), (1, 2)})
    assert complete(episodes, "first", {(1, 1), (1, 2)}) and complete(episodes, "last", {(2, 1)})
    assert not complete([], "all", set())

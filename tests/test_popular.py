"""The popular titles of the search screen, against stand-ins for TMDB and TVmaze."""
import asyncio
import time

import httpx
import pytest

from server.connectors import ConnectorError, Title
from server.films.info import Films
from server.hub import NotConnected
from server.popular import EVERY, SHOWN, Popular
from server.scores import Scores
from server.series.guide import Guide
from server.store import Store


class Web:
    """TMDB's trending lists, and TVmaze by TheTVDB's number."""
    down, maze_down, asked = False, False, 0
    scored, limit = [], 1000

    def __init__(self):
        self.scored = []
        self.films = [self.film(n) for n in (1, 2, 3)] + [self.film(4, release_date="2999-01-01"), self.film(5, adult=True), self.film(6, vote_count=3)]
        self.series = [{"id": n, "genre_ids": [18], "vote_average": 8.04, "vote_count": 100} for n in (1, 2, 3)] + [{"id": 4, "genre_ids": [10767]}, {"id": 5}]

    @staticmethod
    def film(n, **more):
        return {"id": n, "title": f"Film {n}", "release_date": "2020-01-01", "overview": "Invented.", "poster_path": "/x.jpg", "vote_average": 7.25, "vote_count": 500} | more

    def __call__(self, r):
        self.asked += 1
        path = r.url.path
        if "mdblist" in r.url.host:
            if r.url.params["apikey"] != "mine":
                return httpx.Response(401, json={"detail": "Invalid API key"})
            if path == "/user":
                return httpx.Response(200, json={"api_requests": 1000})
            if len(self.scored) >= self.limit:
                return httpx.Response(429, json={"error": "API Limit Reached!"})
            self.scored.append(path)
            if path == "/tmdb/movie/2/":
                return httpx.Response(404, json={})
            return httpx.Response(200, json={"ratings": [{"source": "imdb", "value": 7.84}, {"source": "tomatoes", "value": 0 if "show" in path else 91}, {"source": "popcorn", "value": 45}, {"source": "metacritic", "value": 66}, {"source": "trakt", "value": 80}]})
        if "tvmaze" in r.url.host:
            if self.maze_down:
                raise httpx.ConnectError("down")
            n = int(r.url.params["thetvdb"]) - 100
            return httpx.Response(200, json={"id": n, "name": f"Series {n}", "premiered": "2020-01-01", "status": "Running", "externals": {"thetvdb": 100 + n}})
        if self.down:
            raise httpx.ConnectError("down")
        path = path.removeprefix("/3")
        if path.startswith("/find/"):
            assert r.url.params["external_source"] == "tvdb_id"
            return httpx.Response(200, json={"tv_results": [{"id": 1}] if path == "/find/101" else []})
        if path.endswith("/videos"):
            v = lambda key, type="Trailer", official=True, when="2025", site="YouTube": {"key": key, "type": type, "official": official, "published_at": when, "site": site}
            rows = [v("teaser1", "Teaser", when="2027"), v("fanmade1", official=False, when="2027"), v("season1", when="2025"), v("season2", when="2026"), v("vimeo1", site="Vimeo", when="2028"), v("bad key?", when="2028"), v("clip1", "Clip")]
            return httpx.Response(200, json={"results": [] if path == "/movie/3/videos" else rows})
        if path.startswith("/trending/"):
            rows = self.films if "movie" in path else self.series
            return httpx.Response(200, json={"results": rows if r.url.params["page"] == "1" else rows[:1]})         # a title can be on two pages
        n = int(path.split("/")[2])
        return httpx.Response(200, json={"tvdb_id": None if n == 5 else 100 + n})


class Mine:
    """What the hub knows you have."""
    def __init__(self):
        self.have, self.there, self.missing = {"film": [], "series": []}, {"film": [], "series": []}, {}

    async def titles(self, kind):
        if kind in self.missing:
            raise self.missing[kind]
        return [Title(kind, ref, "x") for ref in self.have[kind]]

    async def outside(self, kind):
        return {ref: Title(kind, ref, "x") for ref in self.there[kind]}


def make(tmp_path, key="k" * 32):
    store, web, mine = Store(tmp_path), Web(), Mine()
    if key:
        store.put("tmdb", {"api_key": key})
    films, guide = Films(store), Guide(store)
    scores = Scores(store)
    films.web, guide.web, scores.web = (httpx.AsyncClient(transport=httpx.MockTransport(web)) for _ in range(3))
    return Popular(store, mine, films, guide, scores), web, mine


def refs(listing):
    return [x["ref"] for x in listing["items"]]


def test_series_and_films_in_turn_without_what_you_have(tmp_path):
    popular, web, mine = make(tmp_path)

    async def go():
        assert popular.due()
        await popular.renew()
        first = await popular.listing()
        # not out yet, adult, a talk show and a series without TheTVDB number are left out
        assert refs(first) == ["tvdb:101", "tmdb:1", "tvdb:102", "tmdb:2", "tvdb:103", "tmdb:3", "tmdb:6"]
        assert [x["rating"] for x in first["items"][:2]] == [8.0, 7.2] and first["items"][-1]["rating"] is None
        assert first["made"] and first["key"] and not first["errors"]
        mine.have["film"], mine.there["series"] = ["tmdb:1"], ["tvdb:102"]           # one in the library, one in Sonarr
        assert refs(await popular.listing()) == ["tvdb:101", "tmdb:2", "tvdb:103", "tmdb:3", "tmdb:6"]
    asyncio.run(go())


def test_only_every_12_hours_and_what_fails_stays(tmp_path):
    popular, web, mine = make(tmp_path)

    async def go():
        await popular.renew()
        asked = web.asked
        popular.tried = 0
        assert not popular.due()
        await popular.renew()
        assert web.asked == asked
        popular.store.put("popular", popular.kept() | {"film_at": time.time() - EVERY - 1, "series_at": time.time() - EVERY - 1})
        web.maze_down, web.films, popular.tried = True, [Web.film(9)], 0
        assert popular.due()
        await popular.renew()
        assert refs(await popular.listing()) == ["tvdb:101", "tmdb:9", "tvdb:102", "tvdb:103"]
        assert not popular.due()                # not again right away
        popular.tried = 0
        assert popular.due()
    asyncio.run(go())


def test_what_you_have_is_unknown(tmp_path):
    popular, web, mine = make(tmp_path)

    async def go():
        await popular.renew()
        mine.missing = {"film": NotConnected("Radarr is not connected yet."), "series": ConnectorError("Sonarr can't be reached.")}
        out = await popular.listing()
        assert out["items"] == [] and out["errors"] == ["Sonarr can't be reached."]
    asyncio.run(go())


def test_without_a_key(tmp_path):
    popular, web, mine = make(tmp_path, key="")

    async def go():
        assert not popular.due()
        assert await popular.listing() == {"items": [], "errors": [], "key": False, "made": False}
    asyncio.run(go())


def test_never_more_than_fits(tmp_path):
    popular, web, mine = make(tmp_path)
    web.films = [Web.film(n) for n in range(1, 61)]

    async def go():
        await popular.renew()
        assert sum(x["kind"] == "film" for x in (await popular.listing())["items"]) == SHOWN
    asyncio.run(go())


def test_scores_once_a_day_with_your_own_key(tmp_path):
    popular, web, mine = make(tmp_path)

    async def go():
        await popular.renew()
        await popular.score()
        assert not web.scored and all(x["scores"] == {} for x in (await popular.listing())["items"])       # no key yet
        with pytest.raises(ConnectorError):
            await popular.scores.save_key("wrong")
        assert not popular.scores.key
        await popular.scores.save_key("mine")
        await popular.score(now=True)
        scores = {x["ref"]: x["scores"] for x in (await popular.listing())["items"]}
        assert scores["tmdb:1"] == {"imdb": 7.8, "meta": 66, "rt": 91, "audience": 45} and scores["tvdb:101"] == {"imdb": 7.8, "meta": 66, "audience": 45}          # a 0 is no score
        assert scores["tmdb:2"] == {}
        assert "/tvdb/show/101/" in web.scored
        asked = len(web.scored)
        await popular.score()
        assert len(web.scored) == asked                 # not again the same day, also not for what has none
        await popular.scores.save_key("")
        assert all(x["scores"] == {} for x in (await popular.listing())["items"]) and not popular.scores.kept()
    asyncio.run(go())


def test_scores_when_the_day_is_used_up(tmp_path):
    popular, web, mine = make(tmp_path)
    web.limit = 2

    async def go():
        await popular.renew()
        await popular.scores.save_key("mine")
        await popular.score()
        assert len(popular.scores.kept()) == 2           # what came in is kept
        web.limit = 1000
        await popular.score()
        assert len(web.scored) == 2                      # and it waits a while
        popular.scores_wait = 0
        await popular.score()
        assert len(popular.scores.kept()) == len(web.scored) > 2
    asyncio.run(go())


def test_trailer_of_a_film_and_a_series(tmp_path):
    popular, web, mine = make(tmp_path)

    async def go():
        for ref in ("tmdb:1", "tvdb:101"):
            assert await popular.films.trailer(ref) == "https://www.youtube.com/watch?v=season2"
        assert await popular.films.trailer("tmdb:3") is None           # none listed
        assert await popular.films.trailer("tvdb:999") is None         # a series TMDB doesn't know
    asyncio.run(go())

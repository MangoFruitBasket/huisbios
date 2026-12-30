"""The popular titles of the search screen, against stand-ins for TMDB and TVmaze."""
import asyncio
import time

import httpx

from server.connectors import ConnectorError, Title
from server.films.info import Films
from server.hub import NotConnected
from server.popular import EVERY, SHOWN, Popular
from server.series.guide import Guide
from server.store import Store


class Web:
    """TMDB's trending lists, and TVmaze by TheTVDB's number."""
    down, maze_down, asked = False, False, 0

    def __init__(self):
        self.films = [self.film(n) for n in (1, 2, 3)] + [self.film(4, release_date="2999-01-01"), self.film(5, adult=True), self.film(6, vote_count=3)]
        self.series = [{"id": n, "genre_ids": [18], "vote_average": 8.04, "vote_count": 100} for n in (1, 2, 3)] + [{"id": 4, "genre_ids": [10767]}, {"id": 5}]

    @staticmethod
    def film(n, **more):
        return {"id": n, "title": f"Film {n}", "release_date": "2020-01-01", "overview": "Invented.", "poster_path": "/x.jpg", "vote_average": 7.25, "vote_count": 500} | more

    def __call__(self, r):
        self.asked += 1
        path = r.url.path
        if "tvmaze" in r.url.host:
            if self.maze_down:
                raise httpx.ConnectError("down")
            n = int(r.url.params["thetvdb"]) - 100
            return httpx.Response(200, json={"id": n, "name": f"Series {n}", "premiered": "2020-01-01", "status": "Running", "externals": {"thetvdb": 100 + n}})
        if self.down:
            raise httpx.ConnectError("down")
        path = path.removeprefix("/3")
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
    films.web = httpx.AsyncClient(transport=httpx.MockTransport(web))
    guide.web = httpx.AsyncClient(transport=httpx.MockTransport(web))
    return Popular(store, mine, films, guide), web, mine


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

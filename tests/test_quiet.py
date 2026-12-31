"""An app that you turned off for a while, and asked not to be warned about."""
import asyncio
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from server.connectors.arr import Radarr, Sonarr
from server.connectors.base import Unreachable
from server.hub import Hub
from server.stats import Stats
from server.store import Store
from tests.test_films import w  # noqa: F401  (w is a fixture)
from tests.test_series import run


def off(request):
    raise httpx.ConnectError("refused", request=request)


def refused(request):
    return httpx.Response(401)


def month():
    now = datetime.now(timezone.utc)
    return now, now + timedelta(days=30)


def apps(store, answer=off):
    hub = Hub(store)
    for role, make in (("series", Sonarr), ("film", Radarr)):
        config = {"engine": make.label.lower(), "url": "http://there", "api_key": "x"}
        store.put(f"connection.{role}", config)
        hub.live[role] = make(config, transport=httpx.MockTransport(answer))
    return hub


def test_no_warning_about_an_app_that_is_off(tmp_path):
    hub = apps(store := Store(tmp_path))
    stats = Stats(store, lambda: [hub.connected("series"), hub.connected("film")])

    async def seen():
        hub.cache.clear()
        await stats.copy()
        down, coming, health = await asyncio.gather(hub.downloads(), hub.calendar(7), hub.health())
        return [stats.downloads()["problems"], stats.about(None, None)["problems"], down["errors"], coming["errors"], [x["name"] for x in health]]

    # warned as always, until you ask not to be
    assert all(len(x) == 2 for x in asyncio.run(seen()))
    hub.hush("series", True)
    for found in asyncio.run(seen()):
        assert len(found) == 1 and "Radarr" in found[0]
    hub.hush("film", True)
    assert asyncio.run(seen()) == [[], [], [], [], []]
    assert hub.config("series") and hub.config("film")          # both stay connected
    hub.hush("film", False)
    assert len(asyncio.run(seen())[0]) == 1
    # connecting again, or disconnecting, starts with warnings
    asyncio.run(hub.reconnect("series", None))
    assert not hub.quiet("series")


def test_other_problems_are_still_told(tmp_path):
    hub = apps(store := Store(tmp_path), refused)
    stats = Stats(store, lambda: [hub.connected("series")])
    hub.hush("series", True)

    async def seen():
        await stats.copy()
        return stats.downloads()["problems"], [x["role"] for x in await hub.health()]

    problems, health = asyncio.run(seen())
    assert "rejected the login" in problems[0] and "series" in health


@run
async def test_films_next_to_a_radarr_that_is_off(w):  # noqa: F811
    await w.e.switch("trial")
    w.radarr = Radarr({"url": "http://radarr", "api_key": "x"}, transport=httpx.MockTransport(off))
    for ask in (w.e.titles, w.e.queue, lambda: w.e.calendar(*month())):
        with pytest.raises(Unreachable):
            await ask()
    w.store.put("quiet.film", True)
    assert [await w.e.titles(), await w.e.queue(), await w.e.calendar(*month())] == [[], [], []]

"""One by one from Sonarr or Radarr to Thuisbios, and back. Behind the real connectors, with stand-ins that remember what was changed."""
import asyncio
import json

import httpx
import pytest

from server.connectors import ConnectorError
from server.connectors.arr import Radarr, Sonarr
from tests import test_films, test_series
from tests.test_series import day, grabbed, have, row, run, settle

w, films = test_series.w, test_films.w


class Arr:
    def __init__(self, path, rows, **more):
        self.path, self.rows, self.more, self.queue, self.sent, self.down, self.stubborn = path, {x["id"]: x for x in rows}, more, [], [], False, False
        self.after = lambda: None

    def __call__(self, r):
        if self.down:
            raise httpx.ConnectError("down")
        p = r.url.path.removeprefix("/api/v3/")
        if r.method != "GET":
            self.sent.append((r.method, p, json.loads(r.content)))
            if r.method == "PUT":
                if self.stubborn:
                    return httpx.Response(500, json={"message": "database is locked"})
                self.rows[int(p.split("/")[1])] = json.loads(r.content)
                self.after()
            return httpx.Response(200, json={})
        if p == self.path:
            return httpx.Response(200, json=[*self.rows.values()])
        if p.startswith(self.path + "/"):
            x = self.rows.get(int(p.split("/")[1]))
            return httpx.Response(200, json=x) if x else httpx.Response(404, json={"message": "NotFound"})
        x = {"queue": {"records": self.queue}, **self.more}[p]
        return httpx.Response(200, json=x(r.url.params) if callable(x) else x)


def followed(a):
    return {x["title"]: x["monitored"] for x in a.rows.values()}


def sonarr(w, upgrades=True):
    episodes = {1: [{"id": n, "seasonNumber": 1, "episodeNumber": n, "airDate": day(-14 + 7 * (n - 1)), "monitored": n != 3, "hasFile": n == 1, "episodeFileId": 7 if n == 1 else 0} for n in (1, 2, 3)],
                2: [{"id": 9, "seasonNumber": s, "episodeNumber": n, "airDate": day(-300), "monitored": True} for s in (1, 2, 3, 4) for n in range(1, 5)],
                4: [{"id": n, "seasonNumber": 1, "episodeNumber": n, "airDate": day(-400 + 7 * (n - 1)), "monitored": True, "hasFile": n < 4} for n in range(1, 7)]}
    base = {"monitored": True, "qualityProfileId": 4, "seasons": [], "statistics": {"episodeFileCount": 1, "episodeCount": 2}}
    w.a = Arr("series", [base | {"id": 1, "tvdbId": 1006, "title": "Signal Box", "path": "/tv/Signal Box", "seriesType": "standard"}, base | {"id": 2, "tvdbId": 1001, "title": "Lighthouse North", "path": "/tv/Lighthouse North"},
                         base | {"id": 4, "tvdbId": 1003, "title": "Harbor", "path": "/tv2/Harbor"}, base | {"id": 3, "tvdbId": 9999, "title": "Unknown One", "path": "/tv/x"}],
              qualityprofile=[{"id": 4, "upgradeAllowed": upgrades, "items": [{"allowed": True, "quality": {"resolution": 1080}}]}],
              episode=lambda q: episodes[int(q["seriesId"])], episodefile=[{"id": 7, "qualityCutoffNotMet": False}])
    c = Sonarr({"url": "http://sonarr", "api_key": "x"}, transport=httpx.MockTransport(w.a))
    w.e.mover.app = lambda: c
    w.file = test_series.video(w.root / "Signal Box/Season 1", "Signal Box - S01E01 - Part 1 WEBDL-1080p.mkv")


async def move(w, *refs, action="over"):
    await w.e.mover.start(list(refs), action)
    await settle(w.e)
    return w.e.mover.job


@run
async def test_series_over_and_back(w):
    sonarr(w)
    w.browser.rows = [row("Signal.Box.S01E01.1080p.BluRay-GRP"), row("Signal.Box.S01E02.1080p.WEB-DL-GRP"), row("Signal.Box.S01E03.1080p.WEB-DL-GRP")]
    filed = []
    w.e.filed = lambda *a: filed.append(a)
    assert [x["title"] for x in (await w.e.mover.listed())["rows"]] == ["Harbor", "Lighthouse North", "Signal Box", "Unknown One"] and not w.e.every()
    job = await move(w, "tvdb:1006")
    assert [x["title"] for x in job["done"]] == ["Signal Box"] and not job["left"] and job["ended"]
    box, = w.e.every()
    assert box["monitored"] and box["path"] == "Signal Box" and box["profile"] == 4 and set(have(w, box["id"])) == {(1, 1)}
    assert [e["monitored"] for e in w.e.parts(box["id"]) if e["season"]] == [True, True, False]
    # only monitoring of this one went off there; nothing was searched for, and no subtitles
    assert followed(w.a) == {"Signal Box": False, "Lighthouse North": True, "Harbor": True, "Unknown One": True}
    assert [x[:2] for x in w.a.sent] == [("PUT", "series/1")] and not grabbed(w) and not w.browser.asked and not filed
    assert [x["title"] for x in (await w.e.mover.listed())["rows"]] == ["Harbor", "Lighthouse North", "Unknown One"] and w.e.mover.here() == [{"ref": "tvdb:1006", "title": "Signal Box"}]
    # what Sonarr was content with stays, what is missing comes, and what wasn't followed doesn't
    await w.e.news()
    assert grabbed(w) == ["Signal.Box.S01E02.1080p.WEB-DL-GRP"]
    job = await move(w, "tvdb:1006", action="back")
    assert "busy with a download" in job["left"][0]["why"] and len(w.e.every()) == 1
    w.store.run("UPDATE grabs SET state='cleared'")
    with pytest.raises(ConnectorError, match="First move back"):
        await w.e.switch("off")
    job = await move(w, "tvdb:1006", action="back")
    assert len(job["done"]) == 1 and not w.e.every() and followed(w.a)["Signal Box"] and w.file.exists() and not w.e.mover.moved
    assert [x[:2] for x in w.a.sent[1:]] == [("POST", "command"), ("PUT", "series/1")] and w.a.sent[1][2] == {"name": "RescanSeries", "seriesId": 1}
    await w.e.switch("off")


@run
async def test_what_does_not_fit_stays_with_sonarr(w):
    sonarr(w)
    w.a.more["episode"] = lambda q, ask=w.a.more["episode"]: [] if q["seriesId"] == "3" else ask(q)          # nothing to go by at all
    job = await move(w, "tvdb:1003", "tvdb:9999", "tvdb:5555", "tvdb:1006")
    assert [x["title"] for x in job["done"]] == ["Signal Box"]
    assert [x["why"].split(" ")[0] for x in job["left"]] == ["Folder", "TVmaze", "It"], job["left"]
    assert [s["title"] for s in w.e.every()] == ["Signal Box"] and [k for k, v in followed(w.a).items() if not v] == ["Signal Box"]
    assert not w.store.all("SELECT * FROM series_kept")
    assert "Not moved" in [x["what"] for x in w.e.log()]


@run
async def test_sonarr_busy_or_refusing(w):
    sonarr(w)
    q = {"id": 1, "seriesId": 1, "series": {"title": "Signal Box"}, "title": "x"}
    w.a.queue = [q]
    assert "still busy" in (await move(w, "tvdb:1006"))["left"][0]["why"] and not w.a.sent
    w.a.queue = []
    w.a.after = lambda: w.a.queue.append(q)            # it starts a download at the last moment
    assert "still busy" in (await move(w, "tvdb:1006"))["left"][0]["why"] and followed(w.a)["Signal Box"] and not w.e.every()
    w.a.queue, w.a.after, w.a.stubborn = [], lambda: None, True
    assert "database is locked" in (await move(w, "tvdb:1006"))["left"][0]["why"] and not w.e.every() and not w.store.get("series_moving")
    w.a.stubborn = False
    await move(w, "tvdb:1006")
    w.a.stubborn = True             # and on the way back it stays with Thuisbios
    assert (await move(w, "tvdb:1006", action="back"))["left"] and w.e.every()[0]["monitored"] and w.e.mover.moved and not w.store.get("series_moving")


@run
async def test_cut_off_halfway(w):
    sonarr(w)
    w.a.after = lambda: setattr(w.a, "down", True)                # changed there, and then no answer any more
    job = await move(w, "tvdb:1006", "tvdb:1003")
    assert "puts this right" in job["left"][0]["why"] and job["at"] == 1 and not w.e.every() and not followed(w.a)["Signal Box"]
    with pytest.raises(ConnectorError, match="cut off"):
        await w.e.mover.start(["tvdb:1006"])
    await w.e.mover.recover()
    assert w.store.get("series_moving")
    w.a.down, w.a.after = False, lambda: None
    await w.e.mover.recover()
    assert followed(w.a)["Signal Box"] and not w.store.get("series_moving")
    await move(w, "tvdb:1006")
    # stopped in the middle of going back
    w.store.put("series_moving", {"ref": "tvdb:1006", "id": 1, "on": True, "back": True, "was": 1})
    await w.e.mover.recover()
    assert followed(w.a)["Signal Box"] and not w.e.every() and not w.e.mover.moved
    # removed there while it waited
    w.store.put("series_moving", {"ref": "tvdb:1006", "id": 77, "on": True, "back": False})
    await w.e.mover.recover()
    assert not w.store.get("series_moving")


@run
async def test_upgrades_only_when_sonarr_wanted_them(w):
    sonarr(w)
    w.a.more["episodefile"][0]["qualityCutoffNotMet"] = True
    await move(w, "tvdb:1006")
    w.browser.rows = [row("Signal.Box.S01E01.1080p.BluRay-GRP")]
    await w.e.news()
    assert grabbed(w) == ["Signal.Box.S01E01.1080p.BluRay-GRP"]


@run
async def test_your_own_quality_counts_again(w):
    sonarr(w)
    await move(w, "tvdb:1006")
    id = w.e.every()[0]["id"]
    await w.e.look_at_files(id)
    assert have(w, id)[1, 1]["content"]                 # also after looking at the disk again
    w.e.change_profile(id, 5)
    assert "content" not in have(w, id)[1, 1]


def test_films_over_and_back(films):
    asyncio.run(films_over_and_back(films))


async def films_over_and_back(w):
    w.theirs.add(1, 12, "Copper Sky (2011)", True)
    w.theirs.add(2, 16, "Harbor 2049 (2017)")
    w.theirs.add(3, 17, "Harbor (1982)", True)            # the file isn't where Radarr says
    test_films.video(w.root / "Copper Sky (2011)/Copper Sky (2011) [Bluray-720p].mkv")
    a = Arr("movie", w.theirs.movies.values(), qualityprofile=[{"id": 1, "upgradeAllowed": True, "items": [{"allowed": True, "quality": {"name": "Bluray-1080p", "resolution": 1080}}]}],
            **{"config/naming": {"renameMovies": True, "standardMovieFormat": "{Movie Title}", "movieFolderFormat": "{Movie Title}"}})
    r = Radarr({"url": "http://radarr", "api_key": "x"}, transport=httpx.MockTransport(a))
    w.e.mover.app = lambda: r
    job = await move(w, "tmdb:12", "tmdb:17")
    assert [x["title"] for x in job["done"]] == ["Copper Sky"] and "can't find it" in job["left"][0]["why"]
    sky, = w.e.every(mine=True)
    assert sky["file"] and sky["monitored"] and not sky["upgrade"] and [t.title for t in await w.e.titles()] == ["Copper Sky"]
    assert followed(a) == {"Copper Sky": False, "Harbor 2049": True, "Harbor": True}
    w.browser.rows = [test_films.row("Copper.Sky.2011.1080p.BluRay-GRP"), test_films.row("Harbor.2049.2017.1080p.BluRay-GRP")]
    await w.e.news()
    assert test_films.taken(w) == []
    await move(w, "tmdb:16")
    await w.e.news()
    assert test_films.taken(w) == ["Harbor.2049.2017.1080p.BluRay-GRP"]
    with pytest.raises(ConnectorError, match="First move back"):
        await w.e.switch("off")
    assert (await move(w, "tmdb:12", action="back"))["done"] and followed(a)["Copper Sky"] and [f["title"] for f in w.e.every()] == ["Harbor 2049"]
    assert ("POST", "command", {"name": "RescanMovie", "movieId": 1}) in a.sent


@run
async def test_undoing_a_copy_of_everything(w):
    """The whole list was copied by accident. Your own series stay, and nothing on disk or in Sonarr changes."""
    sonarr(w)
    own = await test_series.add(w, 1005)
    also = await test_series.add(w, 1001)                # added by hand, and in Sonarr as well
    w.store.run("UPDATE series SET added=added-86400")
    w.browser.rows = [row("Signal.Box.S01E02.1080p.WEB-DL-GRP")]
    await w.e.copy_from(w.e.mover.app())
    await settle(w.e)
    await w.e.news()
    assert grabbed(w) == ["Signal.Box.S01E02.1080p.WEB-DL-GRP"]
    both = {x["title"]: x for x in (await w.e.mover.listed())["both"]}
    assert {k: v["copied"] for k, v in both.items()} == {"Harbor": True, "Lighthouse North": False, "Signal Box": True} and both["Signal Box"]["loads"] == 1
    w.store.put("series_mode", "off")                   # the brake: this works then too, and moving doesn't
    with pytest.raises(ConnectorError, match="Switch to"):
        await w.e.mover.start(["tvdb:1006"], "keep")
    w.store.run("UPDATE grabs SET state='importing'")
    assert "filing" in (await move(w, "tvdb:1006", action="drop"))["left"][0]["why"]
    w.store.run("UPDATE grabs SET state='downloading'")
    job = await move(w, "tvdb:1006", "tvdb:1003", "tvdb:1005", action="drop")
    assert [x["title"] for x in job["done"]] == ["Signal Box", "Harbor"] and "stopped: 1" in job["done"][0]["why"] and "no longer in Sonarr" in job["left"][0]["why"]
    assert {s["id"] for s in w.e.every()} == {own, also} and w.file.exists() and not w.a.sent
    await w.e.clear_up()
    assert not grabbed(w)                               # the download that had started is gone as well


@run
async def test_keeping_what_was_copied(w):
    sonarr(w)
    await w.e.copy_from(w.e.mover.app())
    await settle(w.e)
    job = await move(w, "tvdb:1006", "tvdb:1003", action="keep")
    assert [x["title"] for x in job["done"]] == ["Signal Box"] and job["left"][0]["why"].startswith("Folder not found")
    assert [k for k, v in followed(w.a).items() if not v] == ["Signal Box"]
    box = w.e.mover.mine("tvdb:1006")
    assert box["monitored"] and have(w, box["id"])[1, 1]["content"]
    assert (await move(w, "tvdb:1006", action="back"))["done"] and followed(w.a)["Signal Box"]


@run
async def test_files_from_after_the_copy_are_told_to_sonarr(w):
    sonarr(w)
    await w.e.copy_from(w.e.mover.app())
    await settle(w.e)
    id = w.e.mover.mine("tvdb:1006")["id"]
    w.store.run("INSERT INTO grabs (series_id,episodes,release,protocol,job,quality,state,created,moved) VALUES (?,'[]','x','usenet','','{}','done',0,0)", id)
    assert (await move(w, "tvdb:1006", action="drop"))["done"] and w.a.sent == [("POST", "command", {"name": "RescanSeries", "seriesId": 1})]


@pytest.mark.parametrize("theirs", ["announced", "inCinemas", "released"])
def test_a_film_that_is_only_in_the_cinema_waits(films, theirs):
    async def go(w):
        w.theirs.add(1, 11, "Winter Timetable", minimumAvailability=theirs)            # in the cinema for a month, no other date known
        a = Arr("movie", w.theirs.movies.values(), qualityprofile=[{"id": 1, "items": []}], **{"config/naming": {}})
        r = Radarr({"url": "http://radarr", "api_key": "x"}, transport=httpx.MockTransport(a))
        w.e.mover.app = lambda: r
        w.browser.rows = [test_films.row(f"Winter.Timetable.{test_films.MOVIES[11]['release_date'][:4]}.1080p.BluRay-GRP")]
        job = await move(w, "tmdb:11")
        when = test_films.choose.starts(w.e.every()[0])
        assert when.strftime("%Y-%m-%d") == day(60) and job["done"][0]["why"] == f"Not out at home yet. Thuisbios starts looking on {when.day}-{when.month}-{when.year}."
        await w.e.news()
        await w.e.upkeep()
        await settle(w.e)
        assert test_films.taken(w) == [] and w.e.every()[0]["monitored"] and not w.e.due()
    asyncio.run(go(films))

"""Series that TVmaze numbers differently, or doesn't have: Sonarr's list is taken over and kept. Behind the real connector."""
import asyncio

import httpx
import pytest

from server.connectors.arr import Sonarr
from server.series import kept, numbering
from tests import test_series
from tests.test_moving import Arr, followed, move
from tests.test_series import SHOWS, day, grabbed, have, row, run, settle, show, stamp, video

w = test_series.w


def adding(test):
    """With shows of its own at TVmaze."""
    def go(w, monkeypatch):
        asyncio.run(test(w, monkeypatch))
    go.__name__ = test.__name__
    return go


def season(n, count, start, title="Story", first=1):
    """One episode a week, with titles that say which part of which story it is."""
    return [{"season": n, "number": i, "name": f"{title} {chr(96 + n)}{chr(96 + i)}", "airdate": day(start + 7 * (i - first)), "airstamp": stamp(start + 7 * (i - first)), "runtime": 22}
            for i in range(first, first + count)]


def theirs(eps, have_files=()):
    """The same list as Sonarr gives it; have_files: (season, number) → file id."""
    have_files = dict(have_files)
    return [{"id": 100 * e["season"] + e["number"], "seasonNumber": e["season"], "episodeNumber": e["number"], "title": e["name"], "airDate": e["airdate"], "airDateUtc": e["airstamp"],
             "monitored": True, "hasFile": (e["season"], e["number"]) in have_files, "episodeFileId": have_files.get((e["season"], e["number"]), 0)} for e in eps]


def sonarr(w, episodes, records=(), title="Workshop", tvdb=2000, status="ended", **more):
    x = {"id": 7, "tvdbId": tvdb, "title": title, "path": f"/tv/{title}", "seriesType": "standard", "monitored": True, "qualityProfileId": 4, "status": status, "year": 2021,
         "seasons": [], "statistics": {}, "overview": "From Sonarr.", "alternateTitles": [{"title": "The Other Name"}]} | more
    w.a = Arr("series", [x], qualityprofile=[{"id": 4, "items": [{"allowed": True, "quality": {"resolution": 1080}}]}],
              episode=lambda q: episodes, episodefile=list(records))
    c = Sonarr({"url": "http://sonarr", "api_key": "x"}, transport=httpx.MockTransport(w.a))
    w.e.mover.app = lambda: c
    return c


def tree(w):
    return {str(p.relative_to(w.root)): p.read_bytes() for p in w.root.rglob("*") if p.is_file()}


def codes(w, id):
    return sorted((e["season"], e["number"]) for e in w.e.parts(id))


def full(seasons):
    return sorted((n, i) for n, count in seasons.items() for i in range(1, count + 1))


@adding
async def test_one_season_against_two(w, monkeypatch):
    """Sonarr has two seasons of six, TVmaze one of twelve."""
    ours = season(1, 12, -200)
    monkeypatch.setitem(SHOWS, 20, (show(20, 2000, "Workshop"), ours, []))
    split = season(1, 6, -200) + [e | {"season": 2, "number": e["number"] - 6} for e in ours[6:]]
    for e in split:
        video(w.root / f"Workshop/Season {e['season']}", f"Workshop - S{e['season']:02}E{e['number']:02} - {e['name']} WEBDL-1080p.mkv")
    before = tree(w)
    sonarr(w, theirs(split, {(e["season"], e["number"]): 1 for e in split}))
    job = await move(w, "tvdb:2000")
    assert job["done"] == [{"title": "Workshop", "why": "Where TVmaze counts differently, Thuisbios took over Sonarr's numbering."}], job
    s, = w.e.every()
    assert s["monitored"] and not s["warning"] and codes(w, s["id"]) == full({1: 6, 2: 6}) == sorted(have(w, s["id"]))
    assert have(w, s["id"])[2, 1]["path"].startswith("Workshop/Season 2/Workshop - S02E01")
    assert tree(w) == before
    # neither the daily round nor a look at the files brings TVmaze's season back
    await w.e.refresh(s["id"])
    await w.e.look_at_files(s["id"])
    assert codes(w, s["id"]) == full({1: 6, 2: 6}) and len(have(w, s["id"])) == 12 and tree(w) == before and not grabbed(w)
    # and it goes back the way it came
    assert (await move(w, "tvdb:2000", action="back"))["done"] and followed(w.a)["Workshop"] and tree(w) == before


@adding
async def test_only_the_seasons_that_differ(w, monkeypatch):
    """The first season has three episodes more at Sonarr. The second is the same, is still followed at TVmaze, and a new third one comes."""
    first, second = season(1, 9, -300), season(2, 6, -100)
    ours = first[:6] + second
    monkeypatch.setitem(SHOWS, 20, (show(20, 2000, "Workshop"), ours, []))
    sonarr(w, theirs(first + second), status="continuing")
    job = await move(w, "tvdb:2000")
    assert job["done"][0]["why"] == "Where TVmaze counts differently, Thuisbios took over Sonarr's numbering.", job
    id = w.e.every()[0]["id"]
    assert codes(w, id) == full({1: 9, 2: 6}) and w.e.kept_of(2000)["own"] == [0, 1]
    ours += season(2, 1, -51, first=7) + season(3, 2, -5)
    await w.e.refresh(id)
    assert codes(w, id) == full({1: 9, 2: 7, 3: 2})


@adding
async def test_the_last_season_of_a_running_series(w, monkeypatch):
    monkeypatch.setitem(SHOWS, 20, (show(20, 2000, "Workshop"), season(1, 8, -300) + season(2, 5, -100), []))
    sonarr(w, theirs(season(1, 8, -300) + season(2, 8, -100)), status="continuing")
    why = (await move(w, "tvdb:2000"))["done"][0]["why"]
    assert why.endswith("New episodes of season 2 may not show up by themselves."), why


def test_a_split_old_season_is_not_a_new_one():
    data = kept.take(theirs(season(1, 12, -200)), {1}, day(0))
    ours = [{"season": e["season"], "number": e["number"], "date": e["airdate"]} for e in season(1, 6, -200) + season(2, 6, -158)]
    assert [(e["season"], e["number"]) for e in kept.merge(ours, data)] == [(1, n) for n in range(1, 13)]
    later = [{"season": 2, "number": 1, "date": day(30)}]
    assert [(e["season"], e["number"]) for e in kept.merge(later, data)][-1] == (2, 1)


def test_which_seasons_differ():
    a, b, c = season(1, 6, -300), season(2, 6, -200), season(3, 6, -100)
    rows = lambda eps: [{"season": e["season"], "number": e["number"], "title": e["name"], "date": e["airdate"]} for e in eps]
    assert numbering.differing(rows(a + b + c), rows(a + b + c), day(0)) == set()
    assert numbering.differing(rows(a + b[:5] + c), rows(a + b + c), day(0)) == {2}
    assert numbering.differing(rows(a + b + season(2, 1, -150, first=7) + c), rows(a + b + c), day(0)) == {2}
    assert numbering.differing(rows(a + b), rows(a + b + c), day(0)) == {3}
    swapped = [a[1] | {"number": 1}, a[0] | {"number": 2}, *a[2:]]
    assert numbering.differing(rows(swapped + b + c), rows(a + b + c), day(0)) == {1}


@run
async def test_not_at_tvmaze(w):
    eps = season(1, 3, -200)
    f = video(w.root / "Workshop/Season 1", "Workshop - S01E01 - Story aa WEBDL-1080p.mkv")
    before = tree(w)
    sonarr(w, theirs(eps, {(1, 1): 1}), imdbId="tt1")
    job = await move(w, "tvdb:2000")
    assert job["done"][0]["why"] == "TVmaze doesn't have it, so Thuisbios keeps Sonarr's list of episodes.", job
    s, = w.e.every()
    assert s["maze"] == 0 and s["ended"] and s["overview"] == "From Sonarr." and s["names"] == ["The Other Name"] and s["monitored"]
    assert codes(w, s["id"]) == full({1: 3}) and list(have(w, s["id"])) == [(1, 1)] and w.e.imdb_kept(s) == "tt1"
    await w.e.refresh(s["id"])
    assert codes(w, s["id"]) == full({1: 3}) and tree(w) == before
    w.browser.rows = [row("Workshop.S01E02.1080p.WEB-DL-GRP")]
    await w.e.news()
    assert grabbed(w) == ["Workshop.S01E02.1080p.WEB-DL-GRP"]
    # removed, and added again when Sonarr is gone
    w.e.mover.app = lambda: None
    await w.e.remove(s["id"], False)
    assert [t.ref for t in await w.e.lookup("workshop")] == ["tvdb:2000"]
    title, listed = await w.e.preview("tvdb:2000")
    assert title.title == "Workshop" and len(listed) == 3
    id = await test_series.add(w, 2000)
    assert codes(w, id) == full({1: 3}) and list(have(w, id)) == [(1, 1)] and w.e.one(id)["path"] == "Workshop" and f.exists()


@adding
async def test_found_by_its_name(w, monkeypatch):
    eps = season(1, 3, -200)
    other = [e | {"airdate": day(-2000), "name": "Else"} for e in eps]
    monkeypatch.setitem(SHOWS, 20, (show(20, 0, "Workshop", 2021), other, []))              # the same name, another show
    monkeypatch.setitem(SHOWS, 21, (show(21, None, "Workshop", 2021), eps, []))
    sonarr(w, theirs(eps), title="Workshop (2021)")
    job = await move(w, "tvdb:2000")
    assert job["done"] == [{"title": "Workshop (2021)", "why": ""}], job
    s, = w.e.every()
    assert s["maze"] == 21 and s["tvdb"] == 2000 and codes(w, s["id"]) == full({1: 3})
    w.e.mover.app = lambda: None
    await w.e.remove(s["id"], False)
    assert [t.ref for t in await w.e.lookup("Workshop")] == ["tvdb:2000"]
    assert w.e.one(await test_series.add(w, 2000))["maze"] == 21


@adding
async def test_names_that_cannot_be_read(w, monkeypatch):
    eps = season(1, 3, -200)
    monkeypatch.setitem(SHOWS, 20, (show(20, 2000, "Workshop"), eps, []))
    one = video(w.root / "Workshop", "workshop.one.the.beginning.mkv")
    two = video(w.root / "Workshop", "workshop.two.and.three.mkv")
    before = tree(w)
    records = [{"id": 11, "relativePath": one.name, "quality": {"quality": {"name": "Bluray-720p"}}, "releaseGroup": "GRP", "languages": [{"name": "English"}]},
               {"id": 12, "relativePath": two.name, "quality": {"quality": {"name": "Bluray-1080p"}}}]
    sonarr(w, theirs(eps, {(1, 1): 11, (1, 2): 12, (1, 3): 12}), records)
    job = await move(w, "tvdb:2000")
    assert job["done"] == [{"title": "Workshop", "why": "Files that Sonarr matched to their episode: 2."}], job
    s, = w.e.every()
    got = have(w, s["id"])
    assert {k: (v["path"], v["quality"]) for k, v in got.items()} == {(1, 1): (f"Workshop/{one.name}", "Bluray720p"), (1, 2): (f"Workshop/{two.name}", "Bluray1080p"),
                                                                    (1, 3): (f"Workshop/{two.name}", "Bluray1080p")}
    assert got[1, 1]["group"] == "GRP" and not w.e.doubles()
    # a later look keeps them, also after a restart, and nothing is fetched again
    w.e.mover.app = lambda: None
    await w.e.look_at_files(s["id"])
    await w.e.news()
    assert len(have(w, s["id"])) == 3 and not grabbed(w) and tree(w) == before


@adding
async def test_an_ordinary_series_keeps_nothing(w, monkeypatch):
    eps = season(1, 3, -200)
    monkeypatch.setitem(SHOWS, 20, (show(20, 2000, "Workshop"), eps, []))
    sonarr(w, theirs(eps))
    assert (await move(w, "tvdb:2000"))["done"] == [{"title": "Workshop", "why": ""}]
    assert not w.store.all("SELECT * FROM series_kept")


@adding
async def test_what_still_does_not_fit_leaves_nothing_behind(w, monkeypatch):
    monkeypatch.setitem(SHOWS, 20, (show(20, 2000, "Workshop"), season(1, 12, -200), []))
    video(w.root / "Workshop/Season 1", "something.else.mkv")
    before = tree(w)
    sonarr(w, theirs(season(1, 6, -200) + season(2, 6, -158), {(1, 1): 5}), [{"id": 5, "relativePath": "not/here.mkv"}])
    job = await move(w, "tvdb:2000")
    assert "doesn't recognise" in job["left"][0]["why"] and not w.e.every() and tree(w) == before and followed(w.a)["Workshop"]


def special(eps):
    """TVmaze calls the last one a special."""
    return eps[:-1] + [eps[-1] | {"number": None}]


@adding
async def test_found_by_name_when_tvmaze_has_one_as_a_special(w, monkeypatch):
    eps = season(1, 5, -200)
    monkeypatch.setitem(SHOWS, 20, (show(20, None, "Workshop"), special(eps), []))
    files_ = {(1, n): 1 for n in range(1, 6)}
    for n in range(1, 6):
        video(w.root / "Workshop/Season 1", f"Workshop - S01E0{n} - {eps[n - 1]['name']} WEBDL-1080p.mkv")
    before = tree(w)
    sonarr(w, theirs(eps, files_))
    job = await move(w, "tvdb:2000")
    assert job["done"][0]["why"] == "Where TVmaze counts differently, Thuisbios took over Sonarr's numbering.", job
    s, = w.e.every()
    assert s["maze"] == 20 and codes(w, s["id"]) == full({1: 5}) == sorted(have(w, s["id"])) and tree(w) == before
    await w.e.refresh(s["id"])
    assert codes(w, s["id"]) == full({1: 5})


@adding
async def test_linked_later(w, monkeypatch):
    eps = season(1, 5, -200)
    video(w.root / "Workshop/Season 1", "Workshop - S01E05 - Story ae WEBDL-1080p.mkv")
    before = tree(w)
    sonarr(w, theirs(eps, {(1, 5): 1}))
    await move(w, "tvdb:2000")
    s, = w.e.every()
    assert s["maze"] == 0
    w.e.mover.app = lambda: None                    # Sonarr is off
    await w.e.look_again(s["id"])
    assert w.e.one(s["id"])["maze"] == 0
    # TVmaze gets it; the upkeep finds it within half a day
    monkeypatch.setitem(SHOWS, 20, (show(20, None, "Workshop"), special(eps), []))
    w.store.run("UPDATE series SET refreshed=refreshed-50000")
    ids = [e["id"] for e in w.e.parts(s["id"])]
    await w.e.upkeep()
    await settle(w.e)
    assert w.e.one(s["id"])["maze"] == 20 and w.e.kept_of(2000)["own"] == [0, 1]
    assert [e["id"] for e in w.e.parts(s["id"])] == ids and list(have(w, s["id"])) == [(1, 5)] and tree(w) == before and not grabbed(w)
    assert "Found at TVmaze" in [x["what"] for x in w.e.log()]


@adding
async def test_another_show_of_that_name_is_not_linked(w, monkeypatch):
    sonarr(w, theirs(season(1, 5, -200)))
    await move(w, "tvdb:2000")
    s, = w.e.every()
    monkeypatch.setitem(SHOWS, 20, (show(20, None, "Workshop"), season(1, 5, -900, "Other"), []))
    await w.e.look_again(s["id"])
    assert w.e.one(s["id"])["maze"] == 0

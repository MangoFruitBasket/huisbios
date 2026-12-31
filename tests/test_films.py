"""The film engine against stand-ins for TMDB, Radarr, the indexers and the downloaders."""
import asyncio
import json
import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest

from server.connectors import ConnectorError
from server.connectors.arr import Radarr
from server.films import choose, files, info
from server.films.engine import FIRST, BuiltinFilms
from server.players import Players
from server.searches import News
from server.posters import Posters
from server.series import files as shared
from server.series import names
from server.stats import Stats, record
from server.store import Store
from tests.test_series import Browser, Client, day, run, settle, stamp, texts

GB = 1024 ** 3
PNG = b"\x89PNG\r\n\x1a\n" + b"x" * 50


def movie(id, title, year, cinema=None, digital=None, disc=None, **kw):
    kinds = ((3, cinema), (4, digital), (5, disc))
    return {"id": id, "title": title, "original_title": title, "release_date": cinema or digital or f"{year}-06-01", "runtime": 120, "overview": "An invented film.", "poster_path": f"/{id}.jpg", "original_language": "en",
            "imdb_id": f"tt{id:07}", "belongs_to_collection": None, "alternative_titles": {"titles": []}, "translations": {"translations": []},
            "release_dates": {"results": [{"iso_3166_1": "NL", "release_dates": [{"type": k, "release_date": f"{d}T00:00:00.000Z"} for k, d in kinds if d]}]}} | kw


Y = int(day(0)[:4])
SET = {"id": 77, "name": "Tide Collection"}
MOVIES = {m["id"]: m for m in [
    movie(10, "Paper Harbour", 2019, "2019-03-01", "2019-06-01", "2019-07-01", alternative_titles={"titles": [{"title": "Porto di Carta"}]}),
    movie(11, "Winter Timetable", int(day(-30)[:4]), day(-30)), movie(12, "Copper Sky", 2011, "2011-05-01", None, "2011-09-01"),
    movie(13, "Low Tide", 2010, "2010-01-01", "2010-04-01", belongs_to_collection=SET), movie(14, "High Tide", 2013, "2013-01-01", "2013-04-01", belongs_to_collection=SET),
    movie(15, "Spring Tide", int(day(200)[:4]), day(200), belongs_to_collection=SET), movie(16, "Harbor 2049", 2017, "2017-10-01", "2018-01-01"), movie(17, "Harbor", 1982, "1982-06-01", None, "1999-01-01"),
    movie(18, "La Marée", 2015, "2015-01-01", "2015-05-01", original_language="fr", original_title="La Marée")]}


class Web:
    down, bad, asked = False, False, 0

    def __call__(self, r):
        self.asked += 1
        p = r.url.path.removeprefix("/3")
        if self.down:
            raise httpx.ConnectError("down")
        if "image" in r.url.host:
            return httpx.Response(200, content=PNG)
        if self.bad:
            return httpx.Response(401)
        if p == "/configuration":
            return httpx.Response(200 if r.url.params.get("api_key") == "k" * 32 else 401, json={})
        if p == "/search/movie":
            brief = [{k: m[k] for k in ("id", "title", "original_title", "release_date", "overview", "poster_path", "original_language")} for m in MOVIES.values() if r.url.params["query"].lower() in m["title"].lower()]
            return httpx.Response(200, json={"results": brief})
        if p.startswith("/collection/"):
            return httpx.Response(200, json=SET | {"parts": [m for m in MOVIES.values() if m["belongs_to_collection"]]})
        m = MOVIES.get(int(p.rsplit("/", 1)[1]))
        return httpx.Response(200, json=m) if m else httpx.Response(404)


class FakeRadarr:
    """Behind the real connector. Writing to it is a mistake."""
    def __init__(self):
        self.movies, self.history, self.off, self.queue = {}, [], False, []
        self.collections = [{"tmdbId": 77, "title": "Tide Collection", "monitored": True, "qualityProfileId": 1, "movies": [{"tmdbId": 13}, {"tmdbId": 14}]}]

    def add(self, id, tmdb, folder, file=None, **kw):
        m = MOVIES[tmdb]
        self.movies[id] = {"id": id, "tmdbId": tmdb, "title": m["title"], "year": int(m["release_date"][:4]), "path": f"/movies/{folder}", "hasFile": bool(file), "monitored": True, "isAvailable": True, "qualityProfileId": 1,
                           "minimumAvailability": "released", "movieFile": {"quality": {"quality": {"name": "Bluray-720p"}}, "qualityCutoffNotMet": False}} | kw

    def __call__(self, r):
        if self.off:
            raise httpx.ConnectError("down")
        assert r.method == "GET" or r.url.path.startswith("/api/v3/command"), r
        p = r.url.path.removeprefix("/api/v3/")
        quality = [{"allowed": True, "quality": {"name": "Bluray-1080p", "resolution": 1080}}]
        return httpx.Response(200, json={"movie": [*self.movies.values()], "qualityprofile": [{"id": 1, "name": "HD", "upgradeAllowed": True, "items": quality}], "collection": self.collections, "queue": {"records": self.queue},
                                         "config/naming": {"renameMovies": True, "standardMovieFormat": "{Movie Title} ({Release Year}) {edition-{Edition Tags}} {[Quality Full]}{-Release Group}", "movieFolderFormat": "{Movie Title} ({Release Year})"},
                                         "history/since": self.history, "calendar": [], "wanted/missing": {"totalRecords": 0, "records": []}, "command": {}}[p])


class FilmClient(Client):
    async def ask(self, method, path, **kw):
        if method == "POST" and path != "/sweep":
            assert kw["json"]["place"] == "film"
            kw["json"]["place"] = "series"
            out = await super().ask(method, path, **kw)
            j = self.jobs[out[self.id]]
            j.update(folder="Movie Downloads", result=j["result"].replace("TV Downloads", "Movie Downloads"))
            return out
        return await super().ask(method, path, **kw)


class Finder(Browser):
    async def find(self, source, query, category, protocol):
        assert category == "films"
        self.asked.append(query)
        words = query.lower().split()[:1]
        return [r for r in self.rows if r["protocol"] == protocol and all(x in r["title"].lower() for x in words)], []


def row(title, gb=8.0, protocol="usenet", seeds=20, **kw):
    return {"title": title, "size": int(gb * GB), "protocol": protocol, "seeds": seeds if protocol == "torrent" else None, "leeches": 0, "source": "Test", "date": stamp(-3), **kw}


@pytest.fixture
def w(tmp_path, monkeypatch):
    monkeypatch.setenv("DOWNLOADS", str(tmp_path / "downloads"))
    monkeypatch.setenv("CONFIG_DIR", str(tmp_path / "config"))
    w = type("World", (), {})()
    w.root, w.down = tmp_path / "films", tmp_path / "downloads"
    (w.root / "Other").mkdir(parents=True)
    w.browser, w.vpn, w.nzb, w.web, w.theirs, w.told = Finder(), FilmClient("hash"), FilmClient("id"), Web(), FakeRadarr(), []
    w.store = Store(tmp_path / "config")
    w.store.put("film_mode", "on")
    w.store.put("tmdb", {"api_key": "k" * 32})
    w.radarr = Radarr({"url": "http://radarr", "api_key": "x"}, transport=httpx.MockTransport(w.theirs))
    w.e = BuiltinFilms(w.store, w.browser, w.vpn, w.nzb, lambda: w.radarr, str(w.root), w.told.append)
    w.e.info.web = w.e.posters.web = httpx.AsyncClient(transport=httpx.MockTransport(w.web))
    real = asyncio.sleep
    monkeypatch.setattr(asyncio, "sleep", lambda s, *a: real(0))
    return w


async def add(w, tmdb, **kw):
    id = await w.e.add(f"tmdb:{tmdb}", **kw)
    await settle(w.e)
    return id


def video(path: Path, gb=6.0):
    """Looks large, and takes no space."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as f:
        f.truncate(int(gb * GB))
    return path


async def round_(w):
    await w.e.follow_downloads()
    await w.e.clear_up()
    await settle(w.e)


def taken(w):
    return [j["name"] for c in (w.nzb, w.vpn) for j in c.jobs.values()]


def film(tmdb, **kw):
    f = asyncio.run(_details(tmdb))
    return f | {"id": FIRST, "profile": 4, "start": "digital", "edition": "", "wanted_language": "", "monitored": 1, "upgrade": 1, "file": None} | kw


async def _details(tmdb):
    i = info.Films(type("S", (), {"get": lambda *a: {"api_key": "k"}})())
    i.web = httpx.AsyncClient(transport=httpx.MockTransport(Web()))
    return await i.details(tmdb)


def judged(f, title, gb=8.0, **kw):
    r = row(title, gb, **kw)
    hit = choose.match(r, [f])
    return choose.judge(r, f, hit and hit[1], blocked=lambda r: False, busy=False)


# ---- reading names
@pytest.mark.parametrize("title, fits", [
    ("Paper.Harbour.2019.1080p.BluRay.x264-GRP", True), ("Paper Harbour (2019) [1080p] [WEBRip]", True), ("[ www.Site.org ] - Paper.Harbour.2019.1080p.WEB.H264-GRP", True), ("Porto.di.Carta.2019.ENG.1080p.BluRay-GRP", True),
    ("Porto.di.Carta.AKA.Paper.Harbour.2019.1080p.BluRay-GRP", True), ("Paper.Harbour.EXTENDED.2019.1080p.BluRay-GRP", True), ("Paper.Harbour.2018.1080p.BluRay-GRP", False), ("Paper.Harbour.2.2019.1080p.BluRay-GRP", False),
    ("Paper.Harbour.1080p.BluRay-GRP", False), ("The.Making.of.Paper.Harbour.2019.1080p-GRP", False), ("Paper.Harbour.2019.S01E02.1080p.WEB-GRP", False)])
def test_which_film(title, fits):
    assert bool(choose.match(row(title), [film(10)])) == fits


def test_numbers_in_a_title():
    films = [film(16), film(17)]
    which = lambda t, **kw: (m := choose.match(row(t, **kw), films)) and m[0]["title"]
    assert which("Harbor.2049.2017.1080p.BluRay-GRP") == "Harbor 2049" and which("Harbor.1982.1080p.BluRay-GRP") == "Harbor" and which("Harbor.2049.1080p.BluRay-GRP") is None
    assert which("Harbor.1982.1080p.BluRay-GRP", imdb="tt0000017") == "Harbor" and which("Harbor.1982.1080p.BluRay-GRP", imdb="999") is None


@pytest.mark.parametrize("rest, why", [
    ("1080p.BluRay.x264-GRP", ""), ("1080p.WEB-DL.DDP5.1.H.264-GRP", ""), ("720p.WEBRip.x264-GRP", ""), ("REMASTERED.1080p.BluRay-GRP", ""), ("MULTi.1080p.WEB.H264-GRP", ""), ("NORDiC.1080p.WEB.H264-GRP", ""),
    ("HDCAM.x264-GRP", "cinema"), ("1080p.TS.x264-GRP", "cinema"), ("TELESYNC.1080p-GRP", "cinema"), ("DVDSCR.x264-GRP", "cinema"), ("1080p.HDTS.x264-GRP", "cinema"), ("CAMRip-GRP", "cinema"),
    ("3D.1080p.BluRay.Half-SBS-GRP", "3D"), ("1080p.BluRay.H-OU-GRP", "3D"), ("COMPLETE.BLURAY-GRP", "disc"), ("480p.DVDRip-GRP", "doesn't fit"), ("2160p.WEB-DL.HEVC-GRP", "doesn't fit"),
    ("GERMAN.1080p.BluRay-GRP", "German"), ("1080p.HC.WEBRip-GRP", "part of the picture"), ("x264-GRP", "")])
def test_what_is_refused(rest, why):
    c = judged(film(10), "Paper.Harbour.2019." + rest, 5.0)
    if rest == "x264-GRP":
        assert c.why
    else:
        assert any(why in x for x in c.why) if why else c.ok, c.why


def test_sizes():
    f = film(10)
    name = "Paper.Harbour.2019.{}.WEB-DL.H264-GRP".format
    assert judged(f, name("1080p"), 9.9).ok and not judged(f, name("1080p"), 10.5).ok and not judged(f, name("1080p"), .3).ok
    f = film(10, profile=6, runtime=150)
    assert judged(f, name("2160p"), 29.9).ok and not judged(f, name("2160p"), 30.5).ok
    assert not judged(f, "Paper.Harbour.2019.2160p.BluRay.REMUX-GRP", 60).ok


def test_dates():
    at = lambda f: (s := choose.starts(f)) and s.strftime("%Y-%m-%d")
    assert at(film(10)) == "2019-06-01" and at(film(10, start="cinema")) == "2019-03-01" and at(film(12)) == "2011-09-01"
    assert at(film(11)) == day(60) and not choose.started(film(11)) and choose.started(film(11, start="cinema")) and choose.started(film(11, start="now"))
    assert at(film(11, wait=120)) == day(90) and at(film(11, wait=400)) == day(370) and at(film(10, wait=400)) == "2019-06-01"
    assert at(film(17)) == "1983-06-01"          # long ago: not only from the day of a new disc
    assert at(film(10, digital=None, disc=None, cinema=None)) is None


def test_editions():
    e = lambda t: choose.editions(t)
    assert e("EXTENDED.1080p") == {"extended"} and e("Directors.Cut.1080p") == {"director"} and e("IMAX.2160p") == {"imax"} and e("Theatrical.Cut.1080p") == set() and e("DC.1080p") == {"director"} and e("Unrated.1080p") == {"other"}
    f = film(10, edition="extended")
    names_ = ["Paper.Harbour.2019.1080p.BluRay-GRP", "Paper.Harbour.2019.EXTENDED.720p.WEB-DL-GRP"]
    assert max((judged(f, n, 4) for n in names_), key=lambda c: c.score).row["title"] == names_[1]
    have = lambda **kw: {"path": "x", "quality": "Bluray1080p", "editions": [], "subs": []} | kw
    # the normal one was taken first, and makes room for the one that was chosen
    assert judged(film(10, edition="extended", file=have()), names_[1], 4).ok
    assert not judged(film(10, edition="extended", file=have(editions=["extended"], quality="HDTV720p")), names_[0]).ok
    assert not judged(film(10, file=have()), names_[1], 4).ok and not judged(film(10, edition="theatrical", file=have()), names_[1], 4).ok
    # better until the chosen quality is there
    assert judged(film(10, file=have(quality="WEBDL720p")), names_[0]).ok and not judged(film(10, file=have(quality="HDTV1080p")), names_[0]).ok
    assert not judged(film(10, upgrade=0, file=have(quality="WEBDL720p")), names_[0]).ok


def test_names_like_radarr():
    f, q = film(10), names.quality("Paper.Harbour.2019.PROPER.1080p.BluRay.x264-GRP")
    assert files.folder_name(f) == "Paper Harbour (2019)" and files.file_name(f, q) == "Paper Harbour (2019) Bluray-1080p Proper"
    form = "{Movie Title} ({Release Year}) {edition-{Edition Tags}} {[Quality Full]}{[MediaInfo VideoCodec]}{-Release Group}"
    assert files.file_name(f, q, "GRP", "Extended", form=form) == "Paper Harbour (2019) {edition-Extended} [Bluray-1080p Proper]-GRP"
    assert files.file_name(f, q, "", "", form=form) == "Paper Harbour (2019) [Bluray-1080p Proper]"
    assert files.file_name(f, q, form="{Movie.Title}.{Release.Year}.{Quality.Title}") == "Paper.Harbour.2019.Bluray-1080p" and files.file_name(f, q, source="Some.Name-GRP", form="{Original Filename}") == "Some.Name-GRP"
    assert files.folder_name(f | {"title": "The A/B: Part?"}, "{Movie TitleThe} ({Release Year}) {tmdb-{TmdbId}}") == "A+B - Part, The (2019) {tmdb-10}"
    assert files.folder_name(f | {"title": "..", "year": None}, "{Movie Title}") not in ("", ".", "..")


# ---- the engine
@run
async def test_from_adding_to_filing(w):
    w.browser.rows = [row("Paper.Harbour.2019.1080p.WEB-DL.H264-GRP"), row("Paper.Harbour.2019.1080p.BluRay.x264-GRP"), row("Paper.Harbour.2019.1080p.BluRay.x264-BIG", 40), row("Paper.Harbour.2019.CAM.x264-GRP", 2)]
    id = await add(w, 10)
    assert id >= FIRST and taken(w) == ["Paper.Harbour.2019.1080p.BluRay.x264-GRP"]
    t = (await w.e.titles())[0]
    assert (t.state, t.ref, t.poster.startswith("/posters/film-10-")) == ("wanted", "tmdb:10", True)
    q = (await w.e.queue())[0]
    assert (q.title_id, q.label) == (id, "Paper Harbour (2019)")
    folder = w.down / "NzbDownloads/Movie Downloads/Paper.Harbour.2019.1080p.BluRay.x264-GRP"
    video(folder / "abcdef.mkv")
    video(folder / "Sample/abcdef-sample.mkv", .05)
    video(folder / "Featurettes/making of.mkv", 1)
    texts(folder, "Subs/2_English.srt", "Subs/3_Dutch.srt")
    w.nzb.jobs["job0"].update(state="done", done=100)
    await round_(w)
    at = w.root / "Paper Harbour (2019)"
    assert sorted(p.name for p in at.iterdir()) == [f"Paper Harbour (2019) Bluray-1080p.{x}" for x in ("en.srt", "mkv", "nl.srt")]
    assert w.nzb.cleaned == ["Paper.Harbour.2019.1080p.BluRay.x264-GRP"] and w.told == ["film"]
    assert (await w.e.titles())[0].state == "available" and w.e.one(id)["file"]["subs"] == ["en", "nl"]
    # the history says why it was this one, and what came with it
    why = history(w)[0]
    assert why["verdict"] == "unknown" and why["how"] == "itself" and (why["found"], why["suitable"], why["told"]) == (4, 2, 0)
    assert [(x["title"], x["behind"]) for x in why["others"]] == [("Paper.Harbour.2019.1080p.WEB-DL.H264-GRP", "source")] and len(why["refused"]) == 2 and all(x["why"] for x in why["refused"])
    assert why["came"] == {"text": ["en", "nl"], "pictures": [], "unnamed": False, "unread": True}
    # nothing more is wanted, until another quality is chosen
    w.browser.rows.append(row("Paper.Harbour.2019.2160p.WEB-DL.HEVC-GRP", 18))
    await w.e.news()
    assert not w.nzb.jobs
    await w.e.change(id, profile=6)
    await settle(w.e)
    assert taken(w) == ["Paper.Harbour.2019.2160p.WEB-DL.HEVC-GRP"]
    video(w.down / "NzbDownloads/Movie Downloads/Paper.Harbour.2019.2160p.WEB-DL.HEVC-GRP/x.mkv", 17)
    w.nzb.jobs["job0"].update(state="done")
    await round_(w)
    assert [p.name for p in at.iterdir()] == ["Paper Harbour (2019) WEBDL-2160p.mkv"]
    found = await w.e.in_bin()
    assert len(found) == 1 and found[0]["subtitles"] == 2 and round((found[0]["until"] - found[0]["since"]) / 86400) == 7
    old = [p for p in (w.root / shared.RECYCLE).rglob("*") if p.is_file()]
    for p in old:
        os.utime(p, (time.time() - 8 * 86400,) * 2)
    await w.e.upkeep()
    assert not any(p.exists() for p in old) and "Deleted from the bin after 7 days: 3" in [x["what"] for x in w.e.log()]


def history(w) -> list[dict]:
    """Why each download in the history was taken, the newest first."""
    s = Stats(w.store)
    return [s.why(x["id"])["pick"] for x in s.downloads("film")["rows"] if x["explained"]]


@run
async def test_the_subtitle_preference_made_the_difference(w):
    plain, subbed = "Paper.Harbour.2019.1080p.BluRay.x264-ONE", "Paper.Harbour.2019.1080p.BluRay.x264-TWO"
    w.browser.rows = [row(plain), row(subbed, subs=["Dutch", "English"])]
    await add(w, 10)
    why = history(w)[0]
    assert taken(w) == [subbed] and why["verdict"] == "preference" and why["instead"]["title"] == plain
    assert why["picked"]["subs"]["listed"] == ["nl", "en"] and [(x["title"], x["behind"]) for x in why["others"]] == [(plain, "both")]


@run
async def test_the_picture_decided_and_the_subtitles_came_along(w):
    better, subbed = "Paper.Harbour.2019.1080p.BluRay.x264-GRP", "Paper.Harbour.2019.720p.BluRay.NL.Subs-GRP"
    w.browser.rows = [row(subbed, 4), row(better, subs=["Dutch"])]
    await add(w, 10)
    why = history(w)[0]
    assert taken(w) == [better] and why["verdict"] == "same" and why["instead"] is None
    assert [(x["title"], x["behind"]) for x in why["others"]] == [(subbed, "quality")]


@run
async def test_subtitles_go_before_bluray_or_web(w):
    """Sieb, 31 Dec: a Spanish "Bluray" without anything known about subtitles beat WEB releases with Dutch and English."""
    bluray, web = "Paper.Harbour.2019.1080p.BluRay.x264-ONE", "Paper.Harbour.2019.1080p.WEB-DL.H264-TWO"
    w.browser.rows = [row(bluray), row(web, subs=["Dutch", "English"])]
    await add(w, 10)
    why = history(w)[0]
    assert taken(w) == [web] and why["verdict"] == "preference" and why["instead"]["title"] == bluray
    assert [(x["title"], x["behind"]) for x in why["others"]] == [(bluray, "both")] and why["order"] == ["quality", "both", "dutch", "other", "english", "source"]


@run
async def test_bluray_first_when_the_owner_wants_that(w):
    bluray, web = "Paper.Harbour.2019.1080p.BluRay.x264-ONE", "Paper.Harbour.2019.1080p.WEB-DL.H264-TWO"
    w.store.put("film_bluray_first", True)
    w.browser.rows = [row(bluray), row(web, subs=["Dutch", "English"])]
    await add(w, 10)
    why = history(w)[0]
    assert taken(w) == [bluray] and why["verdict"] == "unknown"
    assert [(x["title"], x["behind"]) for x in why["others"]] == [(web, "source")] and why["order"] == ["quality", "both", "dutch", "other", "english"]


def test_what_counts_as_the_same_picture():
    first = lambda *titles: max(titles, key=lambda n: choose.wishes({"title": n}, names.quality(n).name, choose.ORDER))
    web, bluray = "A.1080p.WEB-DL", "A.1080p.BluRay"
    assert first(web, bluray) == bluray and first("A.1080p.WEB-DL.NL.Subs", bluray) == "A.1080p.WEB-DL.NL.Subs"
    # a higher resolution and a recording from TV are not a matter of subtitles
    assert first("A.720p.BluRay.NL.Subs", web) == web and first("A.1080p.HDTV.NL.Subs", web) == web and first("A.1080p.BluRay.NL.Subs", "A.2160p.WEB-DL") == "A.2160p.WEB-DL"
    # MULTi is about sound, so it only counts when the rest is equal
    assert first("A.MULTi.1080p.WEB-DL", bluray) == bluray and first("A.MULTi.1080p.WEB-DL", web) == "A.MULTi.1080p.WEB-DL"


@run
async def test_why_by_hand(w):
    w.browser.rows = [row("Winter.Timetable.{}.1080p.WEB-DL.H264-GRP".format(MOVIES[11]["release_date"][:4]))]
    id = await add(w, 11)
    rows, _ = await w.e.by_hand(id)
    await w.e.grab(rows[0]["guid"], rows[0]["indexer_id"])
    why = history(w)[0]
    assert why["verdict"] == why["how"] == "hand" and not why["others"]


def test_what_another_app_took(tmp_path):
    s = Stats(store := Store(tmp_path))
    record(store, "grab", "film", "A", release="A.2019.NL.Subs.1080p", app="Radarr", job="J")
    record(store, "grab", "film", "B", release="B.2019.1080p")          # from before this was kept
    old, theirs = sorted(s.downloads()["rows"], key=lambda x: x["app"] != "Thuisbios")
    assert theirs["explained"] and not old["explained"]
    assert s.why(theirs["id"])["pick"] is None and s.why(theirs["id"])["subs"]["named"] == ["nl"] and s.why(999) is None


@run
async def test_waits_for_the_release(w):
    w.browser.rows = [row("Winter.Timetable.{}.1080p.WEB-DL.H264-GRP".format(MOVIES[11]["release_date"][:4]))]
    id = await add(w, 11)
    assert not taken(w) and not w.browser.asked and (await w.e.titles())[0].state == "unreleased" and w.e.due() == []
    await w.e.news()
    assert not w.browser.asked
    rows, _ = await w.e.by_hand(id)
    assert len(rows) == 1 and rows[0]["clear"]
    await w.e.change(id, start="now")
    await settle(w.e)
    assert len(taken(w)) == 1


@run
async def test_failure_takes_the_next(w):
    w.browser.rows = [row("Paper.Harbour.2019.1080p.BluRay.x264-ONE"), row("Paper.Harbour.2019.1080p.WEB-DL.H264-TWO", protocol="torrent")]
    id = await add(w, 10)
    w.nzb.jobs["job0"].update(state="failed", message="Too much is missing.")
    await round_(w)
    assert taken(w) == ["Paper.Harbour.2019.1080p.WEB-DL.H264-TWO"] and not w.nzb.jobs
    # a torrent goes on sharing its own files, also after filing
    source = video(w.root / ".huisbios-torrents/Paper.Harbour.2019.1080p.WEB-DL.H264-TWO/film.mkv")
    j = next(iter(w.vpn))
    j.update(state="seeding", done=100, shared=True)
    await round_(w)
    target = w.root / w.e.one(id)["file"]["path"]
    assert source.exists() and target.samefile(source) and w.vpn.jobs and w.e.torrents() == {j["hash"]}
    j["state"] = "done"
    await round_(w)
    assert not w.vpn.jobs and target.exists()
    assert [(x["what"], x["protocol"], x["title"]) for x in w.store.all("SELECT * FROM events")] == [(x, p, "Paper Harbour") for x, p in (("grab", "usenet"), ("failed", "usenet"), ("grab", "torrent"), ("filed", "torrent"))]
    # both were refused or used; asking again lifts that
    assert w.store.all("SELECT release FROM refused_releases") == [{"release": "Paper.Harbour.2019.1080p.BluRay.x264-ONE"}]
    await w.e.want_all(id)
    assert not w.store.all("SELECT release FROM refused_releases")


@run
async def test_downloads_that_are_no_good(w):
    w.browser.rows = [row("Paper.Harbour.2019.1080p.BluRay.x264-ONE")]
    id = await add(w, 10)
    folder = w.down / "NzbDownloads/Movie Downloads/Paper.Harbour.2019.1080p.BluRay.x264-ONE"
    video(folder / "Copper.Sky.2011.1080p.mkv")
    w.nzb.jobs["job0"].update(state="done")
    await round_(w)
    assert w.e.one(id)["file"] is None and "which is another film" in w.store.one("SELECT why FROM refused_releases")["why"] and not w.nzb.jobs
    f = w.e.one(id)
    with pytest.raises(shared.Unusable, match="cut into parts"):
        w.e.the_film([video(folder / "a.cd1.mkv"), video(folder / "a.cd2.mkv")], f)
    with pytest.raises(shared.Unusable, match="several films"):
        w.e.the_film([video(folder / "one.mkv"), video(folder / "two.mkv")], f)
    assert w.e.the_film([video(folder / "one.mkv"), p := video(folder / "Paper.Harbour.2019.mkv")], f) == p


@run
async def test_by_hand(w):
    w.browser.rows = [row("Paper.Harbour.2019.CAM.x264-GRP", 2), row("Paper.Harbour.Some.Fan.Cut.1080p-GRP")]
    id = await add(w, 10)
    assert not taken(w)
    rows, _ = await w.e.by_hand(id)
    assert not any(r["ok"] for r in rows) and [r["clear"] for r in rows] == [True, False]
    await w.e.grab(rows[1]["guid"], 0)
    assert taken(w) == ["Paper.Harbour.Some.Fan.Cut.1080p-GRP"]
    video(w.down / "NzbDownloads/Movie Downloads/Paper.Harbour.Some.Fan.Cut.1080p-GRP/x.mkv")
    w.nzb.jobs["job0"].update(state="done")
    await round_(w)
    assert w.e.one(id)["file"]["manual"]
    w.browser.rows = [row("Paper.Harbour.2019.1080p.BluRay.x264-GRP")]
    await w.e.news()
    assert not taken(w)
    await w.e.remove(id, True)
    assert not (w.root / "Paper Harbour (2019)").exists() and len(await w.e.in_bin()) == 1 and (w.root / "Other").exists()


async def trial(w):
    w.store.put("film_mode", "off")
    video(w.root / "Copper Sky (2011)/Copper Sky.mkv")
    w.theirs.add(1, 12, "Copper Sky (2011)", True)
    w.theirs.add(2, 16, "Harbor 2049 (2017)")
    w.theirs.add(3, 17, "Harbor (1982)", True)            # the file isn't where Radarr says
    await w.e.copy_from(w.radarr)
    await settle(w.e)
    assert w.e.copying["copied"] == 3 and not w.e.copying["skipped"]
    await w.e.switch("trial")


@run
async def test_trial_beside_radarr(w):
    await trial(w)
    sky, harbor, lost = (w.e._film(w.store.one("SELECT * FROM films WHERE tmdb=?", t)) for t in (12, 16, 17))
    assert sky["file"]["quality"] == "Bluray720p" and not sky["upgrade"] and harbor["file"] is None and lost["warning"] and not lost["monitored"]
    w.browser.rows = [row("Harbor.2049.2017.1080p.BluRay-GRP"), row("Paper.Harbour.2019.1080p.BluRay-GRP"), row("Copper.Sky.2011.1080p.BluRay-GRP")]
    # a new film is ours, and really downloaded
    id = await add(w, 10)
    assert taken(w) == ["Paper.Harbour.2019.1080p.BluRay-GRP"]
    # those of Radarr stay there: listed once, and only decided about
    refs = {t.ref: t.id for t in await w.e.titles()}
    assert refs == {"tmdb:10": id, "tmdb:12": 1, "tmdb:16": 2, "tmdb:17": 3}
    await w.e.news()
    assert taken(w) == ["Paper.Harbour.2019.1080p.BluRay-GRP"] and [g["release"] for g in w.store.all("SELECT * FROM film_grabs WHERE state='trial'")] == ["Harbor.2049.2017.1080p.BluRay-GRP"]
    with pytest.raises(ConnectorError, match="already in the library"):
        await w.e.add("tmdb:12")
    await w.e.search_now(2)             # goes to Radarr, and the stand-in refuses everything else that writes
    # what Radarr took is compared
    w.store.put("films_compared", time.time() - 9000)
    w.theirs.history = [{"date": (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat(), "sourceTitle": "Harbor.2049.2017.1080p.BluRay-GRP", "movie": {"tmdbId": 16}}]
    await w.e.upkeep()
    assert "Same choice as Radarr" in [x["what"] for x in w.e.log()]
    w.theirs.off = True
    assert len(await w.e.queue()) == 1          # ours is still shown
    with pytest.raises(ConnectorError):         # but never a list without what Radarr has
        await w.e.titles()


@run
async def test_the_switch_and_back(w):
    await trial(w)
    w.browser.rows = [row("Harbor.2049.2017.1080p.BluRay-GRP"), row("Copper.Sky.2011.1080p.BluRay-GRP")]
    video(w.root / "Harbor 2049 (2017)/h.mkv")                    # Radarr finished it a moment ago
    w.theirs.movies[2]["hasFile"] = True
    w.theirs.add(4, 13, "Low Tide (2010)")                      # and someone added this there
    w.theirs.queue = [{"id": 9, "movieId": 4, "movie": {"title": "Low Tide"}, "title": "x"}]
    await w.e.switch("on")
    await settle(w.e)
    assert {f["title"]: bool(f["file"]) for f in w.e.every(mine=True)} == {"Copper Sky": True, "Harbor": False, "Harbor 2049": True, "Low Tide": False}
    w.browser.rows.append(row("Low.Tide.2010.1080p.BluRay-GRP"))
    await w.e.news()
    await w.e.upkeep()
    assert not taken(w)                         # Radarr is still busy with it, and the rest is there
    w.store.run("UPDATE films SET hold=0")
    await w.e.news()
    assert taken(w) == ["Low.Tide.2010.1080p.BluRay-GRP"]
    w.theirs.off = True
    with pytest.raises(ConnectorError, match="Start it first"):
        await w.e.switch("off")
    w.theirs.off = False
    await w.e.switch("off")
    # what Radarr has goes back to it; a film that is only here waits for the next switch
    assert not w.e.works and all(f["tmdb"] not in {m["tmdbId"] for m in w.theirs.movies.values()} for f in w.e.every(mine=True))


@run
async def test_collections(w):
    id = await add(w, 13)
    c = await w.e.collection(77)
    assert [(p["title"], p["id"]) for p in c["parts"]] == [("Low Tide", id), ("High Tide", None), ("Spring Tide", None)] and not c["follow"]
    await w.e.follow(77, True)
    await settle(w.e)
    # only what is still to come is added by itself, and it doesn't come back
    ours = lambda: sorted(f["title"] for f in w.e.every())
    assert ours() == ["Low Tide", "Spring Tide"] and (await w.e.collection(77))["follow"]
    await w.e.remove(w.store.one("SELECT id FROM films WHERE tmdb=15")["id"], False)
    w.store.run("UPDATE collections SET looked=0")
    await w.e.new_parts()
    assert ours() == ["Low Tide"]
    start, end = datetime.now(timezone.utc) - timedelta(days=9000), datetime.now(timezone.utc)
    assert {x["detail"] for x in await w.e.calendar(start, end)} == {"In cinemas", "Digital release"}


@run
async def test_calendar_goes_by_your_own_day(w):
    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setenv("TZ", "Europe/Amsterdam")
    time.tzset()
    try:
        id = await add(w, 11)
        w.store.run("UPDATE films SET digital='2026-12-28', cinema='2026-11-18', disc=NULL WHERE id=?", id)
        w.theirs.add(1, 12, "Copper Sky (2011)", digitalRelease="2026-12-28T00:00:00Z")
        asked = []
        monkeypatch.setattr(w.radarr, "get", lambda path, **kw: asked.append(kw) or real_list([*w.theirs.movies.values()]))
        for now, there in (("2026-12-20T12:00", False), ("2026-12-21T12:00", True), ("2026-12-27T00:19", True), ("2026-12-28T00:19", True), ("2026-12-28T22:59", True), ("2026-12-28T23:01", False)):
            start = datetime.fromisoformat(now + "+00:00")
            for who in (w.e, w.radarr):
                assert [(x["detail"], x["date"][:10]) for x in await who.calendar(start, start + timedelta(days=7))] == [("Digital release", "2026-12-28")] * there, (now, who)
        assert asked[3] == {"start": "2026-12-28T00:00:00Z", "end": "2027-01-04T23:59:59Z"}
    finally:
        monkeypatch.undo()
        time.tzset()


async def real_list(rows):
    return rows


@run
async def test_next_to_radarr(w):
    """Switched on without a copy: Radarr goes on with its own films, until its list is copied later."""
    w.theirs.add(1, 12, "Copper Sky (2011)", "x")
    w.theirs.add(2, 15, "Spring Tide")
    w.theirs.add(3, 10, "Paper Harbour (2019)")
    w.theirs.queue = [{"id": 9, "movieId": 3, "movie": {"title": "Paper Harbour"}, "title": "x"}]
    video(w.root / "Copper Sky (2011)/Copper Sky (2011) Bluray-1080p.mkv")
    await add(w, 13)
    titles = lambda: sorted(f["title"] for f in w.e.every(mine=True))
    await w.e.follow(77, True)
    await settle(w.e)
    assert titles() == ["Low Tide"]                 # Radarr has the new part already
    w.theirs.off = True
    w.store.put("theirs.film", [["tmdb:15", "Spring Tide"]])
    w.store.run("UPDATE collections SET looked=0")
    await w.e.new_parts()
    assert titles() == ["Low Tide"]
    w.theirs.off = False
    w.browser.rows += [row("Copper.Sky.2011.1080p.BluRay-GRP"), row("Paper.Harbour.2019.1080p.BluRay-GRP")]
    await w.e.news()
    assert taken(w) == []
    await w.e.copy_from(w.radarr)
    await settle(w.e)
    assert titles() == ["Copper Sky", "Low Tide", "Paper Harbour", "Spring Tide"] and w.e.mode == "on"
    await w.e.news()
    assert taken(w) == []                           # one is there, and Radarr is still busy with the other
    w.store.run("UPDATE films SET hold=0")
    await w.e.news()
    assert taken(w) == ["Paper.Harbour.2019.1080p.BluRay-GRP"]


@run
async def test_key_and_posters(w):
    with pytest.raises(ConnectorError, match="doesn't accept"):
        await w.e.info.save_key("wrong" * 5)
    await w.e.info.save_key("k" * 32)
    id = await add(w, 10)
    name = (await w.e.titles())[0].poster.rsplit("/", 1)[1]
    assert w.e.posters.read(name) == (PNG, "image/png") and w.e.posters.read("../../huisbios.db") is None and w.e.posters.read("film-1-00000000.img") is None
    w.web.down = True               # the library doesn't need TMDB
    assert (await w.e.titles())[0].id == id and w.e.about(id)["starts"] == "2019-06-01"
    with pytest.raises(ConnectorError, match="can't be reached"):
        await w.e.lookup("Paper")
    w.store.put("tmdb", {})
    with pytest.raises(ConnectorError, match="needs a TMDB key"):
        await w.e.add("tmdb:11")


@run
async def test_players(w):
    seen = []

    def web(r):
        seen.append((r.method, r.url.path, r.headers.get("x-plex-token") or r.headers.get("authorization", "")[-10:]))
        if r.url.path == "/library/sections":
            return httpx.Response(200, json={"MediaContainer": {"Directory": [{"key": "1", "type": "movie"}, {"key": "2", "type": "show"}, {"key": "3", "type": "artist"}]}})
        if r.url.path == "/Library/VirtualFolders":
            return httpx.Response(200, json=[{"ItemId": "a", "CollectionType": "movies"}, {"ItemId": "b", "CollectionType": "tvshows"}, {"ItemId": "c", "CollectionType": "music"}])
        return httpx.Response(200)
    p = Players(w.store, httpx.MockTransport(web))
    assert await p.save("plex", {"url": "http://plex:32400", "api_key": "secret-1"}) == 2 and await p.save("jellyfin", {"url": "http://jelly:8096", "api_key": "secret-2"}) == 2
    assert "secret" not in json.dumps(p.public())
    seen.clear()
    p.ready("film")
    p.ready("film")
    await asyncio.gather(*p.waiting.values())
    assert [x[:2] for x in seen] == [("GET", "/library/sections"), ("GET", "/library/sections/1/refresh"), ("GET", "/Library/VirtualFolders"), ("POST", "/Items/a/Refresh")]
    p.forget("plex")
    assert [x["on"] for x in p.public()] == [False, True]


@run
async def test_what_a_search_came_to(w):
    w.browser.rows = [row("Paper.Harbour.2019.480p.WEB-DL.x264-A", 1), row("Paper.Harbour.2019.1080p.WEB-DL.x264-B", 6, "torrent", 0), row("Paper.Plane.2019.1080p.WEB-DL.x264-C", 6)]
    id = await add(w, 10)
    x = w.e.looked(id)
    assert (x["last"]["state"], x["last"]["how"], x["last"]["found"], x["last"]["fits"]) == ("unsuitable", "itself", 2, 0)
    assert ["Nobody is sharing it.", 1] in x["last"]["why"] and x["last"]["release"].startswith("Paper.Harbour")
    assert x["next"]["state"] == "planned" and x["next"]["at"] == pytest.approx(time.time() + 86400, abs=60)
    assert (await w.e.missing())["items"][0]["looked"]["last"]["state"] == "unsuitable"
    w.browser.rows = []
    await w.e.search_now(id)
    await settle(w.e)
    assert [(r["state"], r["how"]) for r in w.e.past.of(id)] == [("nothing", "asked"), ("unsuitable", "itself")]
    # nobody can be asked: one line, however often that is
    find = w.browser.find

    async def broken(*a):
        return [], ["The indexer isn't answering."]
    w.browser.find = broken
    for _ in range(3):
        await w.e.search(id)
    x = w.e.looked(id)
    assert (x["last"]["state"], x["last"]["times"], x["last"]["errors"]) == ("later", 3, ["The indexer isn't answering."]) and len(w.e.past.of(id)) == 3
    assert x["next"]["at"] < time.time() + 3600
    await w.e.news()
    about = lambda: w.e.latest.about(w.browser)
    assert not about()["failed"] and not about()["at"] and not about()["errors"] and about()["next"] == pytest.approx(time.time() + 15, abs=5)          # just started
    for _ in range(3):
        await w.e.news()
    assert about()["failed"] and len(about()["errors"]) == 2 and about()["next"] == pytest.approx(time.time() + 120, abs=5)
    w.browser.find = find
    w.browser.rows = [row("Paper.Harbour.2019.1080p.WEB-DL.x264-D", 6)]
    await w.e.news()
    again = BuiltinFilms(w.store, w.browser, w.vpn, w.nzb, lambda: w.radarr, str(w.root), w.told.append)            # after a restart
    x = again.looked(id)
    assert (x["last"]["state"], x["last"]["how"], x["last"]["release"]) == ("taken", "news", "Paper.Harbour.2019.1080p.WEB-DL.x264-D")
    assert x["next"]["state"] == "busy" and x["news"]["at"] and x["news"]["new"] is None and not x["news"]["failed"]
    await w.e.remove(id, False)
    assert w.e.past.of(id) == []
    w.e.past.add(id, "nothing")             # removed while a search was going
    assert w.e.past.of(id) == []


@run
async def test_plan_is_what_happens(w):
    id = await add(w, 10)
    for days, file in ((0.9, False), (1.1, False), (13, False), (15, False)):
        for added in (1, 60):
            w.store.run("UPDATE films SET searched=?, added=? WHERE id=?", time.time() - days * 86400, time.time() - added * 86400, id)
            assert (w.e.looked(id)["next"]["state"] == "soon") == (id in w.e.due()) == (days > (1 if added == 1 else 14))



class Uploads:
    """Indexers with a list that grows: one that can be read on, one that always gives its newest thirty, and one that says it can be read on and can't."""

    def __init__(self):
        self.lists, self.asked, self.broken = {"pages": [], "fixed": [], "liar": []}, [], {}
        self.count = 0

    def indexers(self):
        return [{"id": k, "name": k, "on": k in self.on, "protocol": "usenet"} for k in self.lists]

    def upload(self, name, n):
        for _ in range(n):
            self.count += 1
            self.lists[name].insert(0, {"guid": f"g{self.count}", "title": "The Same Name", "size": 1})

    async def newest(self, x, category, offset=0):
        self.asked.append((x["id"], offset))
        if offset >= self.broken.get(x["id"], 1e9):
            raise ConnectorError("Request limit reached")
        rows = self.lists[x["id"]]
        return (rows[offset:offset + 100], True) if x["id"] == "pages" else (rows[:30], x["id"] == "liar")


@pytest.fixture
def u(w):
    w.u = Uploads()
    w.new = lambda: News(w.store, "films_news")
    w.n = w.new()
    return w


def later(w, hours):
    """As if the last check was longer ago."""
    seen = w.store.get("films_news_seen")
    for s in seen.values():
        s["at"] -= hours * 3600
    w.store.put("films_news_seen", seen)


def with_uploads(test):
    def go(u):
        asyncio.run(test(u))
    go.__name__ = test.__name__
    return go


@with_uploads
async def test_reads_on_until_what_was_seen(w):
    w.u.on = {"pages"}
    w.u.upload("pages", 500)
    rows, answered = await w.n.check(w.u, "films")
    assert len(rows) == 100 and answered and w.n.about(w.u)["new"] is None and w.u.asked == [("pages", 0)]         # nothing to compare with yet
    w.u.upload("pages", 7)
    await w.n.check(w.u, "films")
    assert w.n.about(w.u)["new"] == 7 and len(w.u.asked) == 2
    await w.n.check(w.u, "films")
    assert w.n.about(w.u)["new"] == 0
    # a night off, and the first try after the start fails
    w.u.upload("pages", 730)
    later(w, 9)
    w.n = w.new()
    w.u.broken["pages"] = 0
    assert not (await w.n.check(w.u, "films"))[1]
    w.u.broken.clear()
    rows, _ = await w.n.check(w.u, "films")
    assert {r["guid"] for r in w.u.lists["pages"][:730]} <= {r["guid"] for r in rows}
    assert w.n.about(w.u)["new"] == 730 and not w.n.about(w.u)["gaps"] and not w.n.missed_until()
    # halfway the limit of the indexer: what came in counts, and the next time it goes on until the same point
    w.u.upload("pages", 350)
    w.u.broken["pages"] = 100
    assert len((await w.n.check(w.u, "films"))[0]) == 100 and w.n.about(w.u)["errors"] == ["pages: Request limit reached"]
    w.u.broken.clear()
    rows, _ = await w.n.check(w.u, "films")
    assert {r["guid"] for r in w.u.lists["pages"][:350]} <= {r["guid"] for r in rows} and not w.n.missed_until()
    # more than it wants to read
    w.u.upload("pages", 2500)
    await w.n.check(w.u, "films")
    assert [g["name"] for g in w.n.about(w.u)["gaps"]] == ["pages"] and w.n.missed_until() == pytest.approx(time.time(), abs=5)


@with_uploads
async def test_lists_that_cannot_be_read_on(w):
    for name in ("fixed", "liar"):
        w.u.asked.clear()
        w.u.on, w.n = {name}, w.new()
        w.u.upload(name, 40)
        await w.n.check(w.u, "films")
        if name == "liar":              # only known once more is asked of it
            later(w, 8)
            w.u.upload(name, 31)
            await w.n.check(w.u, "films")
            assert w.u.asked[-2:] == [("liar", 0), ("liar", 30)]
        later(w, .25)
        w.u.upload(name, 20)
        await w.n.check(w.u, "films")
        assert len(w.n.about(w.u)["gaps"]) == (name == "liar") and w.n.next() - time.monotonic() == pytest.approx(540, abs=10)      # two thirds was new in a quarter: sooner next time
        later(w, .15)
        w.u.upload(name, 2)
        await w.n.check(w.u, "films")
        assert w.n.next() - time.monotonic() == pytest.approx(900, abs=10)
        later(w, 8)
        w.u.upload(name, 31)
        await w.n.check(w.u, "films")
        assert [g["name"] for g in w.n.about(w.u)["gaps"]] == [name]


@with_uploads
async def test_only_the_one_that_failed_is_asked_again(w):
    w.u.on, w.u.broken = {"pages", "fixed"}, {"fixed": 0}
    w.u.upload("pages", 5)
    await w.n.check(w.u, "films")
    assert w.n.next() - time.monotonic() == pytest.approx(15, abs=5) and not w.n.about(w.u)["errors"]           # just started
    w.u.asked.clear()
    waits = []
    for _ in range(7):
        w.n.due["fixed"] = 0
        await w.n.check(w.u, "films")
        waits.append(round(w.n.next() - time.monotonic()))
    assert set(w.u.asked) == {("fixed", 0)} and waits == [30, 60, 120, 240, 480, 900, 900]
    assert w.n.about(w.u)["errors"] == ["fixed: Request limit reached"]


@run
async def test_gap_makes_it_search(w):
    id = await add(w, 10)
    w.store.run("UPDATE films SET searched=?, added=? WHERE id=?", time.time() - 3 * 86400, time.time() - 60 * 86400, id)
    assert w.e.due() == []
    w.store.put("films_news_seen", {"usenet": {"at": 0, "new": 1, "unfinished": 0, "ids": [], "gap": {"from": time.time() - 7200, "to": time.time() - 60}}})
    assert w.e.due() == [id] and w.e.looked(id)["next"]["state"] == "soon"
    await w.e.upkeep()
    assert w.e.due() == []


# ---- the results of a search are used again for an hour
HARBOUR = [f"Paper.Harbour.2019.1080p.{x}" for x in ("BluRay.x264-A", "WEB-DL.H264-B", "WEBRip.x264-C")]


def fail(w, name=None):
    for c in (w.nzb, w.vpn):
        for j in c:
            if name in (None, j["name"]):
                j["state"] = "failed"


def older(w, seconds):
    """As if the searches were that long ago."""
    k = w.e.kept
    k.asked = {q: (at - seconds, rows) for q, (at, rows) in k.asked.items()}
    k.seen = {q: (at - seconds, r) for q, (at, r) in k.seen.items()}


@run
async def test_failures_go_down_the_list_until_it_is_empty(w):
    w.browser.rows = [row(t) for t in HARBOUR]
    id = await add(w, 10)
    asked = len(w.browser.asked)
    assert taken(w) == HARBOUR[:1] and asked
    older(w, 12 * 60)
    for n in (1, 2):
        fail(w)
        await round_(w)
        assert taken(w) == [HARBOUR[n]] and len(w.browser.asked) == asked           # no new search, and never the same one again
        last = w.e.past.last([id])[id]
        assert last["state"] == "taken" and last["earlier"] == pytest.approx(time.time() - 720, abs=20)
        assert w.e.log()[0]["detail"] == f"{HARBOUR[n]} from Test. Found earlier, 12 min ago."
    fail(w)
    await round_(w)
    assert not taken(w) and len(w.browser.asked) == asked * 2           # the list is empty: one new search, right away
    assert w.e.past.last([id])[id]["state"] == "unsuitable" and w.e.past.last([id])[id]["earlier"] is None
    # and that one can find something new
    w.browser.rows.append(row("Paper.Harbour.2019.1080p.WEB-DL.H264-NEW"))
    await w.e.search_now(id)
    await settle(w.e)
    assert taken(w) == ["Paper.Harbour.2019.1080p.WEB-DL.H264-NEW"] and w.e.past.last([id])[id]["earlier"] is None


@run
async def test_after_an_hour_or_a_restart_there_is_a_new_search(w):
    w.browser.rows = [row(t) for t in HARBOUR]
    await add(w, 10)
    asked = len(w.browser.asked)
    older(w, 3601)
    fail(w)
    await round_(w)
    assert taken(w) == [HARBOUR[1]] and len(w.browser.asked) == asked * 2
    w.e = BuiltinFilms(w.store, w.browser, w.vpn, w.nzb, lambda: w.radarr, str(w.root), w.told.append)
    fail(w)
    await round_(w)
    assert taken(w) == [HARBOUR[2]] and len(w.browser.asked) == asked * 3


@run
async def test_the_list_is_judged_by_what_counts_now(w):
    w.browser.rows = [row(HARBOUR[0]), row("Paper.Harbour.2019.1080p.WEB-DL.H264-B", 9), row("Paper.Harbour.2019.1080p.WEBRip.x264-C", 5)]
    id = await add(w, 10)
    asked = len(w.browser.asked)
    w.store.put("film_sizes", {"1080": 3.0})            # GB per hour: the second one is too large from now on
    fail(w)
    await round_(w)
    assert taken(w) == [HARBOUR[2]] and len(w.browser.asked) == asked
    # it came in some other way: nothing is downloaded and nobody is asked
    video(w.root / w.e.one(id)["path"] / "Paper Harbour (2019) Bluray-1080p.mkv")
    await w.e.look_at_file(id)
    assert w.e.one(id)["file"]
    fail(w)
    await round_(w)
    assert not taken(w) and len(w.browser.asked) == asked


@run
async def test_a_search_that_missed_an_indexer_is_not_kept(w):
    w.browser.rows = [row(HARBOUR[0]), row(HARBOUR[1]), row(HARBOUR[2], protocol="torrent")]
    find, wrong, asked = w.browser.find, {"torrent"}, []

    async def half(source, query, category, protocol):
        asked.append(protocol)
        return (await find(source, query, category, protocol))[0], ["Harbour site: down"] if protocol in wrong else []
    w.browser.find = half
    await add(w, 10)
    wrong.clear()
    asked.clear()
    fail(w)
    await round_(w)
    assert taken(w) == [HARBOUR[1]] and set(asked) == {"torrent"}           # only the part that wasn't whole is asked again
    # another indexer, or other settings of one: another search
    asked.clear()
    w.browser.indexers = lambda: [{"id": p, "name": p, "on": True, "protocol": p} | ({"vpn": True} if p == "usenet" else {}) for p in ("usenet", "torrent")]
    fail(w)
    await round_(w)
    assert taken(w) == [HARBOUR[2]] and set(asked) == {"usenet"}


@run
async def test_links_that_expired(w):
    w.browser.rows = [row(t, url="old") for t in HARBOUR]
    fetch = w.browser.nzb_of

    async def nzb_of(r):
        if r["url"] == "expired":
            raise ConnectorError("This link has expired.")
        return await fetch(r)
    w.browser.nzb_of = nzb_of
    id = await add(w, 10)
    asked = len(w.browser.asked)
    for _, rows in w.e.kept.asked.values():
        for r in rows:
            r["url"] = "expired"
    w.browser.rows = [row(t, url="new") for t in HARBOUR]
    fail(w)
    await round_(w)
    assert taken(w) == [HARBOUR[1]] and len(w.browser.asked) == asked * 2 and w.e.past.last([id])[id]["earlier"] is None


@run
async def test_the_library_button_uses_the_list_and_the_manual_search_does_not(w):
    w.browser.rows = [row(t) for t in HARBOUR]
    id = await add(w, 10)
    asked = len(w.browser.asked)
    await w.e.search_now(id)                    # while it downloads: nothing happens
    await settle(w.e)
    assert taken(w) == HARBOUR[:1] and len(w.browser.asked) == asked
    g = w.store.one("SELECT id FROM film_grabs")["id"]
    await w.e.drop(g, True)                     # "try another one"
    await settle(w.e)
    assert HARBOUR[1] in taken(w) and len(w.browser.asked) == asked
    await w.e.drop(w.store.one("SELECT id FROM film_grabs")["id"], False)
    w.e.refuse({"release": HARBOUR[1], "source": "Test"}, "test")
    await w.e.search_now(id)
    await settle(w.e)
    last = w.e.past.last([id])[id]
    assert HARBOUR[2] in taken(w) and len(w.browser.asked) == asked and last["how"] == "asked" and last["earlier"]
    await w.e.by_hand(id)
    assert len(w.browser.asked) == asked * 2


@run
async def test_what_came_out_since_the_search_counts_too(w):
    w.browser.rows = [row(HARBOUR[1]), row(HARBOUR[2])]
    id = await add(w, 10)
    asked = len(w.browser.asked)
    w.browser.rows.append(row(HARBOUR[0]))
    await w.e.news()                            # sees it, but the film is being downloaded
    assert taken(w) == [HARBOUR[1]]
    news = len(w.browser.asked) - asked
    fail(w)
    await round_(w)
    assert taken(w) == [HARBOUR[0]] and len(w.browser.asked) == asked + news and w.e.past.last([id])[id]["earlier"]


# ---- the best known film comes first

def hit(id, title, votes, popularity=1.0, **kw):
    return {"id": id, "title": title, "original_title": title, "release_date": "2015-01-01", "vote_count": votes, "popularity": popularity} | kw


def pages(w, *lists, broken=()):
    asked = []

    def answer(r):
        n = int(r.url.params.get("page", 1))
        asked.append((r.url.params["query"], r.url.params.get("year"), n))
        if n in broken:
            return httpx.Response(500)
        return httpx.Response(200, json={"results": lists[n - 1] if not r.url.params["query"].endswith("2015") else [], "total_pages": len(lists)})
    w.e.info.web = httpx.AsyncClient(transport=httpx.MockTransport(answer))
    return asked


async def order(w, term):
    return [int(t.ref.split(":")[1]) for t in await w.e.lookup(term)]


@run
async def test_best_known_film_comes_first(w):
    pages(w, [hit(1, "Lantern", 3), hit(2, "Lantern", 0, 0.1), hit(3, "The Lantern Keepers", 9000, 20), hit(4, "Lantern Adult", 99999, adult=True)])
    assert await order(w, "lantern") == [3, 1, 2]                       # the same title is not enough
    pages(w, [hit(1, "Panic Lantern", 5000), hit(2, "The Lantern", 2500), hit(3, "Lantern", 40)])
    assert await order(w, "Lantern") == [2, 1, 3]                       # but it does count between films people know
    pages(w, [hit(1, "Lantern", 6000, 8), hit(2, "Lantern", 150, 400)])
    assert await order(w, "Lantern") == [2, 1]                          # just out: few votes yet, everybody watches it
    pages(w, [hit(1, "Lantern", None, None), hit(2, "Lanterne", 10)])
    assert await order(w, "Lantern") == [2, 1]


@run
async def test_a_well_known_film_further_down_is_found(w):
    lists = [hit(1, "Lantern", 2)], [hit(1, "Lantern", 2), hit(2, "Red Lantern", 500)], [hit(3, "Lantern Road", 8000)], [hit(4, "Never", 1)]
    asked = pages(w, *lists)
    assert await order(w, "Lantern") == [3, 2, 1] and sorted(n for *_, n in asked) == [1, 2, 3]
    pages(w, *lists, broken=(3,))
    assert await order(w, "Lantern") == [2, 1]                          # a page that fails doesn't cost the rest
    asked = pages(w, [hit(1, "Lantern Hill", 900), hit(2, "Lantern", 400)])
    assert await order(w, "Lantern 2015") == [2, 1] and asked == [("Lantern 2015", None, 1), ("Lantern", "2015", 1)]


@run
async def test_radarr_also_puts_the_best_known_first(w):
    rows = [{"tmdbId": 1, "title": "Lantern", "ratings": {"tmdb": {"votes": 3}}, "popularity": 1}, {"tmdbId": 2, "title": "Red Lantern", "ratings": {"tmdb": {"votes": 7000}}, "popularity": 9}, {"tmdbId": 3, "title": "Lantern"}]
    radarr = Radarr({"url": "http://radarr", "api_key": "x"}, transport=httpx.MockTransport(lambda r: httpx.Response(200, json=rows)))
    assert [t.ref for t in await radarr.lookup("Lantern")] == ["tmdb:2", "tmdb:1", "tmdb:3"]


@run
async def test_films_and_series_can_be_compared(w):
    from server.connectors.base import exact, fame
    pages(w, [hit(1, "Lantern", 20000, 20), hit(2, "Lantern Cop", 20, 1)])
    known, obscure = [t.known for t in await w.e.lookup("Lantern")]
    assert known > 95 + exact("lantern", "Lantern") > 100 > 60 > obscure and fame(None, None) == 0        # a series is near 100 when nearly everybody knows it


@run
async def test_a_new_film_never_gets_the_number_of_a_removed_download(w):
    """Removing a download gave its number to the next one, which then counted as removed and stayed at importing forever."""
    w.browser.rows = [row(HARBOUR[0]), row("Copper.Sky.2011.1080p.BluRay.x264-GRP", protocol="torrent")]
    await add(w, 10)
    first = w.store.one("SELECT id FROM film_grabs")["id"]
    await w.e.drop(first, False)
    id = await add(w, 12)
    assert w.store.one("SELECT id FROM film_grabs")["id"] > first
    name = "Copper Sky (2011) [1080p] [BluRay] [5.1] [YTS.BZ]"
    video(w.down / "Torrent downloads/Movie Downloads" / name / "Copper.Sky.2011.1080p.BluRay.x264.AAC5.1-[YTS.BZ].mp4")
    next(iter(w.vpn)).update(state="seeding", size=100, done=100, name=name)
    await round_(w)
    assert w.e.one(id)["file"] and w.store.one("SELECT state FROM film_grabs")["state"] == "done" and not w.e.at_work


@run
async def test_filing_a_film_never_hangs_without_a_word(w):
    w.browser.rows = [row(HARBOUR[0])]
    await add(w, 10)
    w.store.run("UPDATE film_grabs SET state='importing'")
    assert [(q.state, q.left) for q in await w.e.queue()] == [("about to be imported", 0)]
    await round_(w)
    q = (await w.e.queue())[0]
    assert q.state == "import waiting" and q.problems == ["Filing stopped halfway."]


@run
async def test_several_are_searched_one_after_the_other(w):
    ids = [await add(w, n) for n in (10, 11)]
    w.store.run("UPDATE films SET start='now'")
    at_once, most, order, real = 0, 0, [], w.e.search

    async def search(id, **kw):
        nonlocal at_once, most
        at_once += 1
        most = max(most, at_once)
        order.append((id, w.e.looked(ids[1])["next"]["state"]))
        try:
            return await real(id, **kw)
        finally:
            at_once -= 1
    w.e.search = search
    w.store.run("UPDATE films SET searched=?", time.time())
    await w.e.search_many({ids[0]: None, FIRST + 999: None, ids[1]: None})
    await w.e.search_many({ids[1]: None})              # pressed twice
    await settle(w.e)
    assert most == 1 and [id for id, _ in order] == ids
    assert order[0][1] == "soon" and w.e.line.waiting == {}
    assert w.e.past.of(ids[0])[0]["how"] == "asked"
    # a restart halfway: the rest is still there
    w.store.put("film_line", {str(ids[0]): None})
    again = BuiltinFilms(w.store, w.browser, w.vpn, w.nzb, lambda: w.radarr, str(w.root), w.told.append)
    done = []

    async def seen(id, **kw):
        done.append(id)
    again.search = seen
    again.line.go()
    await settle(again)
    assert done == [ids[0]]


@run
async def test_following_can_go_off_and_on(w):
    id = await add(w, 10)
    await w.e.watch(id, False)
    assert w.e.plan(w.e.one(id))["state"] == "unwatched" and w.e.due() == [] and w.e.log()[0]["what"] == "You stopped following this film"
    w.browser.rows = [row("Paper.Harbour.2019.1080p.BluRay.x264-GRP")]
    await w.e.search_now(id)
    await settle(w.e)
    assert not taken(w)
    await w.e.watch(id, True)
    await w.e.search_now(id)
    await settle(w.e)
    assert len(taken(w)) == 1 and w.e.log()[-1] and (await w.e.titles())[0].monitored

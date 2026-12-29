"""The numbers of the statistics page: what is counted, what was there before, and the history of Sonarr and Radarr."""
import asyncio
import time
from datetime import date, datetime, timedelta

import httpx

from server.connectors.arr import Sonarr
from server.stats import Stats, record, steps
from server.store import Store
from tests import test_series
from tests.test_series import add, round_, row, run, settle

w = test_series.w
DAY = 86400


def stamp(days):
    return datetime.fromtimestamp(time.time() - days * DAY).astimezone().isoformat()


def history(rows, seen):
    def answer(r):
        p = r.url.path.removeprefix("/api/v3/")
        if p == "history/since":
            seen.append(datetime.fromisoformat(r.url.params["date"]).timestamp())
            return httpx.Response(200, json=[x for x in rows if datetime.fromisoformat(x["date"]).timestamp() >= seen[-1]])
        return httpx.Response(200, json=[{"id": 1, "title": "Harbor"}])
    return Sonarr({"url": "http://sonarr", "api_key": "x"}, transport=httpx.MockTransport(answer))


def test_steps():
    assert [len(steps(date(2026, 1, 1), date(2026, 1, 1) + timedelta(days=n))[1]) for n in (0, 30)] == [1, 31]
    unit, starts = steps(date(2026, 1, 1), date(2026, 3, 1))
    assert unit == "week" and starts[0] == date(2025, 12, 29) and starts[-1] <= date(2026, 3, 1)
    assert steps(date(2025, 11, 5), date(2026, 10, 2))[1][:3] == [date(2025, 11, 1), date(2025, 12, 1), date(2026, 1, 1)]
    assert steps(date(2020, 11, 5), date(2026, 10, 2))[0] == "year"


def test_period_and_indexers(tmp_path):
    s = Stats(store := Store(tmp_path))
    now = time.time()
    record(store, "grab", "film", "A", source="Geek", protocol="usenet", at=now - 40 * DAY)
    record(store, "grab", "series", "B", n=8, source="geek", protocol="usenet", at=now)
    record(store, "failed", "series", "B", n=8, source="Geek", why="Broken", at=now)
    record(store, "filed", "series", "B", n=8, size=500, source="Tracker", at=now)
    record(store, "subtitle", "series", "B", source="subdl", release="nl", at=now)
    x = s.about(date.today() - timedelta(days=6), None)
    assert x["total"] == {"film": 0, "series": 8, "subtitle": 1, "failed": 1, "grab": 1, "size": 500, "shows": 1}
    assert len(x["columns"]) == 7 and x["columns"][-1] == {"from": date.today().isoformat(), "until": date.today().isoformat(), "film": 0, "series": 8, "subtitle": 1, "failed": 1}
    assert [(i["name"], i["grab"], i["failed"]) for i in x["indexers"]] == [("geek", 1, 1)] and x["failed"][0]["why"] == "Broken"
    every = s.about(None, None)
    assert every["unit"] == "week" and every["total"]["grab"] == 2 and sum(c["series"] for c in every["columns"]) == 8
    # nothing at all, and dates the wrong way round
    assert Stats(Store(tmp_path / "x")).about(None, None)["total"]["grab"] == 0
    assert s.about(date.today() + timedelta(days=9), date(2020, 1, 1))["columns"]


def test_history_of_sonarr_counts_once(tmp_path):
    h = {"seriesId": 1, "sourceTitle": "Harbor.S01", "downloadId": "J"}
    rows = [h | {"id": n, "eventType": "grabbed", "date": stamp(5), "data": {"indexer": "Geek (Prowlarr)", "size": "300", "protocol": "1"}} for n in (1, 2, 3)]
    rows += [h | {"id": n, "eventType": "downloadFolderImported", "date": stamp(4), "data": {}} for n in (4, 5, 6)]
    rows += [h | {"id": n, "eventType": "episodeFileDeleted", "date": stamp(4), "data": {}} for n in (7, 8)]
    s, seen = Stats(Store(tmp_path)), []
    s.apps = lambda app=history(rows, seen): [app]
    asyncio.run(s.copy())
    rows += [h | {"id": n, "eventType": "downloadFailed", "downloadId": "K", "date": stamp(3), "data": {"Message": "Broken"}} for n in (9, 10)]
    s.apps = lambda app=history(rows, seen): [app]
    asyncio.run(s.copy())
    x = s.about(None, None)
    assert seen[1] > seen[0] and not s.problems
    assert (x["total"]["grab"], x["total"]["series"], x["total"]["failed"], x["total"]["size"], x["total"]["shows"]) == (1, 3, 1, 300, 1)
    assert [(i["name"], i["protocol"], i["grab"]) for i in x["indexers"]] == [("Geek", "usenet", 1), ("", "", 0)] and x["failed"][0]["why"] == "Broken"
    # an answer of another shape doesn't stop the page
    s.apps = lambda app=history([{"date": stamp(1), "eventType": "grabbed"}], seen): [app]
    asyncio.run(s.copy())
    assert s.problems and s.about(None, None)["total"]["series"] == 3


def test_what_was_there_before(w):
    store, now = w.store, time.time()
    id = store.run("INSERT INTO series (tvdb,maze,title,kind,path,profile,added) VALUES (77,77,'Harbor','standard','Harbor',5,0)").lastrowid
    add = lambda release, state, at: store.run("INSERT INTO grabs (series_id,episodes,release,protocol,job,source,size,quality,state,created,moved) VALUES (?,'[1,2]',?,'usenet','j','Geek',10,'{}',?,?,?)", id, release, state, at, at + 60)
    say = lambda what, detail, at, trial=0: store.run("INSERT INTO series_log (created,series,what,detail,trial) VALUES (?,'Harbor',?,?,?)", at, what, detail, trial)
    store.run("DELETE FROM series_log")
    add("Old.One", "cleared", now - 9 * DAY)            # from before the log
    say("Downloading S01E01, S01E02", "New.One from Geek. You chose this one.", now - 5 * DAY)
    add("New.One", "cleared", now - 5 * DAY)
    say("Filed 2 episodes", "New.One. Not an episode that was asked for: x.mkv", now - 5 * DAY + 60)
    say("Downloading S01E01, S01E02, S01E03 and 5 more", "Lost.One from Second. Found earlier, 4 min ago.", now - 4 * DAY)
    say("Download failed, looking for another", "Lost.One: Broken: 3 parts", now - 3 * DAY)
    say("Would download S01E01", "Try.One from Geek", now - 3 * DAY, 1)
    add("Try.One", "trial", now - 3 * DAY)
    store.db.execute("CREATE TABLE IF NOT EXISTS subtitle_seen (video TEXT, found TEXT, file TEXT, created REAL, name TEXT)")
    store.run("INSERT INTO subtitle_seen (video,found,file,created,name) VALUES ('series/Harbor/x.mkv','subdl:5','Harbor/x.nl.srt',?,'')", now)
    store.run("INSERT INTO subtitle_seen (video,found,file,created,name) VALUES ('series/Harbor/x.mkv','subdl:6','',?,'')", now)
    store.put("stats_filled", None)
    store.run("DELETE FROM events")
    x = Stats(store).about(None, None)
    assert {k: x["total"][k] for k in ("grab", "series", "failed", "subtitle")} == {"grab": 3, "series": 4, "failed": 1, "subtitle": 1}
    assert [(i["name"], i["grab"], i["failed"]) for i in x["indexers"]] == [("Geek", 2, 0), ("Second", 1, 1)]
    assert x["failed"][0]["why"] == "Broken: 3 parts" and x["sites"] == [{"id": "subdl", "nl": 1, "en": 0, "n": 1}]
    assert Stats(store).about(None, None)["total"]["grab"] == 3          # only looked back once



@run
async def test_downloads_are_written_down(w):
    w.store.put("stats_filled", 1)
    w.browser.rows = [row("Signal.Box.S01E01.1080p.WEB-DL-TWO", 1500), row("Signal.Box.S01E01.720p.WEB-DL-THREE")]
    await add(w, 1006)
    w.nzb.jobs["job0"].update(state="failed", message="Too much is missing.")
    await round_(w)
    await settle(w.e)
    folder = w.down / "NzbDownloads/TV Downloads/Signal.Box.S01E01.720p.WEB-DL-THREE"
    test_series.video(folder, "Signal.Box.S01E01.720p.WEB-DL-THREE.mkv")
    next(iter(w.nzb.jobs.values())).update(state="done")
    await round_(w)
    await settle(w.e)
    got = w.store.all("SELECT what, kind, title, n, release, why, app FROM events ORDER BY id")
    assert [(x["what"], x["release"][-5:], x["why"]) for x in got] == [("grab", "L-TWO", ""), ("failed", "L-TWO", "Too much is missing."), ("grab", "THREE", ""), ("filed", "THREE", "")]
    assert {(x["kind"], x["title"], x["n"], x["app"]) for x in got} == {("series", "Signal Box", 1, "Thuisbios")}
    # looking back at the same downloads gives the same numbers
    before = Stats(w.store).about(None, None)["total"]
    w.store.run("DELETE FROM events")
    w.store.put("stats_filled", None)
    assert Stats(w.store).about(None, None)["total"] == before


def test_starts_when_the_past_cannot_be_read(tmp_path, monkeypatch):
    def broken(self):
        record(self.store, "grab", "film", "Half")
        raise KeyError("odd row")
    store = Store(tmp_path / "x.db")
    monkeypatch.setattr(Stats, "look_back", broken)
    Stats(store)
    assert not store.get("stats_filled") and not store.all("SELECT * FROM events")


def test_history_of_downloads(tmp_path):
    s = Stats(store := Store(tmp_path))
    now = time.time()
    record(store, "grab", "film", "A", release="A.1", source="Geek", protocol="usenet", size=5, at=now - 400)
    record(store, "failed", "film", "A", release="A.1", why="Broken", at=now - 300)
    record(store, "grab", "film", "A", release="A.2", source="Geek", protocol="usenet", at=now - 290)
    record(store, "filed", "film", "A", release="A.2", at=now - 100)
    # a season of Sonarr: one grab, filed one episode at a time, under another name
    record(store, "grab", "series", "B", n=2, release="B.S01", app="Sonarr", job="J", at=now - 200)
    for n in (1, 2):
        record(store, "filed", "series", "B", release=f"B.S01E0{n}", app="Sonarr", job="J", at=now - 50)
    record(store, "own", "other", "Own file", release="Own file", protocol="torrent", at=now)
    x = s.downloads()
    assert [(r["release"], r["state"], r["why"]) for r in x["rows"]] == [("Own file", "started", ""), ("B.S01", "done", ""), ("A.2", "done", ""), ("A.1", "failed", "Broken")]
    assert not x["more"] and x["rows"][-1]["source"] == "Geek"
    assert [r["release"] for r in s.downloads("film", "a.1")["rows"]] == ["A.1"]
    assert [r["release"] for r in s.downloads(before=x["rows"][1]["id"])["rows"]] == ["A.2", "A.1"]
    # what you added yourself isn't counted on the statistics page
    total = s.about(None, None)["total"]
    assert total["grab"] == 3 and total["film"] == 1

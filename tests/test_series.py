"""The series engine against stand-ins for TVmaze, TheXEM, the indexers and the downloaders."""
import asyncio
import json
import os
import random
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import httpx
import pytest

from server.connectors import ConnectorError
from server.series import choose, files, hints, subs, tracks
from server.series.engine import BuiltinSeries
from server.stats import Stats
from server.store import Store

NOW = datetime.now(timezone.utc)
MB = 1024 * 1024


def day(n):
    return (NOW + timedelta(days=n)).strftime("%Y-%m-%d")


def stamp(n):
    return (NOW + timedelta(days=n)).isoformat(timespec="seconds")


def show(id, tvdb, name, year=2021, **kw):
    return {"id": id, "name": name, "premiered": f"{year}-01-05", "status": "Running", "type": "Scripted", "genres": [], "language": "English", "averageRuntime": 45,
            "externals": {"thetvdb": tvdb}, "summary": "<p>An <b>invented</b> series &amp; more.</p>", "image": {"medium": "https://static.tvmaze.com/x.jpg"}, "schedule": {"days": ["Monday"]}} | kw


def eps(*seasons, start=-400):
    """Season lengths; one episode a week."""
    out, n = [], 0
    for s, count in enumerate(seasons, 1):
        for e in range(1, count + 1):
            out.append({"season": s, "number": e, "name": f"Part {e} of {s}", "airdate": day(start + n * 7), "airstamp": stamp(start + n * 7), "runtime": 45})
            n += 1
    return out


SHOWS = {
    1: (show(1, 1001, "Lighthouse North"), eps(8, 8), []),
    2: (show(2, 1002, "Harbor", 1998), eps(6), []),
    3: (show(3, 1003, "Harbor", 2022), eps(6), []),
    4: (show(4, 1004, "Kaze no Machi", genres=["Anime"], type="Animation", language="Japanese"), eps(24), ["City of Wind"]),
    5: (show(5, 1005, "Evening Table", type="Talk Show"), [{"season": 2026, "number": i, "name": f"Guest {i}", "airdate": day(-10 + i), "airstamp": stamp(-10 + i), "runtime": 45} for i in range(1, 6)], []),
    6: (show(6, 1006, "Signal Box"), eps(3, start=-15) + [{"season": 1, "number": None, "name": "The Winter Special", "airdate": day(-3), "airstamp": stamp(-3), "runtime": 60}], []),
}
# groups upload the second half of this series as season two
XEM = {1004: [{"scene": {"season": 1 + (n > 12), "episode": n - 12 * (n > 12), "absolute": n}, "tvdb": {"season": 1, "episode": n, "absolute": n}} for n in range(1, 25)]}


class Web:
    down = False

    def __call__(self, r: httpx.Request) -> httpx.Response:
        p, q = r.url.path, r.url.params
        if r.url.host == "thexem.info":
            if self.down:
                return httpx.Response(503)
            data = {"/map/havemap": [str(k) for k in XEM], "/map/all": XEM.get(int(q.get("id", 0)), []),
                    "/map/allNames": {"1004": [{"Kaze no Machi Zoku": 2}, {"Wind Town": -1}, {"Odd": "x"}]}}[p]
            return httpx.Response(200, json={"result": "success", "data": data})
        if p == "/search/shows":
            return httpx.Response(200, json=[{"show": s} for s, _, _ in SHOWS.values() if q["q"].lower() in s["name"].lower()])
        if p == "/lookup/shows":
            hit = [s for s, _, _ in SHOWS.values() if str(s["externals"]["thetvdb"]) == q["thetvdb"]]
            return httpx.Response(200, json=hit[0]) if hit else httpx.Response(404)
        part = p.split("/")
        s, e, a = SHOWS[int(part[2])]
        return httpx.Response(200, json=e if p.endswith("episodes") else [{"name": x} for x in a] if p.endswith("akas") else s)


class Browser:
    def __init__(self):
        self.rows, self.found, self.asked, self.broken = [], {}, [], set()

    def indexers(self):
        return [{"id": p, "name": p, "on": True, "protocol": p} for p in ("usenet", "torrent")]

    async def newest(self, x, category, offset=0):
        rows, errors = await self.find("all", "", category, x["protocol"])
        if errors:
            raise ConnectorError(errors[0])
        return rows[offset:], False

    async def find(self, source, query, category, protocol):
        self.asked.append(query)
        words = query.lower().split()
        return [r for r in self.rows if r["protocol"] == protocol and all(w in r["title"].lower().replace(".", " ") for w in words[:-1])], []

    async def nzb_of(self, row):
        if row["title"] in self.broken:
            raise ConnectorError("gone")
        return row["title"]

    async def torrent_of(self, row):
        return {"magnet": row["title"]}

    def ticket(self, row):
        self.found[row["title"]] = (0, row)
        return row["title"]


class Client:
    def __init__(self, id):
        self.id, self.jobs, self.gone, self.cleaned, self.off = id, {}, [], [], False
        self.sweeps, self.behind = 0, []

    async def ask(self, method, path, **kw):
        if self.off:
            raise ConnectorError("off")
        if path == "/sweep":
            self.sweeps += 1
            return self.behind
        if method == "POST":
            b = kw["json"]
            assert b["place"] == "series"
            name = b.get("name") or b["magnet"]
            self.jobs[f"job{len(self.jobs)}"] = {self.id: f"job{len(self.jobs)}", "name": name, "state": "downloading", "size": 100, "done": 1, "folder": "TV Downloads", "result": f"TV Downloads/{name}"}
            return {self.id: f"job{len(self.jobs) - 1}"}
        if method == "DELETE":
            self.gone.append(self.jobs.pop(path.rsplit("/", 1)[1])["name"])
            if kw["params"]["files"]:
                self.cleaned.append(self.gone[-1])
            return None
        return list(self.jobs.values())

    def __iter__(self):
        return iter(self.jobs.values())


def row(title, size=2000, protocol="usenet", seeds=20, days=3, **kw):
    return {"title": title, "size": size * MB, "protocol": protocol, "seeds": seeds if protocol == "torrent" else None, "leeches": 0, "source": "Test", "date": stamp(-days), **kw}


@pytest.fixture
def w(tmp_path, monkeypatch):
    monkeypatch.setenv("DOWNLOADS", str(tmp_path / "downloads"))
    w = type("World", (), {})()
    w.root, w.down = tmp_path / "series", tmp_path / "downloads"
    w.root.mkdir()
    (w.root / "Other").mkdir()
    w.browser, w.vpn, w.nzb, w.web = Browser(), Client("hash"), Client("id"), Web()
    w.store = Store(tmp_path / "config")
    w.store.put("series_mode", "on")
    w.new = lambda: BuiltinSeries(w.store, w.browser, w.vpn, w.nzb, root=str(w.root))
    w.e = w.new()
    w.e.guide.web = httpx.AsyncClient(transport=httpx.MockTransport(w.web))
    real = asyncio.sleep
    monkeypatch.setattr(asyncio, "sleep", lambda s, *a: real(0))
    return w


async def settle(e):
    while e.tasks:
        await asyncio.gather(*e.tasks)
        await asyncio.sleep(0)


async def add(w, tvdb, scope="all"):
    id = await w.e.add(f"tvdb:{tvdb}", scope)
    await settle(w.e)
    return id


def video(folder: Path, name: str, size=300_000):
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_bytes(random.Random(name).randbytes(size))
    return folder / name


async def round_(w):
    """What happens every ten seconds."""
    await w.e.follow_downloads()
    await w.e.clear_up()
    await settle(w.e)


def grabbed(w):
    return [j["name"] for c in (w.nzb, w.vpn) for j in c.jobs.values()]


def have(w, id):
    return {(e["season"], e["number"]): e["file"] for e in w.e.parts(id) if e["file"]}


def judged(w, title, **kw):
    return w.e.judge(row(title, **kw))


def codes(c):
    return [(e["season"], e["number"]) for e in c.episodes]


def run(test):
    def go(w):
        asyncio.run(test(w))
    go.__name__ = test.__name__
    return go


@run
async def test_whole_series_goes_by_seasons(w):
    w.browser.rows = [row("Lighthouse.North.S01.1080p.WEB-DL.H264-GRP", 16000), row("Lighthouse.North.S01.720p.WEB-DL.H264-GRP", 9000),
                      row("Lighthouse.North.S01.2160p.WEB-DL.H264-GRP", 30000), row("Lighthouse.South.S01.1080p.WEB-DL-GRP", 16000), row("Lighthouse.North.S02E03.1080p.WEB-DL-GRP")]
    id = await add(w, 1001)
    assert sorted(grabbed(w)) == ["Lighthouse.North.S01.1080p.WEB-DL.H264-GRP", "Lighthouse.North.S02E03.1080p.WEB-DL-GRP"]
    # import: three files of season one, and one that isn't part of it
    folder = w.down / "NzbDownloads/TV Downloads/Lighthouse.North.S01.1080p.WEB-DL.H264-GRP"
    for n in (1, 2, 3):
        video(folder, f"lighthouse.north.s01e0{n}.1080p.web-dl.h264-grp.mkv")
    (folder / "lighthouse.north.s01e01.1080p.web-dl.h264-grp.en.srt").write_text("hello")
    video(folder / "Sample", "lighthouse.north.s01e01.sample.mkv", 1000)
    w.nzb.jobs["job0"].update(state="done", done=100)
    await round_(w)
    season = w.root / "Lighthouse North (2021)/Season 1"
    assert sorted(p.name for p in season.iterdir()) == [
        "Lighthouse North - S01E01 - Part 1 of 1 WEBDL-1080p.en.srt", "Lighthouse North - S01E01 - Part 1 of 1 WEBDL-1080p.mkv", "Lighthouse North - S01E02 - Part 2 of 1 WEBDL-1080p.mkv",
        "Lighthouse North - S01E03 - Part 3 of 1 WEBDL-1080p.mkv"]
    assert set(have(w, id)) == {(1, 1), (1, 2), (1, 3)} and w.nzb.gone == w.nzb.cleaned == ["Lighthouse.North.S01.1080p.WEB-DL.H264-GRP"]
    t = (await w.e.titles())[0]
    assert (t.state, t.have, t.total, t.seasons[0]["have"]) == ("partial", 3, 16, 3)
    # reading our own names back gives the same
    before = have(w, id)
    await w.e.look_at_files(id)
    assert have(w, id) == before


def texts(folder: Path, *names: str):
    for n in names:
        (folder / n).parent.mkdir(parents=True, exist_ok=True)
        (folder / n).write_text(n)


@run
async def test_subtitles_from_their_own_folder(w):
    name = "Lighthouse.North.S01E02.1080p.WEB-DL.H264-GRP"
    w.browser.rows = [row(name)]
    id = await add(w, 1001)
    folder = w.down / "NzbDownloads/TV Downloads" / name
    video(folder, name + ".mkv")
    texts(folder, name + ".nl.srt", "other.en.srt", "Info/3_Dutch.srt", "Subs/readme.txt", "Subs/2_English.srt", "Subs/10_English.srt", "Subs/3_English [SDH].srt", "Subs/4_Dutch.srt", "Subs/dut.forced.srt",
          "Subs/5_Greek.srt", "Subs/eng.idx", "Subs/eng.sub", "Subs/Lighthouse.North.S01E03.en.srt", "Subs/6_Danish.txt", "Subs/.hidden.srt")
    (folder / "Subs/7_Dutch.srt").write_text(name + ".nl.srt")          # the same as the one beside the video
    (folder / "Subs/8_French.srt").symlink_to("/etc/hostname")
    w.nzb.jobs["job0"].update(state="done", done=100)
    await round_(w)
    season, stem = w.root / "Lighthouse North (2021)/Season 1", "Lighthouse North - S01E02 - Part 2 of 1 WEBDL-1080p."
    assert {p.name.removeprefix(stem): p.read_text() for p in season.iterdir() if p.suffix != ".mkv"} == {
        "nl.srt": name + ".nl.srt", "2.nl.srt": "Subs/4_Dutch.srt", "nl.forced.srt": "Subs/dut.forced.srt", "en.srt": "Subs/2_English.srt", "2.en.srt": "Subs/10_English.srt",
        "en.sdh.srt": "Subs/3_English [SDH].srt", "el.srt": "Subs/5_Greek.srt", "en.idx": "Subs/eng.idx", "en.sub": "Subs/eng.sub"}
    assert w.nzb.cleaned == [name]
    seen = tracks.separate(w.root / have(w, id)[1, 2]["path"])
    assert sorted((t["language"], t["forced"], t["hi"], t["image"]) for t in seen) == [("el", False, False, False), ("en", False, False, False), ("en", False, False, False), ("en", False, False, True),
                                                                                     ("en", False, True, False), ("nl", False, False, False), ("nl", False, False, False), ("nl", True, False, False)]


@run
async def test_subtitle_folders_of_a_shared_season(w):
    name = "Lighthouse.North.S01.1080p.WEB-DL.H264-GRP"
    w.browser.rows = [row(name, 16000, "torrent")]
    await add(w, 1001)
    folder = w.down / "Torrent downloads/TV Downloads" / name
    one, two, three = (f"Lighthouse.North.S01E0{n}.1080p.WEB-DL.H264-GRP" for n in (1, 2, 3))
    for x in (one, two, f"{three}/{three}"):
        video((folder / x).parent, Path(x).name + ".mkv")
    texts(folder, f"Subs/{one}/2_English.srt", f"Subs/{one}/3_Dutch.srt", "Subs/Dutch/lighthouse.north.s01e02.srt", "Subs/1x02.eng.srt", "Subs/2_English.srt", "Subs/S01E07.en.srt", f"{three}/Subtitles/English.srt")
    before = {p: p.read_bytes() for p in folder.rglob("*") if p.is_file()}
    job = next(iter(w.vpn))
    job.update(state="seeding", done=100, result=f"Torrent downloads/TV Downloads/{name}")
    await round_(w)
    season = w.root / "Lighthouse North (2021)/Season 1"
    assert {p.name[19:25] + p.name.split("1080p")[1]: p.read_text() for p in season.iterdir() if p.suffix != ".mkv"} == {
        "S01E01.en.srt": f"Subs/{one}/2_English.srt", "S01E01.nl.srt": f"Subs/{one}/3_Dutch.srt", "S01E02.nl.srt": "Subs/Dutch/lighthouse.north.s01e02.srt", "S01E02.en.srt": "Subs/1x02.eng.srt",
        "S01E03.en.srt": f"{three}/Subtitles/English.srt"}
    assert not any(p.is_dir() for p in season.iterdir()) and before == {p: p.read_bytes() for p in folder.rglob("*") if p.is_file()}


@pytest.mark.parametrize("name, tag", [("2_English", "en"), ("eng", "en"), ("2_eng", "en"), ("English (2)", "en"), ("Dutch-SDH", "nl.sdh"), ("nl.hi", "nl.sdh"), ("2_hi", "hi"), ("Portuguese (BR)", "pt"), ("pt-br", "pt-br"), ("Nederlands.Forced", "nl.forced"),
                                       ("English_Dutch", ""), ("7", ""), ("abc.x264.nl", "nl"), ("abc.nl", "nl"), ("Signal.Box.S01E02.DUTCH.1080p.WEB-GRP", ""), ("Signal.Box.S01E02.DUTCH.1080p.WEB-GRP.en.forced", "en.forced"),
                                       ("Signal.Box.S01E02.Do.It", ""), ("E02.nl", "nl"), ("E03.nl", None), ("Signal.Box.S01E03.nl", None), ("Signal.Box.S01E02E03.nl", None)])
def test_what_a_subtitle_is_called(tmp_path, name, tag):
    v = video(tmp_path, "abc.mkv", 10)
    texts(tmp_path, f"subs/{name}.srt")
    found = subs.from_folders(tmp_path, [v], {v: ["Signal Box", "Do It"]}, "Signal.Box.S01E02.1080p.WEB-GRP")
    assert [t for _, t in found.get(v, [])] == ([] if tag is None else [tag])


def test_subtitles_that_could_be_of_another_video(tmp_path):
    a, release = video(tmp_path, "Signal.Box.S01E01.mkv", 10), "Signal.Box.S01.1080p.WEB-GRP"
    texts(tmp_path, "Subs/English.srt", "Subs/E01.en.srt")
    get = lambda source, found: [p.name for x in subs.from_folders(source, found, {a: []}, release).values() for p, _ in x]
    assert get(tmp_path, [a]) == ["E01.en.srt"]                 # only one of the season is there: whose is the other?
    assert get(a, [a]) == []                                    # a single file, with someone else's folder beside it
    b = video(tmp_path, "Signal.Box.S01E01.720p.mkv", 10)
    assert get(tmp_path, [a, b]) == []


@run
async def test_upgrade_goes_through_the_bin(w):
    old = video(w.root / "Lighthouse North (2021)/Season 01", "Lighthouse North - S01E01 - Part 1 HDTV-720p.mkv")
    (old.with_suffix(".nl.srt")).write_text("hoi")
    id = await add(w, 1001)
    assert have(w, id)[(1, 1)]["quality"] == "HDTV720p"
    assert judged(w, "Lighthouse.North.S01E01.720p.HDTV-GRP", size=1500).why == ["The picture quality of what you have is as good or better."]
    assert judged(w, "Lighthouse.North.S01E01.PROPER.720p.HDTV-GRP", size=1500).ok
    w.browser.rows = [row("Lighthouse.North.S01E01.1080p.WEB-DL-GRP")]
    await w.e.news()
    video(w.down / "NzbDownloads/TV Downloads/Lighthouse.North.S01E01.1080p.WEB-DL-GRP", "abcdef0123.mkv")
    w.nzb.jobs["job0"].update(state="done")
    await round_(w)
    # the folder style that was there is kept
    assert [p.name for p in (w.root / "Lighthouse North (2021)/Season 01").iterdir()] == ["Lighthouse North - S01E01 - Part 1 of 1 WEBDL-1080p.mkv"]
    bin_ = [p for p in (w.root / files.RECYCLE).rglob("*") if p.is_file()]
    assert sorted(p.name for p in bin_) == ["Lighthouse North - S01E01 - Part 1 HDTV-720p.mkv", "Lighthouse North - S01E01 - Part 1 HDTV-720p.nl.srt"]
    files.empty_bin(w.root)
    assert all(p.exists() for p in bin_)
    for p in bin_:
        os.utime(p, (time.time() - 31 * 86400,) * 2)
    assert sorted(files.empty_bin(w.root)) == sorted(p.name for p in bin_)
    assert not any(p.exists() for p in bin_)
    # a repack only counts for the group that made the first one
    assert not judged(w, "Lighthouse.North.S01E01.REPACK.1080p.WEB-DL-OTHER").ok
    assert judged(w, "Lighthouse.North.S01E01.REPACK.1080p.WEB-DL-GRP").ok


@run
async def test_deleting_from_the_bin(w):
    s = w.root / "Signal Box (2021)/Season 1"
    assert await w.e.in_bin() == [] and await w.e.delete_from_bin(["x"]) == 0
    kept = video(s, "Signal Box - S01E09 - Nine.mkv")
    for n in ("Signal Box - S01E01.mkv", "Signal Box - S01E01.extended.mkv", "Signal Box - S01E02.avi"):
        p = video(s, n)
        for tail in (".nl.srt", ".en.srt") if n.endswith("mkv") else ():
            p.with_name(p.stem + tail).write_text("x")
        files.recycle(p, w.root)
    alone = w.root / files.RECYCLE / "2026-01-01/Else/loose.nl.srt"
    alone.parent.mkdir(parents=True)
    alone.write_text("x")
    rows = {Path(x["path"]).name: x for x in await w.e.in_bin()}
    assert {k: x["subtitles"] for k, x in rows.items()} == {"Signal Box - S01E01.mkv": 2, "Signal Box - S01E01.extended.mkv": 2, "Signal Box - S01E02.avi": 0, "loose.nl.srt": 0}
    assert all(29.9 < (x["until"] - time.time()) / 86400 <= 30 for x in rows.values())
    # only what is in the list, whatever is asked
    assert await w.e.delete_from_bin([str(kept), "../Signal Box (2021)/Season 1/" + kept.name, "../../etc/passwd", ""]) == 0 and kept.exists()
    async with w.e.disk:            # doesn't wait for a file that is being copied
        assert await w.e.delete_from_bin([rows["Signal Box - S01E01.mkv"]["path"]]) == 1
    left = {p.name for p in (w.root / files.RECYCLE).rglob("*") if p.is_file()}
    assert left == {"Signal Box - S01E01.extended.mkv", "Signal Box - S01E01.extended.nl.srt", "Signal Box - S01E01.extended.en.srt", "Signal Box - S01E02.avi", "loose.nl.srt"}
    assert await w.e.delete_from_bin([x["path"] for x in rows.values()]) == 3 and await w.e.in_bin() == [] and kept.exists()
    said = [(x["what"], x["detail"]) for x in w.e.log()]
    assert ("You deleted from the bin: 1", "Signal Box - S01E01.mkv") in said and said[0][0] == "You deleted from the bin: 3"


@run
async def test_torrents_keep_sharing(w):
    w.browser.rows = [row("Signal.Box.S01E02.1080p.WEB-DL-GRP", protocol="torrent")]
    id = await add(w, 1006)
    source = video(w.down / "Torrent downloads/TV Downloads", "Signal.Box.S01E02.1080p.WEB-DL-GRP")
    source.rename(source.with_name(source.name + ".mkv"))
    w.vpn.jobs["job0"].update(state="seeding", name=source.name + ".mkv")
    await round_(w)
    assert set(have(w, id)) == {(1, 2)} and source.with_name(source.name + ".mkv").exists() and w.vpn.jobs


@run
async def test_scene_numbers(w):
    id = await add(w, 1004)
    assert "Kaze no Machi 13" in w.browser.asked and "Kaze no Machi S02E01" in w.browser.asked
    assert codes(judged(w, "[Group] Kaze no Machi - 15 [1080p].mkv")) == [(1, 15)]
    assert codes(judged(w, "Kaze.no.Machi.S02E03.1080p.WEB-DL-GRP")) == [(1, 15)]
    assert codes(judged(w, "[Group] Kaze no Machi Zoku - 03 [1080p].mkv")) == [(1, 15)]
    assert codes(judged(w, "City.of.Wind.S01E03.1080p.WEB-DL-GRP")) == [(1, 3)]
    assert codes(judged(w, "Kaze.no.Machi.S02.1080p.WEB-DL-GRP", size=20000)) == [(1, n) for n in range(13, 25)]
    assert codes(judged(w, "Kaze.no.Machi.S01E15.1080p.WEB-DL-GRP")) == []       # doesn't exist in scene numbers
    # TheXEM being away changes nothing
    w.web.down = True
    w.store.put("xem", w.e.guide.kept() | {"at": 0})
    w.e.guide.xem_kept = None
    await w.e.refresh(id)
    assert codes(judged(w, "Kaze.no.Machi.S02E03.1080p.WEB-DL-GRP")) == [(1, 15)]
    # a file that we named ourselves is not translated again
    video(w.root / "Kaze no Machi (2021)/Season 1", "Kaze no Machi - S01E15 - 015 - Part 15 of 1 WEBDL-1080p.mkv")
    await w.e.look_at_files(id)
    assert set(have(w, id)) == {(1, 15)}


@run
async def test_the_list_of_names_is_read_once(w):
    """With many series, reading it again for each of them let the app stand still for so long that the VPN was thought to be gone."""
    await add(w, 1004)
    await add(w, 1001)
    w.e = w.new()                   # after a restart it comes from the database
    read, get = [], w.store.get
    w.store.get = lambda key, *a: read.append(key) or get(key, *a)
    assert codes(judged(w, "[Group] Kaze no Machi Zoku - 03 [1080p].mkv")) == [(1, 15)]
    for n in range(1, 9):
        judged(w, f"Something.Else.S01E0{n}.1080p.WEB-DL-GRP")
    assert read.count("xem") == 1


@run
async def test_which_series(w):
    old, new = await add(w, 1002), await add(w, 1003)
    assert w.e.one(old)["path"] == "Harbor (1998)" and w.e.one(new)["path"] == "Harbor (2022)"
    assert not judged(w, "Harbor.S01E02.1080p.WEB-DL-GRP").episodes                 # could be both
    assert judged(w, "Harbor.2022.S01E02.1080p.WEB-DL-GRP").episodes[0]["series_id"] == new
    assert judged(w, "Harbor.1998.S01E02.1080p.WEB-DL-GRP").episodes[0]["series_id"] == old
    assert not judged(w, "Harbor.Nights.S01E02.1080p.WEB-DL-GRP").episodes


@run
async def test_daily_and_specials(w):
    await add(w, 1005)
    await add(w, 1006)
    assert codes(judged(w, f"Evening.Table.{day(-8).replace('-', '.')}.1080p.WEB-DL-GRP")) == [(2026, 2)]
    assert f"Evening Table {day(-8).replace('-', ' ')}" in w.browser.asked
    assert codes(judged(w, "Signal.Box.S00E07.The.Winter.Special.1080p.WEB-DL-GRP")) == [(0, 1)]
    assert codes(judged(w, "Signal.Box.S00E01.1080p.WEB-DL-GRP")) == []              # the number alone says nothing


@run
async def test_refusals(w):
    await add(w, 1001)
    w.browser.rows = []
    for title, kw, why in [
        ("Lighthouse.North.S01E01.2160p.WEB-DL-GRP", {"size": 5000}, "not in the quality profile"),
        ("Lighthouse.North.S01E01.GERMAN.1080p.WEB-DL-GRP", {}, "language"),
        ("Lighthouse.North.S01E01.1080p.WEB-DL-GRP", {"size": 60}, "Too small"),
        ("Lighthouse.North.S01E01.1080p.WEB-DL-GRP", {"size": 50000}, "Larger"),
        ("Lighthouse.North.S01E01.1080p.WEB-DL-GRP", {"protocol": "torrent", "seeds": 0}, "Nobody"),
        ("Lighthouse.North.S01E01.1080p.WEB-DL-GRP", {"locked": True}, "password"),
        ("Lighthouse.North.S01.DISC.1.1080p.BluRay.x264-GRP", {}, "disc"),
        ("Lighthouse.North.S09E01.1080p.WEB-DL-GRP", {}, "which episodes"),
        ("Some.Film.2020.1080p.WEB-DL-GRP", {}, ""),
    ]:
        c = judged(w, title, **kw)
        assert not c.ok and any(why in x for x in c.why), (title, c.why)
    SHOWS[6][1].append({"season": 1, "number": 4, "name": "Later", "airdate": day(5), "airstamp": stamp(5), "runtime": 45})
    await add(w, 1006)
    SHOWS[6][1].pop()
    assert "hasn't aired" in judged(w, "Signal.Box.S01E04.1080p.WEB-DL-GRP").why[0]
    assert "aired" in judged(w, "Signal.Box.S01.1080p.WEB-DL-GRP", size=6000).why[0]


@run
async def test_language(w):
    SHOWS[6][1][1]["name"] = "The Russian Guest"
    box, wind = await add(w, 1006), await add(w, 1004)
    SHOWS[6][1][1]["name"] = "Part 2 of 1"

    def ok(title, id=box, want="", size=2000):
        w.store.run("UPDATE series SET wanted_language=? WHERE id=?", want, id)
        c = w.e.judge(row(title, size))
        assert codes(c), title
        assert c.ok or all("anguage" in x or "dubbed" in x or "most likely" in x for x in c.why), (title, c.why)
        return c.ok
    S = "Signal.Box.S01E01."
    # the original version, English here
    assert ok(S + "1080p.WEB-DL-GRP") and ok(S + "ENGLISH.1080p.WEB-DL-GRP") and ok(S + "GERMAN.DL.1080p.WEB-DL-GRP") and ok(S + "iTA.ENG.1080p.WEB-DL-GRP") and ok(S + "FRENCH.MULTi.1080p.WEB-DL-GRP")
    assert not ok(S + "GERMAN.1080p.WEB-DL-GRP") and not ok(S + "DUTCH.1080p.WEB-DL-GRP") and not ok(S + "DUBBED.1080p.WEB-DL-GRP")
    assert ok("Signal.Box.S01E02.The.Russian.Guest.1080p.WEB-DL-GRP") and not ok("Signal.Box.S01E02.The.Russian.Guest.RUSSIAN.1080p.WEB-DL-GRP")
    # Japanese here, so an English dub is not the original
    K = "[Group] Kaze no Machi - 03 "
    assert ok(K + "[1080p].mkv", wind) and ok(K + "[Dual Audio][1080p].mkv", wind) and not ok(K + "(English Dub) [1080p].mkv", wind)
    assert ok(K + "(English Dub) [1080p].mkv", wind, "English")
    # another choice: then it has to be named
    assert ok(S + "DUTCH.1080p.WEB-DL-GRP", want="Dutch") and ok(S + "FLEMISH.1080p.WEB-DL-GRP", want="Dutch")
    assert not ok(S + "1080p.WEB-DL-GRP", want="Dutch") and not ok(S + "GERMAN.DL.1080p.WEB-DL-GRP", want="Dutch")
    assert ok(S + "GERMAN.1080p.WEB-DL-GRP", want="any")


@run
async def test_order(w):
    id = await add(w, 1001)
    s = w.e.one(id)
    parts = w.e.parts(id)

    async def first(*rows):
        w.browser.rows = list(rows)
        return (await w.e.look(s, parts, parts[:1], whole=False))[0][0].row
    hd, sd = row("Lighthouse.North.S01E01.1080p.WEB-DL-A"), row("Lighthouse.North.S01E01.720p.WEB-DL-A")
    assert await first(sd, hd) is hd
    t = row("Lighthouse.North.S01E01.1080p.WEB-DL-T", protocol="torrent", seeds=900)
    assert await first(t, hd) is hd                       # usenet before torrents
    more = row("Lighthouse.North.S01E01.1080p.WEB-DL-U", protocol="torrent", seeds=9000)
    assert await first(t, more) is more
    normal = row("Lighthouse.North.S01E01.1080p.WEB-DL-N", 45 * 95)
    assert await first(hd, normal) is normal
    proper = row("Lighthouse.North.S01E01.PROPER.1080p.WEB-DL-P", 1000)
    assert await first(normal, proper) is proper


@run
async def test_failure_takes_the_next(w):
    w.browser.rows = [row("Signal.Box.S01E01.1080p.WEB-DL-ONE"), row("Signal.Box.S01E01.1080p.WEB-DL-TWO", 1500), row("Signal.Box.S01E01.720p.WEB-DL-THREE"), row("Signal.Box.S01E01.720p.HDTV-FOUR")]
    w.browser.broken = {"Signal.Box.S01E01.1080p.WEB-DL-ONE"}
    id = await add(w, 1006)
    assert grabbed(w) == ["Signal.Box.S01E01.1080p.WEB-DL-TWO"]         # the first couldn't be fetched
    w.nzb.jobs["job0"].update(state="failed", message="Too much is missing.")
    w.browser.broken = {"Signal.Box.S01E01.1080p.WEB-DL-ONE"}
    await round_(w)
    await settle(w.e)
    assert grabbed(w) == ["Signal.Box.S01E01.720p.WEB-DL-THREE"]
    # a fake without a video is a failure as well
    folder = w.down / "NzbDownloads/TV Downloads/Signal.Box.S01E01.720p.WEB-DL-THREE"
    folder.mkdir(parents=True)
    (folder / "setup.exe").write_text("x")
    next(iter(w.nzb.jobs.values())).update(state="done")
    await round_(w)
    await settle(w.e)
    assert grabbed(w) == ["Signal.Box.S01E01.720p.HDTV-FOUR"] and not have(w, id)
    assert "Signal.Box.S01E01.720p.WEB-DL-THREE" in w.nzb.cleaned


@run
async def test_failure_during_a_search(w):
    """The search for the rest of the series is still going when the first download fails."""
    w.browser.rows = [row("Signal.Box.S01E01.1080p.WEB-DL-ONE"), row("Signal.Box.S01E01.720p.WEB-DL-TWO")]
    id = await add(w, 1006)
    w.nzb.jobs["job0"].update(state="failed", message="Broken")
    w.e.searching.add(id)
    await round_(w)
    assert not grabbed(w)
    w.e.searching.discard(id)
    await w.e.search(id, only=[-1])
    await settle(w.e)
    assert grabbed(w) == ["Signal.Box.S01E01.720p.WEB-DL-TWO"]


@run
async def test_search_that_could_not_be_done_comes_back(w):
    """A download fails just after a restart, when the VPN isn't there yet and no indexer can be asked."""
    w.browser.rows = [row("Signal.Box.S01E01.1080p.WEB-DL-ONE"), row("Signal.Box.S01E01.720p.WEB-DL-TWO")]
    await add(w, 1006)
    owed = lambda: w.store.get("series_owed", {})
    real = Browser.find

    async def nobody(*a):
        return [], ["The VPN is not connected"]
    w.browser.find = nobody
    w.nzb.jobs["job0"].update(state="failed", message="Broken")
    await round_(w)
    assert not grabbed(w) and [n for _, n in owed().values()] == [1]
    await w.e.search_owed()                 # not yet
    assert not grabbed(w)
    w.browser.find = lambda *a: real(w.browser, *a)
    w.e = w.new()                           # also after another restart
    w.store.put("series_owed", {k: [0, n] for k, (_, n) in owed().items()})
    await w.e.search_owed()
    await settle(w.e)
    assert grabbed(w) == ["Signal.Box.S01E01.720p.WEB-DL-TWO"] and not owed()


@run
async def test_search_cut_off_by_a_stop(w):
    w.browser.rows = [row("Signal.Box.S01E01.1080p.WEB-DL-ONE"), row("Signal.Box.S01E01.720p.WEB-DL-TWO")]
    await add(w, 1006)
    assert not w.store.get("series_owed")
    w.nzb.jobs["job0"].update(state="failed", message="Broken")
    w.e.later = lambda work: work.close()       # stopped before the search began
    await w.e.follow_downloads()
    w.store.put("series_owed", {k: [0, n] for k, (_, n) in w.store.get("series_owed").items()})
    w.e = w.new()
    await w.e.search_owed()
    assert "Signal.Box.S01E01.720p.WEB-DL-TWO" in grabbed(w)


@run
async def test_started_while_the_list_was_on_its_way(w):
    w.browser.rows = [row("Signal.Box.S01E01.1080p.WEB-DL-ONE")]
    await add(w, 1006)
    g = w.store.one("SELECT * FROM grabs")
    real = w.nzb.ask

    async def slow(method, path, **kw):
        out = await real(method, path, **kw)
        if method == "GET":                 # the list was made before this one was added
            w.store.run("UPDATE grabs SET created=? WHERE id=?", time.time() + .01, g["id"])
            return []
        return out
    w.nzb.ask = slow
    await w.e.follow_downloads()
    assert w.store.one("SELECT id FROM grabs")
    w.nzb.ask = real


@run
async def test_lost_downloads_are_found_again(w):
    w.browser.rows = [row("Signal.Box.S01E01.1080p.WEB-DL-ONE"), row("Signal.Box.S01E01.720p.WEB-DL-TWO")]
    await add(w, 1006)
    w.store.run("DELETE FROM grabs")
    w.nzb.jobs["job0"].update(state="failed", message="Broken", place="TV Downloads")
    w.nzb.jobs["mine"] = {"id": "mine", "name": "Signal.Box.S01E01.By.Hand", "state": "failed", "size": 1, "done": 0, "place": "Manual downloads"}
    w.nzb.jobs["odd"] = {"id": "odd", "name": "Nothing known", "state": "failed", "size": 1, "done": 0, "place": "TV Downloads"}
    await w.e.find_strays()
    await round_(w)
    assert len(w.nzb.jobs) == 3             # not at once: it may just have been started
    w.e.strays = {k: t - 1000 for k, t in w.e.strays.items()}
    await w.e.find_strays()
    await round_(w)
    assert sorted(grabbed(w)) == ["Signal.Box.S01E01.720p.WEB-DL-TWO", "Signal.Box.S01E01.By.Hand"]


@run
async def test_unpacked_in_the_series_folder(w):
    w.browser.rows = [row("Signal.Box.S01E01.1080p.WEB-DL-ONE")]
    id = await add(w, 1006)
    video(w.root / ".huisbios-incoming/job0/Signal.Box.S01E01.1080p.WEB-DL-ONE", "Signal.Box.S01E01.1080p.WEB-DL-ONE.mkv")
    w.nzb.jobs["job0"].update(state="done", result=".huisbios-incoming/job0/Signal.Box.S01E01.1080p.WEB-DL-ONE")
    await round_(w)
    assert list(have(w, id)) == [(1, 1)] and not grabbed(w) and len(list(w.root.rglob("*.mkv"))) == 1


@run
async def test_removed_while_it_is_being_filed(w):
    w.browser.rows = [row("Signal.Box.S01E01.1080p.WEB-DL-ONE"), row("Signal.Box.S01E01.720p.WEB-DL-TWO")]
    id = await add(w, 1006)
    folder = w.down / "NzbDownloads/TV Downloads/Signal.Box.S01E01.1080p.WEB-DL-ONE"
    video(folder, "Signal.Box.S01E01.1080p.WEB-DL-ONE.mkv")
    w.nzb.jobs["job0"].update(state="done")
    real, seen = files.disk.copy, []

    def copy(source, target, progress):
        seen.append(w.e.filing())
        assert w.e.removed("usenet", "job0")            # pressed halfway
        real(source, target, progress)
    files.disk.copy, rename = copy, Path.rename

    def other_disk(self, to):
        if "NzbDownloads" in str(self):
            raise OSError(18, "other disk")
        return rename(self, to)
    Path.rename = other_disk
    try:
        await round_(w)
        await round_(w)
    finally:
        files.disk.copy, Path.rename = real, rename
    assert seen == [{"job0"}] and not have(w, id) and not grabbed(w)          # gone everywhere, and nothing else is looked for
    assert not [p for p in w.root.rglob("*") if p.is_file()] and not await w.e.queue()
    assert w.nzb.cleaned == ["Signal.Box.S01E01.1080p.WEB-DL-ONE"] and not w.e.removed("usenet", "job0")


@run
async def test_removed_right_after_filing(w):
    """Filed, but not cleared yet: the folder still goes. Before, it stayed behind empty."""
    w.browser.rows = [row("Signal.Box.S01E01.1080p.WEB-DL-ONE")]
    id = await add(w, 1006)
    video(w.down / "NzbDownloads/TV Downloads/Signal.Box.S01E01.1080p.WEB-DL-ONE", "Signal.Box.S01E01.1080p.WEB-DL-ONE.mkv")
    w.nzb.jobs["job0"].update(state="done")
    clear, pressed = w.e.clear_up, []

    async def late():
        if have(w, id) and not pressed:
            pressed.append(w.e.removed("usenet", "job0"))
        await clear()
    w.e.clear_up = late
    await round_(w)
    await round_(w)
    assert pressed == [True] and set(have(w, id)) == {(1, 1)} and w.nzb.cleaned == ["Signal.Box.S01E01.1080p.WEB-DL-ONE"]
    assert not w.e.removed("usenet", "job0") and not w.e.removed("usenet", "someone else's") and not w.store.all("SELECT * FROM refused_releases")


@run
async def test_failures_share_a_line(w):
    e, now = w.e, time.time()

    def says(what, detail, series="Signal Box", ago=0):
        e.note(series, what, detail)
        w.store.run("UPDATE series_log SET created=? WHERE id=(SELECT MAX(id) FROM series_log)", now - ago)
    says("Downloading S01E01", "Old.One from Test", ago=3 * 86400)
    says("Download failed, looking for another", "Old.One: gone", ago=3 * 86400)
    says("Filed 1 episode", "Harbor.S01E01", "Harbor")
    for n in range(300):
        says(f"Downloading S01E0{1 + n % 2}", f"Tales from: Try {n} from Test")
        says("Download failed, looking for another", f"Tales from: Try {n}: too much: gone")
    says("Downloading S01E01", "Good from Test")
    says("Filed 1 episode", "Good")
    says("Download failed", "Unknown: gone")
    rows = e.log()
    assert [(x["series"], x["what"]) for x in rows] == [
        ("Signal Box", "Download failed"), ("Signal Box", "Filed 1 episode"), ("Signal Box", "Downloading S01E01"), ("Signal Box", "150 downloads failed for S01E02"),
        ("Signal Box", "150 downloads failed for S01E01"), ("Harbor", "Filed 1 episode"), ("Signal Box", "Download failed, looking for another"), ("Signal Box", "Downloading S01E01")]
    assert rows[3]["tries"][0] == "Tales from: Try 299: too much: gone" and len(rows[3]["tries"]) == 150 and "tries" not in rows[-2]
    assert len(e.log(2)) == 2 and len(w.store.all("SELECT * FROM series_log")) == 606


@run
async def test_torrent_on_the_same_disk_is_not_copied(w):
    title = "Signal.Box.S01E02.1080p.WEB-DL-GRP"
    w.browser.rows = [row(title, protocol="torrent")]
    id = await add(w, 1006)
    source = video(w.root / ".huisbios-torrents", title + ".mkv")
    w.vpn.jobs["job0"].update(state="seeding", name=source.name, shared=True)
    await round_(w)
    mine = next(p for p in w.root.rglob("*.mkv") if ".huisbios" not in str(p))
    assert set(have(w, id)) == {(1, 2)} and mine.samefile(source) and w.vpn.jobs
    size = source.stat().st_size
    source.unlink()                                 # sharing is over
    assert mine.stat().st_size == size


@run
async def test_progress_of_filing(w):
    title = "Signal.Box.S01E02.1080p.WEB-DL-GRP"
    w.browser.rows = [row(title, protocol="torrent")]
    await add(w, 1006)
    video(w.down / "Torrent downloads/TV Downloads", title + ".mkv", 1_000_000)
    w.vpn.jobs["job0"].update(state="seeding", name=title + ".mkv")
    real, seen, link = files.disk.copy, [], files.os.link

    def copy(source, target, progress):
        progress(250_000)
        seen.append(asyncio.run(w.e.queue())[0])
        progress(-250_000)
        real(source, target, progress)

    def no(*a):
        raise OSError(18, "other disk")
    files.disk.copy, files.os.link = copy, no
    try:
        async with w.e.disk:                        # something else is being filed
            await w.e.follow_downloads()
            q = (await w.e.queue())[0]
            assert q.state == "waiting for another import" and q.left == 0         # all there: not 0%
        await settle(w.e)
    finally:
        files.disk.copy, files.os.link = real, link
    assert (seen[0].state, seen[0].size, seen[0].left) == ("importing", 1_000_000, 750_000) and not w.e.copied


@run
async def test_unknown_videos_go_too(w):
    w.browser.rows = [row("Signal.Box.S01E01-E02.1080p.WEB-DL-GRP", 4000)]
    id = await add(w, 1006)
    folder = w.down / "NzbDownloads/TV Downloads/Signal.Box.S01E01-E02.1080p.WEB-DL-GRP"
    for name in ("Signal.Box.S01E01.1080p.WEB-DL-GRP.mkv", "Signal.Box.S01E02.1080p.WEB-DL-GRP.mkv", "Making of.mkv"):
        video(folder, name)
    w.nzb.jobs["job0"].update(state="done")
    await round_(w)
    assert set(have(w, id)) == {(1, 1), (1, 2)} and w.nzb.cleaned
    assert (folder / "Making of.mkv").exists() and len([p for p in w.root.rglob("*") if p.is_file()]) == 2


@run
async def test_two_videos_for_one_episode(w):
    w.browser.rows = [row("Signal.Box.S01.1080p.WEB-DL-GRP", 6000)]
    id = await add(w, 1006)
    folder = w.down / "NzbDownloads/TV Downloads/Signal.Box.S01.1080p.WEB-DL-GRP"
    video(folder, "Signal.Box.S01E01.1080p.WEB-DL-GRP.mkv")
    small = video(folder, "Signal.Box.S01E01.1080p.WEB-DL-GRP.Trailer.mkv", 90_000)
    w.nzb.jobs["job0"].update(state="done")
    await round_(w)
    assert have(w, id)[(1, 1)]["size"] == 300_000 and small.exists()


@run
async def test_torrents_that_stand_still(w):
    w.browser.rows = [row("Signal.Box.S01E01.1080p.WEB-DL-ONE", protocol="torrent")]
    await add(w, 1006)
    await round_(w)
    old = lambda: w.store.run("UPDATE grabs SET moved=?", time.time() - 13 * 3600)
    old()
    w.vpn.off = True
    await round_(w)
    w.vpn.off = False
    w.e.watched = {k: v - 13 * 3600 for k, v in w.e.watched.items()}      # the VPN was down all night
    await round_(w)
    assert grabbed(w)
    old()
    w.store.put("series_stalled", 24)
    await round_(w)
    assert grabbed(w)
    w.store.put("series_stalled", 12)
    w.vpn.jobs["job0"]["done"] = 2                                          # something came in
    await round_(w)
    assert grabbed(w)
    old()
    await round_(w)
    await settle(w.e)
    assert w.vpn.cleaned == ["Signal.Box.S01E01.1080p.WEB-DL-ONE"] and not grabbed(w)


@run
async def test_wrong_contents_are_not_filed(w):
    w.browser.rows = [row("Signal.Box.S01E01.1080p.WEB-DL-ONE")]
    id = await add(w, 1006)
    f = video(w.down / "NzbDownloads/TV Downloads/Signal.Box.S01E01.1080p.WEB-DL-ONE", "Signal.Box.S01E03.1080p.WEB-DL-ONE.mkv")
    w.nzb.jobs["job0"].update(state="done")
    await round_(w)
    assert f.exists() and not have(w, id) and "S01E03" in w.e.log()[1]["detail"] + w.e.log()[0]["detail"]
    assert w.nzb.cleaned == ["Signal.Box.S01E01.1080p.WEB-DL-ONE"] and not await w.e.queue()


@run
async def test_full_disk_is_tried_again(w):
    w.browser.rows = [row("Signal.Box.S01E01.1080p.WEB-DL-ONE")]
    id = await add(w, 1006)
    video(w.down / "NzbDownloads/TV Downloads/Signal.Box.S01E01.1080p.WEB-DL-ONE", "x.mkv")
    w.nzb.jobs["job0"].update(state="done")
    real, files.shutil.disk_usage = files.shutil.disk_usage, lambda p: type("D", (), {"free": 0})
    try:
        await round_(w)
        await round_(w)
        assert (await w.e.queue())[0].state == "import waiting" and not w.nzb.gone
    finally:
        files.shutil.disk_usage = real
    w.store.run("UPDATE grabs SET moved=moved-3600")
    await round_(w)
    assert set(have(w, id)) == {(1, 1)} and w.nzb.cleaned


@run
async def test_torrents_go_after_sharing(w):
    w.browser.rows = [row(f"Signal.Box.S01E0{n}.1080p.WEB-DL-GRP", protocol="torrent") for n in (1, 2)]
    id = await add(w, 1006)
    for n in (1, 2):
        name = f"Signal.Box.S01E0{n}.1080p.WEB-DL-GRP.mkv"
        video(w.down / "Torrent downloads/TV Downloads", name)
    for j in w.vpn:
        j.update(state="seeding", name=j["name"] + ".mkv")
    await round_(w)
    assert set(have(w, id)) == {(1, 1), (1, 2)} and not w.vpn.cleaned
    first, second = list(w.vpn)
    first["state"] = "done"                             # reached the ratio
    await round_(w)
    assert w.vpn.cleaned == [first["name"]]
    w.store.run("UPDATE grabs SET moved=moved-15*86400")
    w.vpn.off = True
    await round_(w)
    assert w.vpn.cleaned == [first["name"]]             # not reachable now, so later
    w.vpn.off = False
    await round_(w)
    assert w.vpn.cleaned == [first["name"], second["name"]] and set(have(w, id)) == {(1, 1), (1, 2)}
    assert not w.store.all("SELECT * FROM leftovers")


@run
async def test_removed_while_sharing(w):
    w.browser.rows = [row("Signal.Box.S01E01.1080p.WEB-DL-GRP", protocol="torrent")]
    id = await add(w, 1006)
    video(w.down / "Torrent downloads/TV Downloads", "Signal.Box.S01E01.1080p.WEB-DL-GRP.mkv")
    w.vpn.jobs["job0"].update(state="seeding", name="Signal.Box.S01E01.1080p.WEB-DL-GRP.mkv")
    await round_(w)
    assert w.e.torrents() == {"job0"} and not w.e.removed("torrent", "someone else's")
    assert w.e.removed("torrent", "job0")               # so its files go, whatever was ticked
    w.vpn.off = True
    await round_(w)
    w.vpn.off = False
    await round_(w)
    assert w.vpn.cleaned == ["Signal.Box.S01E01.1080p.WEB-DL-GRP.mkv"] and set(have(w, id)) == {(1, 1)} and not w.e.torrents()
    assert not w.store.all("SELECT * FROM refused_releases")


@run
async def test_file_with_two_episodes(w):
    """It stays until the last of its episodes has a file of its own."""
    s = w.root / "Signal Box (2021)/Season 1"
    both = video(s, "Signal.Box.S01E01E02.720p.HDTV-OLD.mkv")
    sub = both.with_suffix(".srt")
    sub.write_text("x")
    id = await add(w, 1006, "future")
    assert {f["path"] for f in have(w, id).values()} == {str(both.relative_to(w.root))} and len(have(w, id)) == 2
    for n in (1, 2):
        name = f"Signal.Box.S01E0{n}.1080p.WEB-DL-GRP"
        w.browser.rows = [row(name)]
        await w.e.search(id, only=[e["id"] for e in w.e.parts(id) if e["number"] == n and e["season"] == 1])
        await w.e.want_all(id)
        await settle(w.e)
        job = next(j for j in w.nzb if j["name"] == name)
        video(w.down / "NzbDownloads/TV Downloads" / name, name + ".mkv")
        job["state"] = "done"
        await round_(w)
        assert both.exists() == sub.exists() == (n == 1)
        await w.e.look_at_files(id)
        assert len(have(w, id)) == 2 and all((w.root / f["path"]).exists() for f in have(w, id).values()) and not w.e.doubles()
    assert len(list((w.root / ".huisbios-recycle").rglob("*OLD*"))) == 2


@run
async def test_double_files(w):
    s = w.root / "Signal Box (2021)/Season 1"
    best, extra = video(s, "Signal.Box.S01E01.1080p.WEB-DL-A.mkv"), video(s, "Signal.Box.S01E01.720p.HDTV-B.avi")
    same = [video(s, "Signal.Box.S01E02.720p.HDTV-C" + x) for x in (".avi", ".mkv")]
    for p in (best, extra, same[0]):
        p.with_suffix(".srt").write_text("x")
    video(s, "Signal.Box.S01E03.part1.720p.HDTV-D.mkv")
    id = await add(w, 1006, "future")
    path = lambda p: str(p.relative_to(w.root))
    assert {x["path"]: x["keep"] for x in w.e.doubles()}[path(extra)] == path(best)
    used = next(f for k, f in have(w, id).items() if k == (1, 2))["path"]
    other = next(path(p) for p in same if path(p) != used)
    assert {x["path"] for x in w.e.doubles()} == {path(extra), other}
    assert await w.e.bin_doubles([path(best), used, "../../etc/passwd"]) == 0 and best.exists()
    assert await w.e.bin_doubles([path(extra), other]) == 2 and not w.e.doubles()
    assert best.exists() and best.with_suffix(".srt").exists() and not extra.exists() and not extra.with_suffix(".srt").exists()
    assert (w.root / used).exists() and same[0].with_suffix(".srt").exists()       # the subtitles go with the one that stays
    # a file you chose yourself stays in use next to a better one
    e = next(e for e in w.e.parts(id) if e["file"] and e["file"]["path"] == path(best))
    w.store.run("UPDATE episodes SET file=? WHERE id=?", json.dumps(e["file"] | {"manual": True}), e["id"])
    video(s, "Signal.Box.S01E01.2160p.WEB-DL-Z.mkv")
    await w.e.look_at_files(id)
    assert have(w, id)[1, 1]["path"] == path(best) and [x["keep"] for x in w.e.doubles()] == [path(best)]


@run
async def test_daily_cleaning(w):
    s = w.root / "Signal Box (2021)/Season 1"
    id = await add(w, 1006, "future")
    half, late = video(s, ".Signal Box - S01E01 - One.partial"), video(s, "Signal Box - S01E02 - Two WEBDL-1080p.new.mkv")
    video(s, "Signal Box - S01E03 - Three WEBDL-1080p.mkv")
    twice, own = video(s, "Signal Box - S01E03 - Three WEBDL-1080p.new.mkv"), video(s, "the.brand.new.mkv")
    w.vpn.off, w.nzb.behind = True, [{"name": "Old.Show", "size": 2_000_000_000}]
    await w.e.sweep()
    assert not half.exists() and not late.exists() and not twice.exists() and own.exists()
    assert have(w, id)[1, 2]["path"].endswith("Two WEBDL-1080p.mkv") and len([p for p in (w.root / ".huisbios-recycle").rglob("*") if p.is_file()]) == 2
    assert "Cleaned up 2.0 GB of leftovers" in {x["what"] for x in w.e.log()}
    w.vpn.off = False
    await w.e.sweep()
    await w.e.sweep()
    assert (w.nzb.sweeps, w.vpn.sweeps) == (1, 1)       # once a day, and what couldn't be done comes later


@run
async def test_removing_a_series_stops_its_downloads(w):
    w.browser.rows = [row("Signal.Box.S01E01.1080p.WEB-DL-ONE")]
    id = await add(w, 1006)
    w.nzb.jobs["mine"] = {"id": "mine", "name": "My own", "state": "done", "size": 1, "done": 1, "result": "Manual downloads/My own"}
    await w.e.remove(id, False)
    await round_(w)
    assert w.nzb.cleaned == ["Signal.Box.S01E01.1080p.WEB-DL-ONE"] and list(w.nzb.jobs) == ["mine"]


@run
async def test_incomplete_season_is_not_taken_twice(w):
    w.browser.rows = [row("Lighthouse.North.S01.1080p.WEB-DL-GRP", 16000)]
    id = await add(w, 1001)
    video(w.down / "NzbDownloads/TV Downloads/Lighthouse.North.S01.1080p.WEB-DL-GRP", "Lighthouse.North.S01E01.1080p.WEB-DL-GRP.mkv")
    w.nzb.jobs["job0"].update(state="done")
    await round_(w)
    await w.e.search(id)
    assert set(have(w, id)) == {(1, 1)} and not grabbed(w)


@run
async def test_asking_again_lifts_the_block(w):
    title = "Signal.Box.S01E01.1080p.WEB-DL-ONE"
    w.browser.rows = [row(title)]
    id = await add(w, 1006)
    w.e.refuse({"release": "Harbor.2022.S01E01.1080p.WEB-DL-GRP", "source": "Test"}, "x")

    async def fail():
        next(iter(w.nzb)).update(state="failed", message="Broken")
        await round_(w)
        assert not grabbed(w)
    await fail()
    await w.e.search(id)
    assert not grabbed(w)                               # by itself it stays blocked
    await w.e.want_all(id)
    await settle(w.e)
    assert grabbed(w) == [title]
    await fail()
    await w.e.remove(id, False)
    await add(w, 1006)
    assert grabbed(w) == [title]
    assert [r["release"] for r in w.store.all("SELECT release FROM refused_releases")] == ["Harbor.2022.S01E01.1080p.WEB-DL-GRP"]


@run
async def test_missing_disk_is_not_missing_episodes(w):
    video(w.root / "Signal Box (2021)/Season 1", "Signal Box - S01E01 - Part 1 WEBDL-1080p.mkv")
    id = await add(w, 1006)
    assert have(w, id)
    w.root.rename(w.root.with_name("elsewhere"))
    w.root.mkdir()
    await w.e.look_at_files(id)
    assert have(w, id)


@run
async def test_trial_touches_nothing(w):
    w.store.put("series_mode", "trial")
    f = video(w.root / "Signal Box/Season 1", "Signal Box - S01E01 - Part 1 WEBDL-1080p.mkv")
    history = []

    class Sonarr:
        async def get(self, path, **kw):
            episodes = [{"id": n, "seasonNumber": 1, "episodeNumber": n, "airDate": day(-14 + 7 * (n - 1)), "monitored": n != 3} for n in (1, 2, 3)]
            if path == "episode" and kw["seriesId"] == 4:
                return [{"id": n, "seasonNumber": 1, "episodeNumber": n, "airDate": day(-400 + 7 * (n - 1)), "monitored": True, "hasFile": n < 4} for n in range(1, 7)]
            other = [{"id": 9, "seasonNumber": s, "episodeNumber": n, "airDate": day(-300), "monitored": True} for s in (1, 2, 3, 4) for n in range(1, 5)]
            return {"series": [{"id": 1, "tvdbId": 1006, "title": "Signal Box", "path": "/tv/Signal Box", "monitored": True, "qualityProfileId": 4, "seriesType": "standard"},
                               {"id": 2, "tvdbId": 1001, "title": "Lighthouse North", "path": "/tv/Lighthouse North", "monitored": True, "qualityProfileId": 4},
                               {"id": 4, "tvdbId": 1003, "title": "Harbor", "path": "/tv2/Harbor", "monitored": True, "qualityProfileId": 4},
                               {"id": 3, "tvdbId": 9999, "title": "Unknown One", "path": "/tv/x"}],
                    "qualityprofile": [{"id": 4, "items": [{"allowed": True, "quality": {"resolution": 1080}}, {"allowed": False, "quality": {"resolution": 2160}}]}],
                    "episode": episodes if kw.get("seriesId") == 1 else other, "history/since": history}[path]
    w.e.sonarr = Sonarr
    await w.e.copy_from(Sonarr())
    await settle(w.e)
    # what TVmaze doesn't have, or numbers differently, comes with Sonarr's list
    assert w.e.copying["copied"] == 4 and not w.e.copying["skipped"]
    harbor, light, box, unknown = w.e.every()
    assert unknown["maze"] == 0 and not unknown["warning"]
    assert harbor["warning"].startswith("Folder") and not harbor["monitored"]
    assert [e["monitored"] for e in w.e.parts(harbor["id"])] == [False] * 3 + [True] * 3      # Sonarr has the first three
    assert box["profile"] == 4 and box["path"] == "Signal Box" and set(have(w, box["id"])) == {(1, 1)}
    assert [e["monitored"] for e in w.e.parts(box["id"]) if e["season"]] == [True, True, False]
    assert not light["warning"] and light["monitored"] and {(e["season"], e["number"]) for e in w.e.parts(light["id"])} == {(s, n) for s in (1, 2, 3, 4) for n in range(1, 5)}
    w.browser.rows = [row("Signal.Box.S01E02.1080p.WEB-DL-GRP"), row("Signal.Box.S01E03.1080p.WEB-DL-GRP"), row("Lighthouse.North.S02E03.1080p.WEB-DL-GRP")]
    await w.e.news()
    await w.e.news()
    assert sorted(x["detail"] for x in w.e.log() if x["what"].startswith("Would")) == ["Lighthouse.North.S02E03.1080p.WEB-DL-GRP from Test", "Signal.Box.S01E02.1080p.WEB-DL-GRP from Test"]
    w.store.put("series_compared", time.time() - 9000)
    old = (NOW - timedelta(hours=1)).isoformat()
    history += [{"date": old, "sourceTitle": t, "series": {"tvdbId": 1006}, "episode": {"seasonNumber": 1, "episodeNumber": n}} for t, n in
                (("Signal.Box.S01E02.1080p.WEB-DL-GRP", 2), ("Signal.Box.S01E02.1080p.WEB-DL-OTHER", 2), ("Signal.Box.S01E03.1080p.WEB-DL-GRP", 3))]
    await w.e.compare_choices()
    assert [x["what"] for x in w.e.log(3)] == ["Only Sonarr took this", "Another choice than Sonarr", "Same choice as Sonarr"], w.e.log(3)
    assert not grabbed(w) and f.exists() and not (w.root / files.RECYCLE).exists()
    assert not await w.e.queue()


@run
async def test_manual_search(w):
    old = video(w.root / "Signal Box (2021)/Season 1", "Signal Box - S01E01 - Part 1 WEBDL-1080p.mkv")
    id = await add(w, 1006)
    await add(w, 1002)
    harbor = await add(w, 1003)
    w.browser.asked.clear()
    huge, tiny, other = row("Signal.Box.S01E01.2160p.WEB-DL-BIG", 90000), row("Signal.Box.S01E01.720p.WEB-DL-TINY", 5, "torrent", seeds=0), row("Signal.Box.S01E02.1080p.WEB-DL-GRP")
    vague, pack = row("Signal Box first part", 700), row("Signal.Box.S01.1080p.WEB-DL-GRP", 6000)
    w.browser.rows = [huge, tiny, other, vague, pack]
    eps_ = await w.e.episodes(id)
    one = next(e["id"] for e in eps_ if e["season"] == 1 and e["number"] == 1)
    found = {r["title"]: r for r in await w.e.releases(id, episode_id=one)}
    assert set(found) == {r["title"] for r in (huge, tiny, vague, pack)}           # everything but the other episode
    assert {found[r["title"]]["protocol"] for r in (huge, tiny)} == {"usenet", "torrent"} and [t for t, r in found.items() if r["ok"]] == [pack["title"]]
    assert w.browser.asked == ["Signal Box S01E01"] * 2 + ["Signal Box S01"] * 2
    assert found[pack["title"]]["subs"]["points"] == 0
    w.browser.rows[4] = pack | {"subs": ["English", "Dutch"]}
    everything = await w.e.releases(id)
    known = next(r for r in everything if r["title"] == pack["title"])["subs"]
    assert (known["points"], known["listed"]) == (6, ["en", "nl"])
    w.browser.rows[4] = pack
    assert len(everything) == 5
    # one with a name that says nothing is only possible where you say what it is
    with pytest.raises(ConnectorError, match="manual search of the season"):
        await w.e.grab(next(r["guid"] for r in everything if r["title"] == vague["title"]), 0)
    # what the file you have lacks, when that is certain
    w.browser.rows[4] = pack | {"subs": ["English", "Dutch"]}
    danish = {"language": "da", "forced": False}
    for built_in, missing in (([danish], ["nl", "en"]), ([danish, {"language": "en", "forced": False}, {"language": "nl", "forced": True}], ["nl"]), ([{"language": "", "forced": False}], []), (None, [])):
        with mock.patch.object(tracks, "look", lambda p: {"built_in": built_in, "separate": []}):
            rows = {r["title"]: r["subs"] for r in await w.e.releases(id, episode_id=one)}
        assert (rows[pack["title"]]["missing"], rows[pack["title"]]["files"]) == (missing, 1) and rows[huge["title"]]["missing"] == []
    w.browser.rows[4] = pack
    # a lower quality, far too small, with nobody sharing it: chosen is chosen, and it replaces what was there
    await w.e.releases(id, episode_id=one)
    await w.e.grab(tiny["title"], 0)
    f = video(w.down / "Torrent downloads/TV Downloads/Signal.Box.S01E01.720p.WEB-DL-TINY", "completely.different.S01E03.mkv")
    next(iter(w.vpn)).update(state="seeding")
    await round_(w)
    now = have(w, id)[(1, 1)]
    assert now["quality"] == "WEBDL720p" and now["manual"] and not old.exists() and f.exists()
    assert any(p.name == old.name for p in (w.root / files.RECYCLE).rglob("*"))
    # and nothing replaces it by itself
    w.browser.rows = [row("Signal.Box.S01E01.1080p.WEB-DL-NEW")]
    await w.e.news()
    assert "You chose" in judged(w, "Signal.Box.S01E01.1080p.WEB-DL-NEW").why[0] and "WEB-DL-NEW" not in str(grabbed(w))
    # the vague one, for this episode
    w.browser.rows = [vague]
    await w.e.releases(id, episode_id=one)
    await w.e.grab(vague["title"], 0)
    folder = w.down / "NzbDownloads/TV Downloads/Signal Box first part"
    video(folder, "aaa.mkv")
    video(folder, "bbb.mkv", 100_000)
    next(j for j in w.nzb if j["name"] == vague["title"]).update(state="done")
    await round_(w)
    assert have(w, id)[(1, 1)]["size"] == 300_000 and have(w, id)[(1, 1)]["quality"] == "Unknown"
    # a name that two series have is clear once you search from one of them
    w.browser.rows = [row("Harbor.S01E02.1080p.WEB-DL-GRP")]
    assert not judged(w, "Harbor.S01E02.1080p.WEB-DL-GRP").episodes
    assert (await w.e.releases(harbor))[0]["ok"]
    await w.e.grab("Harbor.S01E02.1080p.WEB-DL-GRP", 0)
    assert w.store.one("SELECT series_id s FROM grabs ORDER BY id DESC LIMIT 1")["s"] == harbor


@run
async def test_the_rest_of_the_contract(w):
    id = await add(w, 1006, "future")
    assert not w.browser.asked and not any(e["monitored"] for e in w.e.parts(id))
    await w.e.watch_season(id, 1, True)
    await settle(w.e)
    assert (await w.e.missing())["total"] == 3
    assert len(await w.e.calendar(NOW - timedelta(days=16), NOW)) == 3
    w.browser.rows = [row("Signal.Box.S01E01.1080p.WEB-DL-GRP"), row("Signal.Box.S01E01.480p.WEB-DL-GRP", 400)]
    found = await w.e.releases(id, episode_id=(await w.e.episodes(id))[1]["id"])
    assert [r["ok"] for r in found] == [True, False] and "profile" in found[1]["why"][0]
    await w.e.grab(found[1]["guid"], 0)                 # by hand everything is allowed
    q = await w.e.queue()
    assert q[0].label == "Signal Box S01E01"
    await w.e.drop(q[0].id, True)
    await settle(w.e)
    assert w.nzb.gone == ["Signal.Box.S01E01.480p.WEB-DL-GRP"] and grabbed(w) == ["Signal.Box.S01E01.1080p.WEB-DL-GRP"]
    f = video(w.root / "Signal Box (2021)/Season 1", "Signal Box - S01E03 - Part 3 WEBDL-1080p.mkv")
    await w.e.look_at_files(id)
    await w.e.remove(id, True)
    assert not f.exists() and any(p.name == f.name for p in (w.root / files.RECYCLE).rglob("*"))
    assert await w.e.titles() == [] and not w.store.all("SELECT * FROM episodes")
    assert (w.root / "Other").exists()
    with pytest.raises(ConnectorError):
        await w.e.add("tvdb:424242")


def test_file_names():
    q = files.names.Quality("WEBDL1080p")
    s = {"title": "What: Now? / Then", "year": 2020, "kind": "standard"}
    e = {"season": 1, "number": 2, "title": "A/B: C" + "é" * 300, "absolute": 2, "date": "2020-01-01"}
    name = files.file_name(s, [e], q)
    assert name.startswith("What - Now + Then - S01E02 - A+B - Cé") and name.endswith(" WEBDL-1080p") and len(name.encode()) < 245
    assert files.folder_name(s | {"title": "../../etc"}) == "+..+etc (2020)"
    json.dumps(name)


def test_downloads_of_every_downloader(w):
    """The series that Thuisbios downloads itself count in the line above the list, once."""
    from server.connectors.torrents import BuiltinTorrents
    from server.hub import Hub

    async def go():
        w.browser.rows = [row("Signal.Box.S01E01.1080p.WEB-DL-GRP", protocol="torrent")]
        await add(w, 1006)
        w.vpn.jobs["mine"] = {"hash": "mine", "name": "Holiday", "size": 50, "done": 10, "state": "paused", "error": ""}
        w.vpn.jobs["shared"] = {"hash": "shared", "name": "Old", "size": 50, "done": 50, "state": "seeding", "error": ""}
        w.vpn.jobs["job0"]["error"] = ""
        hub, asked, real = Hub(w.store), [], w.vpn.ask

        async def ask(method, path, **kw):
            if path == "/status":
                return {"down": 3_000_000, "settings": {"down_kb": 0}}
            if method == "POST":
                return asked.append(path)
            return await real(method, path, **kw)
        w.vpn.ask, w.vpn.state = ask, "on"
        hub.own_series, hub.live["torrents"] = w.e, BuiltinTorrents(w.vpn)
        d = await hub.downloads()
        assert (d["status"]["speed"], d["status"]["left"], d["status"]["paused"]) == (3_000_000, 99 + 40, False)
        assert [(r["release"], r.get("own", False)) for r in d["rows"]] == [("Signal.Box.S01E01.1080p.WEB-DL-GRP", False), ("Holiday", True)]
        await hub.every_downloader(lambda x: x.pause())
        await hub.every_downloader(lambda x: x.resume())
        assert asked == ["/torrents/job0/pause", "/torrents/mine/resume"]
        w.vpn.state = "off"
        assert (await hub.downloads())["status"] is None
    asyncio.run(go())


def test_subtitles_in_a_name():
    for title, langs, several in (("Signal.Box.S02.Retail.DKsubs.1080p.WEB-DL-GRP", ["da"], ""), ("Signal.Box.S02.NORDiC.1080p.WEB-DL-GRP", ["da", "sv", "no", "fi"], ""),
                                  ("Signal.Box.S02.1080p.WEB-DL.NL.Subs-GRP", ["nl"], ""), ("Signal.Box.S02.1080p.WEB-DL.NLSUBBED-GRP", ["nl"], ""), ("Signal.Box.S02E01.Dutch.Subs.1080p-GRP", ["nl"], ""),
                                  ("Signal Box S02 1080p EN+NL subs", ["en", "nl"], ""), ("Signal.Box.S02.1080p.Subs.NL.EN-GRP", ["nl", "en"], ""), ("Signal.Box.S02.MULTi.SUBS.1080p-GRP", [], "subs"),
                                  ("Signal.Box.S02.MULTi.1080p.WEB-GRP", [], "audio"), ("The.Dutch.Subs.S02.1080p.WEB-DL-GRP", [], ""), ("Signal.Box.S02.1080p.WEB-DL-SUBMERGE", [], ""), ("Signal.Box.S02.1080p.No.Subs-GRP", [], "")):
        assert hints.in_name(title) == (langs, several), title
    assert hints.from_indexer(["Dutch / English / English", "fra", "Portuguese (BR)", "Klingon", ""]) == ["nl", "en", "fr", "pt", "Klingon"]
    points = lambda title, *subs: hints.read({"title": title, "subs": list(subs)})["points"]
    assert [points("X.S01.1080p", "English", "Dutch"), points("X.S01.1080p", "Dutch"), points("X.S01.MULTi.1080p", "English"), points("X.S01.MULTi.1080p"), points("X.S01.1080p"), points("X.S01.1080p", "Danish"), points("X.S01.EN+NL.Subs.1080p"), points("X.S01.NL.Subs.1080p")] == [6, 4, 2, 1, 0, -1, 6, 4]


@run
async def test_subtitles_in_the_choice(w):
    """A season in one piece against separate episodes, first as a preview and then for real."""
    id = await add(w, 1001, "future")
    name = "Lighthouse.North.S02"
    danish, plain, english = row(f"{name}.DKsubs.1080p.WEB-DL-A", 14000, days=1), row(f"{name}.1080p.WEB-DL-B", 14000), row(f"{name}.1080p.WEB-DL-C", 14000, subs=["English"])
    dutch = row(f"{name}.Dutch.Subs.1080p.WEB-DL-D", 14000, "torrent")
    one = lambda n, tag="", **kw: row(f"{name}E{n:02}.{tag}1080p.WEB-DL-E", 1800, **kw)

    def answer(rows):
        async def find(source, query, category, protocol):
            w.browser.asked.append(query)
            last = query.split()[-1].lower() if query else ""
            return [r for r in rows if r["protocol"] == protocol and (not last or f".{last}." in r["title"].lower())], []
        w.browser.find = find

    async def picks(*rows):
        answer(rows)
        r = await w.e.would_pick(id, 2)
        assert not w.store.all("SELECT * FROM grabs") and not w.nzb.jobs and not w.vpn.jobs
        return {(x["title"], "all" if x["all"] else tuple(x["episodes"])) for x in r["picks"]}, r
    every = tuple(range(1, 9))
    assert (await picks(danish))[0] == {(danish["title"], "all")}                      # better than nothing
    assert (await picks(danish, plain, english, dutch))[0] == {(dutch["title"], "all")}
    assert (await picks(danish, plain, english))[0] == {(english["title"], "all")}
    assert (await picks(plain, *(one(n, subs=["English"]) for n in every)))[0] == {(plain["title"], "all")}         # nothing known is no reason to take it apart
    assert (await picks(danish, row(f"{name}.720p.Dutch.Subs.WEB-DL-F", 9000), one(1, "720p.").copy() | {"title": f"{name}E01.720p.Dutch.Subs.WEB-DL-F"}))[0] == {(danish["title"], "all")}     # not for a worse picture
    assert (await picks(english, one(3, "Dutch.Subs."), one(4)))[0] == {(one(3, "Dutch.Subs.")["title"], (3,)), (english["title"], (1, 2, 4, 5, 6, 7, 8))}
    found, r = await picks(danish, one(1, subs=["English"]), one(2), one(3, "DKsubs."))
    assert found == {(one(1)["title"], (1,)), (one(2)["title"], (2,)), (danish["title"], (3, 4, 5, 6, 7, 8))} and not r["missing"] and r["sources"][0]["listed"] == 1
    found, r = await picks(one(1), one(2, "HC."))
    assert found == {(one(1)["title"], (1,))} and r["missing"] == [2, 3, 4, 5, 6, 7, 8]
    # Dutch and English together go before only Dutch, also as separate episodes
    assert (await picks(dutch, one(1, subs=["Dutch", "English"])))[0] == {(one(1)["title"], (1,)), (dutch["title"], (2, 3, 4, 5, 6, 7, 8))}
    # in another order
    low = row(f"{name}E01.720p.Dutch.Subs.WEB-DL-F", 1500)
    order = lambda *first: w.store.put("series_order", [*first, *(k for k in choose.ORDER if k not in first)])
    order("dutch")
    assert (await picks(english, low))[0] == {(low["title"], (1,)), (english["title"], (2, 3, 4, 5, 6, 7, 8))}
    order("season")
    assert (await picks(dutch, one(1, subs=["Dutch", "English"])))[0] == {(dutch["title"], "all")}
    assert (await picks(danish, one(1, "Dutch.Subs.")))[0] == {(danish["title"], "all")}
    order("english")
    assert (await picks(plain, one(1, subs=["English"]), dutch))[0] == {(one(1)["title"], (1,)), (dutch["title"], (2, 3, 4, 5, 6, 7, 8))}
    w.store.put("series_order", ["quality"])            # broken, so the standard one
    assert w.e.order() == choose.ORDER
    w.store.put("series_order", ["season", "english", "quality", "dutch", "other"])     # saved before there was a line for both
    assert w.e.order() == ["season", "english", "quality", "both", "dutch", "other"] and w.e.order() == w.e.order()
    w.store.put("series_order", choose.ORDER)
    # for real, and not with what the previews above found
    w.e.kept.asked.clear()
    answer([danish, one(1, subs=["English"]), one(2, subs=["Dutch", "English"])])
    await w.e.watch_season(id, 2, True)
    await settle(w.e)
    assert sorted(grabbed(w)) == sorted([danish["title"], one(1)["title"], one(2)["title"]])
    ids = {e["number"]: e["id"] for e in w.e.parts(id) if e["season"] == 2}
    held = lambda: {g["release"]: set(json.loads(g["episodes"])) for g in w.store.all("SELECT * FROM grabs WHERE state='downloading'")}
    assert held()[danish["title"]] == {ids[n] for n in range(3, 9)}
    # both separate ones fail, and there is no other: the season that is on its way holds them, and isn't downloaded twice
    for j in list(w.nzb):
        if j["name"] != danish["title"]:
            j["state"] = "failed"
    await round_(w)
    assert held() == {danish["title"]: set(ids.values())} and grabbed(w).count(danish["title"]) == 1


def history(w) -> dict[str, dict]:
    """Why each download in the history was taken, by release."""
    s = Stats(w.store)
    return {x["release"]: s.why(x["id"])["pick"] for x in s.downloads("series")["rows"] if x["explained"]}


@run
async def test_why_episodes_of_a_season(w):
    id = await add(w, 1001, "future")
    name = "Lighthouse.North.S02"
    danish = row(f"{name}.DKsubs.1080p.WEB-DL-A", 14000, days=1)
    one, two = row(f"{name}E01.1080p.WEB-DL-E", 1800, subs=["English"]), row(f"{name}E02.1080p.WEB-DL-E", 1800, subs=["Dutch", "English"])

    async def find(source, query, category, protocol):
        last = query.split()[-1].lower() if query else ""
        return [r for r in (danish, one, two) if r["protocol"] == protocol and (not last or f".{last}." in r["title"].lower())], []
    w.browser.find = find
    await w.e.watch_season(id, 2, True)
    await settle(w.e)
    why = history(w)
    assert set(why) == {danish["title"], one["title"], two["title"]}
    # taken on its own, only because of the subtitles
    a = why[one["title"]]
    assert (a["verdict"], a["season"], a["episodes"]) == ("preference", "apart", [[2, 1]]) and a["instead"]["title"] == danish["title"]
    # the rest came with the season
    b = why[danish["title"]]
    assert (b["verdict"], b["season"], b["episodes"]) == ("only", "rest", [[2, n] for n in range(3, 9)])
    job = next(j for j in w.nzb if j["name"] == one["title"])
    folder = w.down / "NzbDownloads/TV Downloads" / one["title"]
    video(folder, one["title"] + ".mkv")
    (folder / (one["title"] + ".en.srt")).write_text("hi")
    job["state"] = "done"
    await round_(w)
    assert history(w)[one["title"]]["came"] == {"text": ["en"], "some": [], "pictures": [], "unnamed": False, "unread": True}


@run
async def test_a_season_apart_for_subtitles_also_from_bluray_to_web(w):
    """Separate WEB episodes with Dutch subtitles go before a Bluray season without, unless Bluray goes first. A better source alone takes nothing apart."""
    id = await add(w, 1001, "future")
    name = "Lighthouse.North.S02"
    disc, streamed = row(f"{name}.1080p.BluRay.x264-A", 14000), row(f"{name}.1080p.WEB-DL-B", 14000)
    episode = lambda tag, **kw: [row(f"{name}E{n:02}.1080p.{tag}-E", 1800, **kw) for n in range(1, 9)]

    async def picks(*rows):
        async def find(source, query, category, protocol):
            last = query.split()[-1].lower() if query else ""
            return [r for r in rows if r["protocol"] == protocol and (not last or f".{last}." in r["title"].lower())], []
        w.browser.find = find
        return {(x["title"], "all" if x["all"] else tuple(x["episodes"])) for x in (await w.e.would_pick(id, 2))["picks"]}
    apart = {(x["title"], (n,)) for n, x in enumerate(episode("WEB-DL", subs=["Dutch", "English"]), 1)}
    assert await picks(disc, *episode("WEB-DL", subs=["Dutch", "English"])) == apart
    assert await picks(streamed, *episode("BluRay")) == {(streamed["title"], "all")}
    w.store.put("series_bluray_first", True)
    assert await picks(disc, *episode("WEB-DL", subs=["Dutch", "English"])) == {(disc["title"], "all")}


@run
async def test_why_a_season_in_one_piece(w):
    id = await add(w, 1001, "future")
    english, plain = row("Lighthouse.North.S02.1080p.WEB-DL-C", 14000, subs=["English"]), row("Lighthouse.North.S02.1080p.WEB-DL-B", 14000)
    w.browser.rows = [plain, english]
    await w.e.watch_season(id, 2, True)
    await settle(w.e)
    a = history(w)[english["title"]]
    assert (a["verdict"], a["season"], a["instead"]["title"]) == ("preference", "whole", plain["title"])
    assert [(x["title"], x["behind"]) for x in a["others"]] == [(plain["title"], "english")]


@run
async def test_why_one_episode(w):
    await add(w, 1006, "future")
    id = w.e.every()[0]["id"]
    w.store.run("UPDATE episodes SET monitored=1 WHERE series_id=? AND season=1 AND number=2", id)
    w.store.run("UPDATE series SET monitored=1 WHERE id=?", id)
    plain, dutch = row("Signal.Box.S01E02.1080p.WEB-DL-A"), row("Signal.Box.S01E02.Dutch.Subs.1080p.WEB-DL-B", days=9)
    broken = row("Signal.Box.S01E02.EN+NL.Subs.1080p.WEB-DL-C")
    w.browser.rows = [plain, dutch, broken]
    real = w.e.download

    async def download(r):
        if r["title"] == broken["title"]:
            raise ConnectorError("No.")
        return await real(r)
    w.e.download = download
    await w.e.search(id)
    a = history(w)[dutch["title"]]
    assert a["verdict"] == "preference" and a["season"] is None and a["instead"]["title"] == plain["title"] and a["episodes"] == [[1, 2]]
    assert [(x["title"], x["behind"]) for x in a["others"]] == [(broken["title"], "failed"), (plain["title"], "dutch")]


@run
async def test_why_from_the_newest_uploads(w):
    await add(w, 1006, "future")
    id = w.e.every()[0]["id"]
    w.store.run("UPDATE episodes SET monitored=1 WHERE series_id=? AND season=1", id)
    w.store.run("UPDATE series SET monitored=1 WHERE id=?", id)
    both = row("Signal.Box.S01E02.EN+NL.Subs.1080p.WEB-DL-C")
    w.browser.rows = [both]
    await w.e.news()
    a = history(w)[both["title"]]
    assert a["verdict"] == "fresh" and a["how"] == "news"


@run
async def test_dutch_subtitles_are_not_lost(w):
    """A repaired or better release doesn't take the place of one with Dutch subtitles, unless the picture counts more."""
    id = await add(w, 1006)
    f = video(w.root / "Signal Box (2021)/Season 1", "Signal Box - S01E01 - Part 1 WEBDL-1080p.mkv")
    await w.e.look_at_files(id)
    proper, better = "Signal.Box.S01E01.PROPER.1080p.WEB-DL-GRP", "Signal.Box.S01E01.1080p.BluRay.x264-GRP"
    assert judged(w, proper).ok and judged(w, better, size=5000).ok
    e = w.store.one("SELECT id, file FROM episodes WHERE file IS NOT NULL")
    w.store.run("UPDATE episodes SET file=? WHERE id=?", json.dumps(json.loads(e["file"]) | {"subs": ["en", "nl"]}), e["id"])
    assert "Dutch" in judged(w, proper).why[0] and judged(w, proper, subs=["Dutch"]).ok
    # Bluray instead of WEB of the same resolution is no reason to lose them, unless Bluray goes first
    assert "Dutch" in judged(w, better, size=5000).why[0] and judged(w, better, size=5000, subs=["Dutch"]).ok
    w.store.put("series_bluray_first", True)
    assert judged(w, better, size=5000).ok
    w.store.put("series_order", ["dutch", *(k for k in choose.ORDER if k != "dutch")])
    assert "Dutch" in judged(w, better, size=5000).why[0] and judged(w, better, size=5000, subs=["Dutch"]).ok
    # what a file holds is written down when it is filed
    w.browser.rows = [row("Signal.Box.S01E02.1080p.WEB-DL-GRP")]
    await w.e.search(id)
    folder = w.down / "NzbDownloads/TV Downloads/Signal.Box.S01E02.1080p.WEB-DL-GRP"
    video(folder, "Signal.Box.S01E02.1080p.WEB-DL-GRP.mkv")
    (folder / "Signal.Box.S01E02.1080p.WEB-DL-GRP.nl.srt").write_text("hoi")
    next(iter(w.nzb)).update(state="done")
    await round_(w)
    assert have(w, id)[(1, 2)]["subs"] == ["nl"]


@run
async def test_dutch_subtitles_in_the_news(w):
    await add(w, 1006, "future")
    id = w.e.every()[0]["id"]
    plain, dutch, old = row("Signal.Box.S01E02.1080p.WEB-DL-A"), row("Signal.Box.S01E02.Dutch.Subs.1080p.WEB-DL-B", days=9), row("Signal.Box.S01E02.720p.Dutch.Subs.WEB-DL-C")
    w.store.run("UPDATE episodes SET monitored=1 WHERE series_id=? AND season=1", id)
    w.store.run("UPDATE series SET monitored=1 WHERE id=?", id)
    async def find(source, query, category, protocol):
        return [r for r in ([plain, old] if not query else [plain, dutch, old]) if r["protocol"] == protocol], []
    w.browser.find = find
    await w.e.news()
    assert grabbed(w) == [dutch["title"]]


@run
async def test_subtitles_in_the_picture_are_skipped(w):
    await add(w, 1006)
    for name in ("HC.1080p.WEB-DL-GRP", "1080p.HARDSUB.WEB-DL-GRP", "1080p.WEB-DL.Hardcoded.Eng.Subs-GRP", "Hard.Subs.1080p.WEB-DL-GRP", "KORSUB.1080p.WEB-DL-GRP", "1080p.WEB-DL.HardSubbed-GRP"):
        assert "part of the picture" in " ".join(judged(w, f"Signal.Box.S01E01.{name}").why), name
    for name in ("DKsubs.1080p.WEB-DL-GRP", "1080p.WEB-DL.NL.Subs-GRP", "1080p.WEB-DL.SUBBED-GRP", "1080p.WEB-DL-HC", "Hard.Landing.1080p.WEB-DL-GRP", "Softsubs.1080p.WEB-DL-GRP"):
        assert judged(w, f"Signal.Box.S01E01.{name}").why == [], name


@run
async def test_subtitles_are_not_the_language_that_is_spoken(w):
    id = await add(w, 1006)
    for name in ("Dutch.Subs.1080p.WEB-DL", "1080p.WEB-DL.DUTCH.SUBBED", "1080p.WEB-DL.Subs.Dutch", "1080p.Danish+Dutch.Subs.WEB-DL", "DutchSubs.1080p.WEB-DL", "1080p.WEB-DL.English.Dutch.Subs"):
        assert judged(w, f"Signal.Box.S01E01.{name}-GRP").why == [], name
    for name, language in (("DUTCH.1080p.WEB-DL", "Dutch"), ("FRENCH.1080p.ENG.SUBS.WEB-DL", "French"), ("DUTCH.1080p.Dutch.Subs.WEB-DL", "Dutch"), ("DUTCH.NL.Subs.1080p.WEB-DL", "Dutch"), ("GERMAN.1080p.WEB-DL.SUBMERGE", "German")):
        assert language in judged(w, f"Signal.Box.S01E01.{name}-GRP").why[0], name
    # and someone who wants Dutch speech isn't served with Dutch subtitles
    w.store.run("UPDATE series SET wanted_language='Dutch' WHERE id=?", id)
    assert judged(w, "Signal.Box.S01E01.DUTCH.1080p.WEB-DL-GRP").ok and not judged(w, "Signal.Box.S01E01.Dutch.Subs.1080p.WEB-DL-GRP").ok


@run
async def test_what_a_search_came_to(w):
    w.browser.rows = [row("Signal.Box.S01E01.1080p.WEB-DL-ONE"), row("Signal.Box.S01E02.1080p.WEB-DL-NONE", protocol="torrent", seeds=0)]
    id = await add(w, 1006)
    ids = {e["number"]: e["id"] for e in w.e.parts(id) if e["season"] == 1}
    items = lambda: w.e.looked(id)["items"]
    assert [items()[ids[n]]["last"]["state"] for n in (1, 2, 3)] == ["taken", "unsuitable", "nothing"]
    assert items()[ids[2]]["last"]["why"] == [["Nobody is sharing it.", 1]]
    assert [items()[ids[n]]["next"]["state"] for n in (1, 2, 3)] == ["busy", "planned", "planned"]
    await w.e.by_hand(id, episode_id=ids[2])
    assert (items()[ids[2]]["last"]["state"], items()[ids[2]]["last"]["how"], items()[ids[2]]["last"]["found"]) == ("shown", "list", 1)
    w.browser.rows = [row("Signal.Box.S01E03.1080p.WEB-DL-NEW")]
    await w.e.news()
    w.e = w.new()               # also after a restart
    assert (items()[ids[3]]["last"]["state"], items()[ids[3]]["last"]["how"]) == ("taken", "news") and w.e.looked(id)["news"]["at"]
    assert {i["episode_id"]: i["looked"]["last"]["state"] for i in (await w.e.missing())["items"]}[ids[2]] == "shown"


@run
async def test_plan_is_what_happens(w):
    """What the app promises about the next search is what the daily round does."""
    id = await add(w, 1006)
    ids = {e["number"]: e["id"] for e in w.e.parts(id) if e["season"] == 1}
    asked = []

    async def search(_, season=None, only=None):
        asked.extend(only)
    w.e.search = search
    # days since each came out, days since each was searched for
    cases = (((-15, -8, -1), (2, 2, 2)), ((-15, -8, -1), (2, .5, .5)), ((-30, -20, -15), (2, 2, 2)), ((-30, -20, -.1), (2, 2, 2)), ((-30, -20, -3), (.5, 2, 2)), ((-30, -20, -3), (2, 2, .5)), ((-30, -20, 2), (5, 5, 5)))
    gap = {"usenet": {"at": 0, "new": 1, "unfinished": 0, "ids": [], "gap": {"from": time.time() - 7200, "to": time.time() - 60}}}
    for out, looked, seen in [(*c, s) for c in cases for s in ({}, gap)]:
        w.store.put("series_news_seen", seen)
        for n, a, b in zip((1, 2, 3), out, looked):
            w.store.run("UPDATE episodes SET stamp=?, date=?, searched=? WHERE id=?", stamp(a), stamp(a)[:10], time.time() - b * 86400, ids[n])
        promised = {i for i, x in w.e.looked(id)["items"].items() if x["next"]["state"] == "soon"}
        asked.clear()
        w.store.run("UPDATE series SET refreshed=?", time.time())
        await w.e.upkeep()
        assert set(asked) == promised, (out, looked, seen)
        assert not seen or promised == {ids[n] for n, a, b in zip((1, 2, 3), out, looked) if a < 0 and b > 1}


# ---- the results of a search are used again for an hour
def fail(w, *names_):
    for c in (w.nzb, w.vpn):
        for j in c:
            if not names_ or j["name"] in names_:
                j["state"] = "failed"


def exact(w):
    """Indexers that only give what was asked for: a season doesn't give its episodes, or the other way around."""
    async def find(source, query, category, protocol):
        w.browser.asked.append(query)
        last = query.split()[-1].lower() if query else ""
        return [r for r in w.browser.rows if r["protocol"] == protocol and (not last or f".{last}." in r["title"].lower())], []
    w.browser.find = find


@run
async def test_a_failed_season_goes_on_with_the_next_and_then_with_episodes(w):
    exact(w)
    w.store.put("series_order", ["season", *(k for k in choose.ORDER if k != "season")])           # so the episodes aren't looked at first
    first, second = "Signal.Box.S01.1080p.BluRay.x264-A", "Signal.Box.S01.1080p.WEB-DL.H264-B"
    apart = [f"Signal.Box.S01E{n:02}.1080p.WEB-DL.H264-C" for n in range(1, 4)]
    w.browser.rows = [row(first, 9000), row(second, 6000), *(row(t) for t in apart)]
    id = await add(w, 1006)
    assert first in grabbed(w)
    count = sum(e["season"] == 1 for e in w.e.parts(id))
    assert count > 2
    w.browser.asked.clear()
    fail(w, first)
    await round_(w)
    assert second in grabbed(w) and "Signal Box S01" not in w.browser.asked
    w.browser.asked.clear()
    fail(w, second)
    await round_(w)
    assert set(apart) <= set(grabbed(w)) and {f"Signal Box S01E{n:02}" for n in range(1, 4)} <= set(w.browser.asked)          # these weren't in the list
    assert len(w.store.all("SELECT * FROM grabs WHERE state='downloading'")) == 3


@run
async def test_two_that_fail_at_once(w):
    rows = [f"Signal.Box.S01E0{n}.1080p.{x}" for n in (1, 2) for x in ("BluRay.x264-A", "WEB-DL.H264-B")]
    w.browser.rows = [row(t) for t in rows]
    exact(w)
    id = await add(w, 1006)
    assert sorted(grabbed(w)) == [rows[0], rows[2]]
    w.browser.asked.clear()
    fail(w)
    await round_(w)
    assert sorted(grabbed(w)) == [rows[1], rows[3]] and not w.browser.asked and not w.store.get("series_owed")
    last = w.e.past.last(e["id"] for e in w.e.parts(id))
    assert sum(bool(x["earlier"]) for x in last.values()) == 2


@run
async def test_the_library_button_while_episodes_download(w):
    exact(w)
    w.browser.rows = [row("Signal.Box.S01E01.1080p.WEB-DL.H264-A"), row("Signal.Box.S01E01.720p.WEB-DL.H264-B")]
    id = await add(w, 1006)
    w.browser.asked.clear()
    await w.e.search_now(id, 1)
    await settle(w.e)
    assert grabbed(w) == ["Signal.Box.S01E01.1080p.WEB-DL.H264-A"] and not any("S01E01" in q for q in w.browser.asked)
    # of the others the list gave nothing, so they are really searched for
    assert any("S01E02" in q for q in w.browser.asked)


@run
async def test_the_newest_uploads_took_one_in_between(w):
    exact(w)
    a, b = (f"Signal.Box.S01E01.1080p.WEB-DL.H264-{x}" for x in "AB")
    await add(w, 1006)
    assert not grabbed(w)                       # the list of an hour ago is empty
    w.browser.rows = [row(a, subs=["Dutch", "English"])]
    await w.e.news()
    assert grabbed(w) == [a]
    w.browser.rows += [row(b), row("Signal.Box.S01E02.1080p.WEB-DL.H264-D")]
    w.browser.asked.clear()
    await w.e.news()
    news = len(w.browser.asked)
    fail(w, a)
    await round_(w)
    assert sorted(g["release"] for g in w.store.all("SELECT * FROM grabs")) == [b, "Signal.Box.S01E02.1080p.WEB-DL.H264-D"] and w.browser.asked[news:] == []


@run
async def test_best_known_series_comes_first(w):
    rows = [show(1, 11, "Lantern", weight=4), show(2, 12, "Lantern Street", weight=93), show(3, 0, "Lantern Nowhere", weight=99), show(4, 14, "The Lantern", weight=85), show(5, 15, "Lanterns", weight=None)]
    w.e.guide.web = httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(200, json=[{"show": s} for s in rows])))
    found = await w.e.lookup("lantern")
    assert [t.ref for t in found] == ["tvdb:14", "tvdb:12", "tvdb:11", "tvdb:15"] and found[1].known == 93


@run
async def test_a_new_download_never_gets_the_number_of_a_removed_one(w):
    old, new = "Signal.Box.S01E02.1080p.WEB-DL-OLD", "Signal.Box.S01E02.1080p.WEB-DL-NEW"
    w.browser.rows = [row(old)]
    id = await add(w, 1006)
    first = (await w.e.queue())[0].id
    await w.e.drop(first, False)
    w.browser.rows = [row(new)]
    await w.e.search(id)
    await settle(w.e)
    assert (await w.e.queue())[0].id > first
    video(w.down / "NzbDownloads/TV Downloads" / new, new + ".mkv")
    next(iter(w.nzb)).update(state="done", done=100)
    await round_(w)
    assert (1, 2) in have(w, id) and not await w.e.queue() and not w.e.at_work


@run
async def test_filing_never_hangs_without_a_word(w):
    title = "Signal.Box.S01E02.1080p.WEB-DL-GRP"
    w.browser.rows = [row(title)]
    await add(w, 1006)
    w.store.run("UPDATE grabs SET state='importing'")          # and nobody works on it
    assert [(q.state, q.left) for q in await w.e.queue()] == [("about to be imported", 0)]
    await round_(w)
    q = (await w.e.queue())[0]
    assert q.state == "import waiting" and q.problems == ["Filing stopped halfway."]


@run
async def test_ticked_episodes(w):
    id = await add(w, 1001)
    missing = (await w.e.missing())["items"]
    assert len(missing) > 2
    a, b, c = (x["episode_id"] for x in missing[:3])
    w.store.run("UPDATE episodes SET searched=0")
    await w.e.search_many({id: [a]})
    await w.e.search_many({id: [b]})
    assert w.e.line.waiting == {str(id): [min(a, b), max(a, b)]}
    await settle(w.e)
    searched = {r["id"] for r in w.store.all("SELECT id FROM episodes WHERE searched > 0")}
    assert searched == {a, b} and w.e.line.waiting == {}
    await w.e.unfollow([a, c])
    assert {a, c}.isdisjoint({x["episode_id"] for x in (await w.e.missing())["items"]}) and b in {x["episode_id"] for x in (await w.e.missing())["items"]}
    assert w.e.log()[0]["what"] == "You stopped following episodes"


@run
async def test_following_a_whole_series(w):
    id = await add(w, 1001)
    on = lambda: {e["season"] for e in w.e.parts(id) if e["monitored"]}
    missing = (await w.e.missing())["total"]
    w.e.owe([e["id"] for e in w.e.parts(id)])
    await w.e.watch(id, False)
    # nothing is looked for any more, and what was chosen for the seasons stays
    assert (await w.e.missing())["total"] == 0 and w.store.get("series_owed") == {} and on() == {1, 2} and not (await w.e.titles())[0].monitored
    assert w.e.log()[0]["what"] == "You stopped following this series"
    await w.e.watch(id, True)
    assert (await w.e.missing())["total"] == missing > 0 and w.e.log()[0]["what"] == "You follow this series"
    # one season of a series that is off: only that one
    await w.e.watch(id, False)
    await w.e.watch_season(id, 2, True)
    await settle(w.e)
    assert on() == {2} and (await w.e.titles())[0].monitored
    await w.e.watch_season(id, 1, True)
    await settle(w.e)
    assert on() == {1, 2}


@run
async def test_whether_more_is_coming(w):
    s, episodes, other = SHOWS[1]
    now = lambda: w.e.titles()
    await add(w, 1001)
    assert (await now())[0].airing == "continuing"
    for word, expected in (("To Be Determined", "undecided"), ("Ended", "ended")):
        SHOWS[1] = (s | {"status": word}, episodes, other)
        try:
            await w.e.refresh(w.e.every()[0]["id"])
        finally:
            SHOWS[1] = (s, episodes, other)
        assert (await now())[0].airing == expected
    assert [t.airing for t in await w.e.lookup("lighthouse")] == ["continuing"]          # asked anew
    # kept from before this was saved
    w.store.run("UPDATE series SET airing='', ended=0")
    assert (await now())[0].airing == "continuing"

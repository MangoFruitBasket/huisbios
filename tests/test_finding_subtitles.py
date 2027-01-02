"""Finding subtitles, against stand-ins for OpenSubtitles and SubDL. The videos are small, with invented lines."""
import asyncio
import base64
import io
import json
import os
import random
import time
import zipfile
from pathlib import Path

import httpx
import pytest

from server import speech
from server.connectors import ConnectorError
from server.series import align, lines
from server.series.engine import BuiltinSeries
from server.series.files import RECYCLE
from server.subtitles import AGAIN, ALREADY, BORROWING, CUT, LAST, NEVER, WENT_ON, Subtitles, Wanted, fingerprint, fits, tomorrow
from tests.test_films import add as add_film
from tests.test_films import round_ as film_round
from tests.test_films import row as film_row
from tests.test_films import video as big
from tests.test_films import w as films          # noqa: F401
from tests.test_series import Web, run, settle
from tests.test_subtitles import el

ENGLISH, DUTCH = align.invented(5)
SAY = {"en": "you and the {} of it", "nl": "ik en de {} van het", "de": "ich und der {} nicht"}
RELEASE = "Paper.Harbour.2019.1080p.BluRay.x264-GRP"


def text(times, language, by=0.0):
    dice = random.Random(1)
    return [(a + by, b + by, SAY[language].format(f"w{dice.randrange(900)}")) for a, b in times]


def srt(*a):
    return lines.to_srt(text(*a)).encode()


def mkv(path: Path, **said):
    """A video of 6 GB that takes no space, with these subtitles in it."""
    n16 = lambda n: n.to_bytes(4)
    entries = b"".join(el("ae", el("d7", bytes([i])), el("83", b"\x11"), el("86", b"S_HDMV/PGS" if v is None else b"S_TEXT/UTF8"), el("22b59c", k.encode())) for i, (k, v) in enumerate(said.items(), 1))
    blocks = [el("1f43b675", el("e7", n16(round(a * 1000))), el("a0", el("a1", bytes([0x80 | i]) + b"\0\0\0" + x.encode()), el("9b", n16(round((b - a) * 1000))))) for i, v in enumerate(said.values(), 1) for a, b, x in v or []]
    path.parent.mkdir(parents=True, exist_ok=True)
    head = el("1a45dfa3", b"") + bytes.fromhex("18538067") + b"\x01" + b"\xff" * 7 + el("1654ae6b", entries) + b"".join(blocks)
    size = 6 * 1024 ** 3 - len(head) - 9
    with path.open("wb") as f:
        f.write(head + b"\xec\x01" + size.to_bytes(7))
        f.truncate(6 * 1024 ** 3)
    return path


class Net:
    """Both sites. Each subtitle: language, release, content, and what else is said about it."""
    def __init__(self):
        self.open, self.subdl, self.calls, self.asked, self.left, self.down, self.page = [], [], [], [], 20, False, 50

    def __call__(self, r):
        p, q = r.url.path, r.url.params
        self.calls.append((r.method, r.url.host, p))
        if self.down:
            raise httpx.ConnectError("down")
        if r.url.host == "api.opensubtitles.com":
            assert r.headers["user-agent"].startswith("Thuisbios v")
            if r.headers["api-key"] != "open-key":
                return httpx.Response(403, json={"message": "You cannot consume this service"})
            if p.endswith("/login"):
                good = json.loads(r.content) == {"username": "sam", "password": " pass "}
                return httpx.Response(200, json={"token": "t", "base_url": "api.opensubtitles.com", "user": {"allowed_downloads": 20}}) if good else httpx.Response(401, json={"message": "Error, invalid username/password"})
            assert r.headers["authorization"] == "Bearer t"
            if p.endswith("/subtitles"):
                assert [*q] == sorted(q)
                self.asked.append(dict(q))
                about = {"season_number": int(q["season_number"]), "episode_number": int(q["episode_number"])} if "season_number" in q else {}
                by = next(k for k in ("tmdb_id", "imdb_id", "parent_imdb_id", "query") if k in q)         # linked: the ways in which it is found
                rows = [{"attributes": {"language": l, "release": n, "files": [{"file_id": i, "file_name": n}], "feature_details": about | more.get("about", {}), "download_count": 5} | more}
                        for i, (l, n, _, more) in enumerate(self.open) if l in q["languages"].split(",") and by in more.get("linked", [by])
                        and (q.get("machine_translated") == "include" or not more.get("machine_translated"))]
                first = (int(q.get("page", 1)) - 1) * self.page
                return httpx.Response(200, json={"total_pages": -(-len(rows) // self.page), "data": rows[first:first + self.page]})
            if self.left < 1:
                return httpx.Response(406, json={"remaining": -1, "reset_time_utc": "2099-01-01T00:00:00.000Z"})
            self.left -= 1
            return httpx.Response(200, json={"link": f"https://www.opensubtitles.com/get/{json.loads(r.content)['file_id']}", "remaining": self.left, "reset_time_utc": "2099-01-01T00:00:00.000Z"})
        if r.url.host == "www.opensubtitles.com":
            assert "api-key" not in r.headers and "authorization" not in r.headers
            return httpx.Response(200, content=self.open[int(p.split("/")[-1])][2])
        if r.url.host == "api.subdl.com":
            if q["api_key"] != "subdl-key":
                return httpx.Response(403, json={"status": False, "error": "invalid api key"})
            rows = [{"language": l.upper(), "release_name": n, "name": f"s{i}", "url": f"/subtitle/{i}.zip", "season": int(q.get("season_number", 0)), "episode": int(q.get("episode_number", 0))} | more for i, (l, n, _, more) in enumerate(self.subdl) if l.upper() in q["languages"].split(",")]
            return httpx.Response(200, json={"status": True, "subtitles": rows} if rows else {"status": False, "error": "can't find movie or tv"})
        if r.url.host == "dl.subdl.com":
            assert r.headers["x-api-key"] == "subdl-key"
            return httpx.Response(302, headers={"location": "https://files.example/" + p.split("/")[-1]})
        assert "x-api-key" not in r.headers
        b = io.BytesIO()
        with zipfile.ZipFile(b, "w") as z:
            found = self.subdl[int(p.strip("/").split(".")[0])][2]
            for name, data in (found if isinstance(found, dict) else {"x.srt": found}).items():
                z.writestr(name, data)
        return httpx.Response(200, content=b.getvalue())

    def fetched(self):
        return sum(p.endswith("/download") or h == "dl.subdl.com" for _, h, p in self.calls)


@pytest.fixture
def w(films, monkeypatch):           # noqa: F811
    w = films

    # these videos have no sound, and looking through 6 GB for it takes long: a test that needs speech puts it here
    w.heard, w.listened = None, []

    async def listen(video, going=lambda part: None):
        w.listened.append(video)
        if w.heard is None:
            raise speech.Deaf("silent")
        return {"speech": w.heard, "length": ENGLISH[-1][1] + 60, "took": 41.0, "track": "eng eac3 5.1", "reading": 30.0}
    monkeypatch.setattr("server.speech.listen", listen)
    w.net = Net()
    w.s = Subtitles(w.store, httpx.MockTransport(w.net), w.told.append)
    w.s.films = w.e
    w.s.series = BuiltinSeries(w.store, w.browser, w.vpn, w.nzb, root=str(w.root))
    w.e.filed, w.e.borrowed = w.s.filed, w.s.borrow.has
    w.store.put("subtitle_sites", {"opensubtitles": {"api_key": "open-key", "username": "sam", "password": " pass "}, "subdl": {"api_key": "subdl-key"}})
    return w


async def film(w, name="Paper Harbour (2019) Bluray-1080p.mkv", release=RELEASE, **said):
    id = await add_film(w, 10)
    path = mkv(w.root / "Paper Harbour (2019)" / name, **said)
    w.store.run("UPDATE films SET file=? WHERE id=?", json.dumps({"path": str(path.relative_to(w.root)), "release": release, "subs": [], "quality": "Bluray1080p"}), id)
    return id, path


async def hand(w, id):
    await w.s.by_hand("film", id)
    await asyncio.gather(*w.s.tasks)
    return w.s.now("film", id)["jobs"][0]["rows"][0]


def off(path, times):
    """How far a filed subtitle is from where it should be."""
    now = lines.of_file(path)
    assert len(now) == len(times)
    return sorted(abs(a[0] - b[0]) for a, b in zip(now, times))[int(len(times) * .95)]


@run
async def test_dutch_is_timed_to_the_english_in_the_video(w):
    id, path = await film(w, eng=text(ENGLISH, "en"))
    w.net.open = [("nl", "Paper.Harbour.2019.WEB-OTHER", srt(DUTCH, "nl", 7.5), {}), ("nl", "Forced", srt(DUTCH, "nl"), {"foreign_parts_only": True}), ("nl", RELEASE, srt(DUTCH, "nl"), {"ai_translated": True})]
    row = await hand(w, id)
    assert row["state"] == "good" and row["result"] == "Dutch subtitles added." and "Already there: EN." in row["steps"] and "Timing repaired: moved up to 7.5 seconds." in row["steps"]
    made = path.with_suffix(".nl.srt")
    assert off(made, DUTCH) < .15 and w.net.fetched() == 1
    assert w.e.one(id)["file"]["subs"] == ["en", "nl"] and w.told[-1] == "film" and w.e.log()[0]["what"] == "Dutch subtitles added."
    # asking again takes another one, and never the same
    assert (await hand(w, id))["result"] == "No other Dutch subtitles that fit."
    w.net.subdl = [("nl", "Paper.Harbour.2019.BluRay-X", srt(DUTCH[:-3], "nl"), {})]
    assert (await hand(w, id))["result"] == "Another Dutch subtitle added."
    assert {p.name for p in path.parent.iterdir()} == {path.name, made.name, path.stem + ".2.nl.srt"}


@run
async def test_not_linked_to_every_number(w):
    """A new film often has subtitles that OpenSubtitles hasn't linked to the number at TMDB yet."""
    id, path = await film(w, eng=text(ENGLISH, "en"))
    w.net.open = [("nl", RELEASE, srt(DUTCH, "nl"), {"linked": ["imdb_id"]})]
    row = await hand(w, id)
    assert row["result"] == "Dutch subtitles added." and "OpenSubtitles has 1 Dutch." in row["steps"]
    assert [next(k for k in ("tmdb_id", "imdb_id", "query") if k in q) for q in w.net.asked] == ["tmdb_id", "imdb_id"]
    assert "moviehash" in w.net.asked[0] and "moviehash" not in w.net.asked[1]


@run
async def test_only_found_by_name(w):
    """By name only what is surely this film."""
    id, path = await film(w, eng=text(ENGLISH, "en"))
    by_name = lambda **about: {"linked": ["query"], "about": about}
    w.net.open = [("nl", RELEASE, srt(DUTCH, "nl"), by_name(title="Paper Harbour Returns", year=2019)), ("nl", RELEASE, srt(DUTCH, "nl"), by_name(title="Paper Harbour", year=1981))]
    assert (await hand(w, id))["result"] == "No Dutch subtitles found yet." and not w.net.fetched()
    w.net.open.append(("nl", RELEASE, srt(DUTCH, "nl"), by_name(title="Paper Harbour", year=2020)))
    assert (await hand(w, id))["result"] == "Dutch subtitles added."
    assert w.net.fetched() == 1 and w.s.store.one("SELECT found FROM subtitle_seen")["found"] == "opensubtitles:2"


@run
async def test_translated_by_a_machine_is_said(w):
    id, path = await film(w, eng=text(ENGLISH, "en"))
    w.net.open = [("nl", RELEASE, srt(DUTCH, "nl"), {"machine_translated": True}), ("nl", RELEASE, srt(DUTCH, "nl"), {"ai_translated": True})]
    row = await hand(w, id)
    assert {"OpenSubtitles has 0 Dutch.", "Left out, because a machine translated them: 2 Dutch."} <= {*row["steps"]} and row["result"] == "No Dutch subtitles found yet." and not w.net.fetched()


@run
async def test_dutch_on_a_later_page(w):
    id, path = await film(w, eng=text(ENGLISH, "en"))
    w.net.page = 2
    w.net.open = [("nl", f"Machine.{n}", srt(DUTCH, "nl"), {"machine_translated": True}) for n in range(3)] + [("nl", RELEASE, srt(DUTCH, "nl"), {})]
    assert (await hand(w, id))["result"] == "Dutch subtitles added." and [q.get("page") for q in w.net.asked] == [None, "2"]


@run
async def test_a_series_by_name(w):
    """A series with the same name has a number of its own, and is left out."""
    want = Wanted("series", 1, "", "Bad Kiwi", Path("x.mkv"), Path("."), "Bad.Kiwi.S01E02.WEB-GRP", imdb="tt0000001", season=1, number=2)
    by_name = lambda **about: {"linked": ["query"], "about": {"parent_title": "Bad Kiwi"} | about}
    w.net.open = [("nl", "Old.one", b"", by_name(parent_imdb_id=999)), ("nl", "Not.linked", b"", by_name()), ("nl", "Linked", b"", by_name(parent_imdb_id=1))]
    assert [f.names[0] for f in await w.s.sites.search("opensubtitles", want, ["nl"], "")] == ["Not.linked", "Linked"]


@run
async def test_english_comes_first_when_it_is_missing(w):
    id, path = await film(w)
    # the English one of another release can't be trusted; the one of this release can, and the Dutch one follows it
    w.net.open = [("en", "Paper.Harbour.2019.1080p.WEB.H264-OTHER", srt(ENGLISH, "en", 30), {"download_count": 900}), ("nl", "Paper.Harbour.2019.HDTV-Z", srt(DUTCH, "nl", -12), {})]
    w.net.subdl = [("en", "Paper.Harbour.2019.720p.BluRay.x264-GRP", srt(ENGLISH, "en"), {})]
    row = await hand(w, id)
    assert row["result"] == "English subtitles added. Dutch subtitles added." and row["steps"][:2] == ["There are no subtitles with text yet.", "Looking for English subtitles first, and then for Dutch ones."]
    assert off(path.with_suffix(".en.srt"), ENGLISH) < .01 and off(path.with_suffix(".nl.srt"), DUTCH) < .15 and w.net.fetched() == 2


@run
async def test_nothing_is_better_than_wrong(w):
    id, path = await film(w)
    w.net.open = [("nl", "Paper.Harbour.2019.1080p.WEB.H264-OTHER", srt(DUTCH, "nl"), {})]
    row = await hand(w, id)
    assert row["result"] == "No English subtitles found yet. Found Dutch subtitles, but none that surely fit this video." and not w.net.fetched()
    assert "Skipped, because there is nothing to compare the timing with and they aren't made for this release: 1 Dutch." in row["steps"]
    mkv(path, eng=text(ENGLISH, "en"))
    other = align.invented(77)[1]
    w.net.open = [("nl", RELEASE, srt(other, "nl"), {}), ("nl", RELEASE, srt(DUTCH, "de"), {}), ("nl", RELEASE, srt(DUTCH[:5], "nl"), {})]
    row = await hand(w, id)
    assert row["state"] == "bad" and {"Its timing doesn't fit this video.", "It isn't really Dutch.", "It isn't a full subtitle."} <= {*row["steps"]} and [*path.parent.iterdir()] == [path]


@run
async def test_reading_takes_too_long(w):
    id, path = await film(w, eng=text(ENGLISH, "en"))
    w.net.open = [("nl", "Paper.Harbour.2019.WEB-OTHER", srt(DUTCH, "nl"), {}), ("nl", RELEASE, srt(DUTCH, "nl"), {})]
    with pytest.MonkeyPatch.context() as m:
        m.setattr("server.subtitles.LONG", -1)
        row = await hand(w, id)
    assert row["state"] == "good" and any(x.startswith("Stopped reading") for x in row["steps"]) and w.net.fetched() == 1


@run
async def test_after_a_restart(w):
    id, path = await film(w, eng=text(ENGLISH, "en"))
    w.net.open = [("nl", RELEASE, srt(DUTCH, "nl"), {})]

    def restart():
        new = Subtitles(w.store, httpx.MockTransport(w.net))
        new.films, new.series = w.s.films, w.s.series
        w.s = new
    await hand(w, id)
    before = w.s.now()
    restart()
    w.s.go_on()
    assert w.s.now() == before and before["jobs"][0]["rows"][0]["steps"] and not w.s.tasks
    # one that is busy, and one that waits for it
    path.with_suffix(".nl.srt").unlink()
    w.store.run("DELETE FROM subtitle_seen")
    held = asyncio.Event()
    real = w.s.hunt

    async def hunt(want, step, *a):
        step("Looking for Dutch subtitles.")
        await held.wait()
    w.s.hunt = hunt
    await w.s.by_hand("film", id)
    w.s.begin("film", 5, "Waiting", [5], automatic=False)
    for _ in range(5):
        await asyncio.sleep(0)
    old = w.s
    for t in [*w.s.tasks]:
        t.cancel()
    await asyncio.gather(*old.tasks, return_exceptions=True)
    assert real
    restart()
    assert not any(j["running"] for j in w.s.now()["jobs"])
    w.s.go_on()
    assert w.s.busy("film") == {id: "wait", 5: "wait"} and w.s.busy("series") == {}
    await asyncio.gather(*w.s.tasks)
    jobs = w.s.now()["jobs"]
    assert [j["label"] for j in jobs] == ["Waiting", "Paper Harbour", "Paper Harbour", "Paper Harbour"] and jobs[2]["rows"][0] == {"item": id, "label": "Paper Harbour (2019)", "steps": ["Looking for Dutch subtitles."], "state": "bad", "result": CUT}
    assert jobs[1]["rows"][0]["state"] == "good" and path.with_suffix(".nl.srt").exists()
    # not over and over, and one that goes by itself is on the other list already
    for more in ({"again": 3}, {"automatic": True}):
        w.store.run("INSERT INTO subtitle_jobs (body) VALUES (?)", json.dumps({"kind": "film", "id": id, "label": "x", "automatic": False, "items": [id], "running": True} | more))
    restart()
    w.s.go_on()
    assert not w.s.tasks and not any(j["running"] for j in w.s.now()["jobs"]) and w.s.busy("film") == {}
    # the page has the newest ones, and the history goes further back
    for _ in range(30):
        w.s.begin("film", 5, "Gone", [5], automatic=False)
        await asyncio.gather(*w.s.tasks)
    restart()
    shown = w.s.now()["jobs"]
    old_ones = w.s.history(shown[-1]["number"])
    assert len(shown) == 20 and len(old_ones) == 16 and old_ones[-1] == before["jobs"][0] and old_ones[-1]["ended"] > 1e9


@run
async def test_what_took_long_is_read_once(w):
    id, path = await film(w, eng=text(ENGLISH, "en"))
    w.net.open = [("nl", RELEASE, srt(DUTCH, "nl"), {}), ("nl", "Paper.Harbour.2019.WEB-OTHER", srt(DUTCH, "nl", 5), {})]
    with pytest.MonkeyPatch.context() as m:
        m.setattr("server.subtitles.SLOW", -1)
        await hand(w, id)
    path.with_suffix(".nl.srt").unlink()
    row = await hand(w, id)
    assert f"This video was read before: {len(ENGLISH)} lines (EN)." in row["steps"] and row["state"] == "good" and off(path.with_suffix(".nl.srt"), DUTCH) < .15
    assert any("read before" in x for x in (await hand(w, id))["steps"])              # a Dutch one beside it changes nothing
    path.with_suffix(".en.srt").write_bytes(srt(ENGLISH, "en"))
    assert not any("read before" in x for x in (await hand(w, id))["steps"])          # an English one does


@run
async def test_what_counts_as_dutch(w):
    id, path = await film(w, dut=None, eng=text(ENGLISH, "en"))          # as pictures
    w.net.open = [("nl", RELEASE, srt(DUTCH, "nl"), {"hearing_impaired": True, "moviehash_match": True}), ("nl", "Other.WEB-A", srt(DUTCH, "nl"), {})]
    row = await hand(w, id)
    assert "Subtitles that are pictures don't count." in row["steps"] and row["result"] == "Dutch subtitles added." and path.with_suffix(".nl.srt").exists()         # not the one for the hard of hearing
    path.with_suffix(".nl.srt").rename(path.with_suffix(".nl.forced.srt"))
    path.with_suffix(".nl.forced.srt").write_text("1\n00:00:01,000 --> 00:00:02,000\nEen bord\n")
    w.net.open = w.net.open[:1]
    assert (await hand(w, id))["result"] == "Dutch subtitles added." and path.with_suffix(".nl.sdh.srt").exists()


@run
async def test_by_itself_after_a_download(w):
    w.s.switch("film", True)
    w.browser.rows = [film_row(RELEASE)]
    id = await add_film(w, 10)
    mkv(w.down / "NzbDownloads/Movie Downloads" / RELEASE / "abc.mkv", eng=text(ENGLISH, "en"))
    w.nzb.jobs["job0"].update(state="done", done=100)
    await film_round(w)
    await asyncio.gather(*w.s.tasks)
    hunt = lambda: w.store.one("SELECT * FROM subtitle_hunts")
    job = w.s.now()["jobs"][0]
    assert job["automatic"] and job["rows"][0]["result"] == "No Dutch subtitles found yet." and hunt()["tries"] == 1 and AGAIN[0] - 60 < hunt()["next"] - time.time() <= AGAIN[0]
    assert w.s.public()["planned"] == [{"label": "Paper Harbour", "next": hunt()["next"], "check": 2, "of": 7}] and not w.s.working()
    w.s.sites.rest = {k: time.time() + 9 * 3600 for k in w.s.sites.saved()}         # no site gives anything before that
    assert w.s.planned()[0]["next"] == min(w.s.sites.rest.values())
    w.s.sites.rest = {}

    async def later():
        w.store.run("UPDATE subtitle_hunts SET next=1 WHERE next<?", NEVER)
        w.s.look()
        assert w.s.working() and not w.s.planned()          # it goes on now
        await asyncio.gather(*w.s.tasks)
    # one that doesn't fit isn't downloaded each time again
    w.net.open = [("nl", RELEASE, srt(align.invented(77)[1], "nl"), {})]
    await later()
    await later()
    assert w.net.fetched() == 1 and hunt()["tries"] == 3
    for _ in range(4):
        await later()
    assert hunt()["next"] == NEVER and w.s.without() == {"nl": ["Paper Harbour"], "en": []} and w.e.log()[0]["what"] == LAST and w.s.public()["waiting"] == 0 and not w.s.planned()
    # by hand it still works, and then it is off the list
    w.net.open.append(("nl", RELEASE, srt(DUTCH, "nl"), {}))
    assert (await hand(w, id))["state"] == "good" and not hunt()
    # only what comes in while it is on
    w.s.switch("film", False)
    w.s.filed("film", [id])
    assert not hunt()
    w.s.switch("film", True)
    w.s.filed("film", [id])
    await asyncio.gather(*w.s.tasks)
    assert w.s.now()["jobs"][0]["rows"][0]["result"] == ALREADY and not hunt()


@run
async def test_limits_and_failures(w):
    w.store.put("subtitle_sites", {"opensubtitles": w.store.get("subtitle_sites")["opensubtitles"]})
    id, path = await film(w, eng=text(ENGLISH, "en"))
    w.s.switch("film", True)
    w.net.open, w.net.left = [("nl", RELEASE, srt(DUTCH, "nl"), {})], 0
    w.s.filed("film", [id])
    await asyncio.gather(*w.s.tasks)
    h = w.store.one("SELECT * FROM subtitle_hunts")
    assert h["tries"] == 0 and h["next"] > time.time() + 1000 and w.s.public()["sites"][0]["resting"]           # waits for the next day, which is no try
    assert (await hand(w, id))["result"] == "OpenSubtitles gives no more downloads for now."
    w.s.sites.rest.clear()
    w.net.down = True
    assert (await hand(w, id))["result"] == "OpenSubtitles can't be reached."


@run
async def test_the_order_and_the_line(w):
    id, path = await film(w, eng=text(ENGLISH, "en"))
    w.net.open, w.net.subdl = [("nl", "A.WEB-A", srt(DUTCH, "nl"), {})], [("nl", "B.WEB-B", srt(DUTCH, "nl"), {})]
    w.store.put("subtitle_order", ["subdl", "opensubtitles"])
    await hand(w, id)
    assert {h for _, h, _ in w.net.calls} == {"api.subdl.com", "dl.subdl.com", "files.example"}            # the other one isn't even asked
    path.with_suffix(".nl.srt").unlink()
    w.store.put("subtitle_order", ["opensubtitles", "subdl"])
    w.net.left = 0
    row = await hand(w, id)
    assert row["state"] == "good" and "OpenSubtitles gives no more downloads for now." in row["steps"]          # so the second one does it
    path.with_suffix(".nl.srt").unlink()
    w.net.subdl = []
    w.s.switch("film", True)
    w.s.filed("film", [id])
    await asyncio.gather(*w.s.tasks)
    h = w.store.one("SELECT * FROM subtitle_hunts")
    assert w.s.now()["jobs"][0]["rows"][0]["result"] == "In line until a site gives downloads again." and h["tries"] == 0 and h["next"] > time.time() + 1000


@run
async def test_a_bad_one_is_replaced_and_never_comes_back(w):
    id, path = await film(w, eng=text(ENGLISH, "en"), dut=text(ENGLISH, "nl"))
    other = [(a, b, x + " anders") for a, b, x in text(DUTCH, "nl")]
    w.net.open = [("nl", RELEASE, srt(DUTCH, "nl"), {}), ("nl", "Paper.Harbour.2019.WEB-OTHER", lines.to_srt(other).encode(), {})]
    w.net.subdl = [("nl", RELEASE, srt(DUTCH, "nl", 3), {})]           # the first one, with another timing
    look = lambda: w.s.look_at(id)

    async def bad(**what):
        assert await w.s.bad("film", id, None, "translation", **what)
        await asyncio.gather(*w.s.tasks)
        return w.s.public()["bad"][0]
    r = await bad(track=1)              # built in: the video stays as it is
    beside = path.with_suffix(".nl.srt")
    assert r["built_in"] and r["instead"] == f"OpenSubtitles: {RELEASE}" and beside.exists()
    assert [x.get("bad") for x in (await look())["built_in"]] == [None, True]
    r = await bad(file=beside.name)
    assert r["site"] == "OpenSubtitles" and r["name"] == RELEASE and r["reason"] == "translation" and "OTHER" in r["instead"] and "anders" in beside.read_text()
    assert len([*(w.root / ".huisbios-recycle").rglob("*.srt")]) == 1 and w.s.public()["sites"][0]["bad"] == 1
    w.s.switch("film", True)
    r = await bad(file=beside.name)         # the only one left is the first one again, at the other site
    assert r["instead"] == "" and not beside.exists() and "bad before" in " ".join(w.s.now("film", id)["jobs"][0]["rows"][0]["steps"])
    assert w.store.one("SELECT next FROM subtitle_hunts WHERE item=?", id)["next"] > time.time() + 20000
    assert "nl" not in json.loads(w.store.one("SELECT file FROM films WHERE id=?", id)["file"])["subs"]
    await w.s.not_bad(r["id"])
    assert "anders" in beside.read_text() and len(w.s.public()["bad"]) == 2 and "nl" in json.loads(w.store.one("SELECT file FROM films WHERE id=?", id)["file"])["subs"]
    for x in w.s.public()["bad"]:
        await w.s.not_bad(x["id"])
    assert path.with_suffix("").with_name(path.stem + ".2.nl.srt").exists() and not any(x.get("bad") for x in (await look())["built_in"])
    with pytest.raises(ConnectorError, match="no longer there"):
        await w.s.bad("film", id, None, "timing", file="../x.srt")


@run
async def test_a_bad_english_one_only_replaces_the_english(w):
    id, path = await film(w)
    w.net.open = [("en", RELEASE, srt(ENGLISH, "en"), {}), ("nl", RELEASE, srt(DUTCH, "nl"), {}), ("en", RELEASE + "-2", lines.to_srt([(a, b, x + " you") for a, b, x in text(ENGLISH, "en")]).encode(), {"moviehash_match": True})]
    await hand(w, id)
    dutch = path.with_suffix(".nl.srt").read_text()
    await w.s.bad("film", id, None, "timing", file=path.with_suffix(".en.srt").name)
    await asyncio.gather(*w.s.tasks)
    assert w.s.now("film", id)["jobs"][0]["rows"][0]["result"] == "English subtitles added." and path.with_suffix(".nl.srt").read_text() == dutch and len([*path.parent.glob("*.srt")]) == 2


@run
async def test_nothing_keeps_saying_that_it_waits(w):
    """An entry from before this, whose release came in long ago: after a restart it no longer says that it is on its way."""
    id, _ = await film(w, eng=text(ENGLISH, "en"))
    w.browser.rows = [film_row("Paper.Harbour.2019.NL.Subs.720p.WEB.H264-GRP", gb=1)]
    assert (await hand(w, id))["result"] == BORROWING
    w.s.go_on()
    assert w.s.now()["jobs"][0]["rows"][0]["result"] == BORROWING          # still coming
    w.store.run("DELETE FROM subtitle_loans")
    w.s.go_on()
    assert w.s.now()["jobs"][0]["rows"][0]["result"] == WENT_ON == w.s.history(10 ** 9)[0]["rows"][0]["result"]


async def look_again(w):
    await w.s.borrow.follow(w.s.ended)
    await asyncio.gather(*w.s.tasks)
    await w.e.clear_up()
    return w.s.now()["jobs"][0]["rows"][0]


@run
async def test_out_of_another_release(w):
    id, path = await film(w, eng=text(ENGLISH, "en"))
    name = "Paper.Harbour.2019.{}.WEB.H264-{}"
    w.browser.rows = [film_row(name.format("NL.Subs.2160p", "BIG"), gb=11), film_row(name.format("NL.Subs.HC.720p", "BURNT"), gb=1), film_row(name.format("720p", "NONE"), gb=1), film_row(RELEASE, gb=1, subs=["Dutch"]),
                      film_row(name.format("NL.Subs.720p", "SMALL"), gb=1), film_row(name.format("1080p", "LISTED"), gb=3, subs=["English", "Dutch"]), film_row(name.format("NL.Subs.480p", "DEAD"), gb=.5, protocol="torrent", seeds=0)]
    row = await hand(w, id)
    assert row["state"] == "dim" and "Goes on by itself" in row["result"] and [j["name"] for j in w.nzb] == [name.format("1080p", "LISTED")] and "Other releases with these subtitles, not too large: 2." in row["steps"]
    assert [x["label"] for x in w.s.public()["loans"]] == ["Paper Harbour (2019)"]
    assert w.s.busy("film") == {id: "loan"} and "Goes on by itself" in (await hand(w, id))["result"] and len(w.nzb.jobs) == 1         # not a second one
    # it is nobody's lost download, and nothing of it is filed
    w.e.strays = {("usenet", "job0"): -1e9}
    await w.e.find_strays()
    assert not w.store.all("SELECT * FROM film_grabs")
    # this one has none after all: cleaned up, and by hand the next one is tried
    mkv(w.down / "NzbDownloads/Movie Downloads" / name.format("1080p", "LISTED") / "a.mkv", eng=text(ENGLISH, "en"))
    w.nzb.jobs["job0"].update(state="done")
    row = await look_again(w)
    assert "It has no Dutch subtitles with text." in row["steps"] and row["state"] == "bad" and not w.nzb.jobs and not w.s.public()["loans"]
    await hand(w, id)
    small = w.down / "NzbDownloads/Movie Downloads" / name.format("NL.Subs.720p", "SMALL")
    mkv(small / "a.mkv", eng=text(ENGLISH, "en", 4))
    (small / "Subs").mkdir()
    (small / "Subs/2_Dutch.srt").write_bytes(srt(DUTCH, "nl", 4))
    key = next(iter(w.nzb.jobs))
    w.nzb.jobs[key].update(state="done")
    before = path.stat()
    row = await look_again(w)
    assert row["result"] == "Dutch subtitles added." and off(path.with_suffix(".nl.srt"), DUTCH) < .15 and not w.nzb.jobs and w.nzb.cleaned[-1] == small.name
    assert path.stat() == before and w.e.one(id)["file"]["path"] == str(path.relative_to(w.root)) and next(x for x in w.s.public()["sites"] if x["id"] == "release")["total"] == 2


@run
async def test_another_release_by_itself(w):
    """A torrent, after one that failed, and shared before it goes."""
    id, path = await film(w, eng=text(ENGLISH, "en"))
    names = [f"Paper.Harbour.2019.NL.Subs.{q}.WEB.H264-GRP" for q in ("480p", "720p")]
    w.browser.rows = [film_row(names[0], gb=1), film_row(names[1], gb=2, protocol="torrent")]
    w.s.switch("film", True)
    w.s.filed("film", [id])
    await asyncio.gather(*w.s.tasks)
    h = lambda: w.store.one("SELECT * FROM subtitle_hunts")
    assert h()["tries"] == 0 and len(w.nzb.jobs) == 1
    w.nzb.jobs["job0"].update(state="failed", message="Incomplete.")
    row = await look_again(w)
    assert "The other release didn't come in: Incomplete." in row["steps"] and not w.nzb.jobs and len(w.vpn.jobs) == 1
    # one search stays one entry: what went before is in it, and nothing of it still says that it waits
    assert [len(j["rows"]) for j in w.s.now()["jobs"]] == [1, 0] and [len(j["rows"]) for j in w.s.history(10 ** 9)] == [1, 0]
    assert any(x.startswith(f"Downloading for its subtitles: {names[0]} (") for x in row["steps"]) and row["state"] == "dim"
    mkv(w.down / "Torrent downloads/Movie Downloads" / names[1] / "a.mkv", dut=text(DUTCH, "nl", 2))
    w.vpn.jobs["job0"].update(state="seeding", name=names[1])
    row = await look_again(w)
    assert row["state"] == "good" and not h() and path.with_suffix(".nl.srt").exists()
    assert len([j for j in w.s.now()["jobs"] if j["rows"]]) == 1 and all(any(x.startswith(f"Downloading for its subtitles: {n} (") for x in row["steps"]) for n in names)
    assert not any(BORROWING in r["result"] for j in w.s.history(10 ** 9) for r in j["rows"])
    await look_again(w)
    assert w.vpn.jobs and not w.s.public()["loans"]
    w.vpn.jobs["job0"]["state"] = "done"
    await look_again(w)
    assert not w.vpn.jobs and not w.store.all("SELECT * FROM subtitle_loans")
    # switched off, or while a site gives nothing more today: no whole release
    path.with_suffix(".nl.srt").unlink()
    w.browser.rows = [film_row(names[0].replace("GRP", "NEW"), gb=1)]
    w.store.put("subtitle_release", {"on": False})
    await hand(w, id)
    w.store.put("subtitle_release", {"on": True})
    w.s.sites.rest["subdl"] = time.time() + 999
    w.s.filed("film", [id])
    await asyncio.gather(*w.s.tasks)
    assert not w.nzb.jobs


@run
async def test_accounts(w):
    w.store.put("subtitle_sites", {})
    save = w.s.sites.save
    with pytest.raises(ConnectorError, match="Connect"):
        await w.s.by_hand("film", 1)
    for config, why in (({"api_key": "x", "username": "sam", "password": " pass "}, "API key"), ({"api_key": "open-key", "username": "sam", "password": "no"}, "username"), ({"api_key": "open-key"}, "needs")):
        with pytest.raises(ConnectorError, match=why):
            await save("opensubtitles", config)
    with pytest.raises(ConnectorError, match="SubDL doesn't"):
        await save("subdl", {"api_key": "x"})
    assert not w.s.sites.saved()
    await save("opensubtitles", {"api_key": " open-key ", "username": "sam", "password": " pass "})
    await save("opensubtitles", {"api_key": "", "username": "sam", "password": ""})          # keeps what was saved
    await save("subdl", {"api_key": "subdl-key"})
    shown = json.dumps(w.s.public())
    assert "open-key" not in shown and "pass" not in shown and "subdl-key" not in shown and w.s.public()["sites"][0]["allowed"] == 20


@run
async def test_one_episode_out_of_a_season(w):
    want = Wanted("series", 1, "", "Bad Kiwi", Path("x.mkv"), Path("."), "Bad.Kiwi.S01.1080p.WEB.H264-GRP", imdb="tt0000001", season=1, number=2)
    w.net.subdl = [("nl", "Bad.Kiwi.S01.1080p.WEB.H264-GRP", {f"Bad.Kiwi.S01E0{n}.srt": srt(DUTCH[:20 + n], "nl") for n in (1, 2, 3)}, {"full_season": True, "episode": None, "episode_end": 0}),
                   ("nl", "Bad.Kiwi.S01E03.WEB-GRP", b"", {"episode": 3})]
    found = await w.s.sites.search("subdl", want, ["nl"], "")
    assert [f.id for f in found] == ["s0"] and len(await w.s.sites.fetch(found[0], want)) == 22


@run
async def test_series_after_a_download(films):          # noqa: F811
    """The whole way for a season, with the number at IMDb from TVmaze."""
    store, net = films.store, Net()
    store.put("series_mode", "on")
    store.put("subtitle_sites", {"subdl": {"api_key": "subdl-key"}})
    s = Subtitles(store, httpx.MockTransport(net))
    s.films, s.series = films.e, BuiltinSeries(store, films.browser, films.vpn, films.nzb, root=str(films.root), filed=s.filed)
    s.series.guide.web = httpx.AsyncClient(transport=httpx.MockTransport(Web()))
    id = await s.series.add("tvdb:1003", "future")
    await settle(s.series)
    s.switch("series", True)
    release = "Harbor.2022.S01.1080p.WEB.H264-GRP"
    for n in range(1, 7):
        mkv(films.down / release / f"Harbor.2022.S01E0{n}.1080p.WEB.H264-GRP.mkv", eng=text(ENGLISH, "en"))
    eps = [e["id"] for e in s.series.parts(id)]
    net.subdl = [("nl", "Harbor.2022.S01E01.WEB-X", srt(DUTCH, "nl", 3), {})]
    store.run("INSERT INTO grabs (series_id,episodes,release,protocol,job,quality,created,moved) VALUES (?,?,?,'torrent','j',?,1,1)", id, json.dumps(eps), release, "{}")
    await s.series.bring_in(store.one("SELECT * FROM grabs"), films.down / release, True)
    await asyncio.gather(*s.tasks)
    job = s.now("series", id)["jobs"][0]
    assert job["of"] == 6 and job["rows"][0]["label"].endswith("S01E01") and {r["result"] for r in job["rows"]} == {"Dutch subtitles added."}
    assert sum(p.name.endswith(".nl.srt") for p in films.root.rglob("*")) == 6 and all(e["file"]["subs"] == ["en", "nl"] for e in s.series.parts(id)) and not store.all("SELECT * FROM subtitle_hunts")
    await s.by_hand("series", id, season=1)         # a season only does what is missing
    await asyncio.gather(*s.tasks)
    assert {r["result"] for r in s.now()["jobs"][0]["rows"]} == {ALREADY}
    with pytest.raises(ConnectorError, match="no file"):
        await s.by_hand("series", id, season=4)


def test_fits():
    assert [fits(RELEASE, [x]) for x in ("Paper Harbour 2019 1080p BluRay x264-GRP.srt", "Paper.Harbour.2019.720p.BluRay.x264-GRP", "Paper.Harbour.2019.720p.BluRay.x264-TWO", "Paper.Harbour.2019.WEB-DL-GRP", "")] == [3, 2, 1, 0, 0]
    assert fits("Bad.Kiwi.S01.1080p.WEB-DL", ["Bad.Kiwi.S01E01.WEB-DL"]) == 1


def test_fingerprint(tmp_path):
    p = tmp_path / "x"
    p.write_bytes((1).to_bytes(8, "little") * 20000)
    assert fingerprint(p) == f"{160000 + 16384:016x}"


@run
async def test_languages_on_the_posters(w):
    id, video = await film(w, eng=text(ENGLISH, "en"))
    assert w.s.have("film") == {}
    await w.s.read_more()
    assert w.s.have("film") == {id: ["en"]}
    # a separate file counts too, once the title is looked at; a forced one or a picture doesn't
    video.with_suffix(".nl.forced.srt").write_text("1\n00:00:01,000 --> 00:00:02,000\nHoi\n")
    video.with_suffix(".nl.sup").write_bytes(b"PG")
    await w.s.look_at(id)
    assert w.s.have("film") == {id: ["en"]}
    video.with_suffix(".nl.srt").write_text("1\n00:00:01,000 --> 00:00:02,000\nHoi\n")
    await w.s.read_more()               # not again so soon
    assert w.s.have("film") == {id: ["en"]}
    await w.s.look_at(id)
    assert w.s.have("film") == {id: ["nl", "en"]}
    # another file: nothing is known of that one yet
    w.store.run("UPDATE films SET file=json_set(file,'$.size',5) WHERE id=?", id)
    assert w.s.have("film") == {}


@run
async def test_a_series_has_a_language_when_every_episode_has(w):
    s = 7
    w.store.run("PRAGMA foreign_keys=OFF")
    cols = {c["name"]: c for c in w.store.all("PRAGMA table_info(episodes)")}
    for n, said in ((1, dict(eng=text(ENGLISH, "en"), dut=text(ENGLISH, "nl"))), (2, dict(eng=text(ENGLISH, "en"))), (3, None)):
        path = f"Harbour/Season 1/Harbour - S01E0{n}.mkv"
        if said:
            mkv(w.root / path, **said)
        row = {k: (0 if "INT" in c["type"] or "REAL" in c["type"] else "") for k, c in cols.items() if c["notnull"] and c["dflt_value"] is None} | {"id": 100 + n, "series_id": s, "season": 1, "number": n, "file": json.dumps({"path": path}) if said else None}
        w.store.run(f"INSERT INTO episodes ({','.join(row)}) VALUES ({','.join('?' * len(row))})", *row.values())
    await w.s.read_more()
    assert w.s.have("series") == {s: ["en"]}
    (w.root / "Harbour/Season 1/Harbour - S01E02.nl.srt").write_text("1\n00:00:01,000 --> 00:00:02,000\nHoi\n")
    w.store.run("UPDATE subtitle_have SET created=1 WHERE item=102")
    await w.s.read_more()
    assert w.s.have("series") == {s: ["nl", "en"]}


@run
async def test_aligning_again(w):
    id, path = await film(w, eng=text(ENGLISH, "en"))
    w.store.put("subtitle_sites", {})           # needs no site
    file = path.with_suffix(".nl.srt")
    file.write_bytes(srt(DUTCH, "nl", 2.5))
    before, binned = file.read_bytes(), lambda: [p.read_bytes() for p in (w.root / RECYCLE).rglob("*.srt")]

    async def again():
        await w.s.by_hand("film", id, timing=True)
        await asyncio.gather(*w.s.tasks)
        return w.s.now("film", id)["jobs"][0]["rows"][0]
    row = await again()
    assert row["state"] == "good" and off(file, DUTCH) < .3 and binned() == [before] and {p.name for p in path.parent.iterdir()} == {path.name, file.name}
    # the report has all that is needed to do it over: what came in, what it was compared with and what became of it
    r = json.loads(w.s.reports("film", id))
    assert r["used"] and len(r["original"]) == len(r["lines"]) == len(DUTCH) and len(r["reference"]) == len(ENGLISH) and r["lines"][5]["now"] and r["lines"][5]["likely"][0][1] > .5
    # the second time it starts from what came in, and not from what was made of it
    made = file.read_bytes()
    row = await again()
    assert row["state"] == "good" and row["result"] == "Aligned again, with the same result. Nothing has changed." and file.read_bytes() == made and binned() == [before]
    assert [json.loads(x)["original"] for x in w.s.reports().splitlines()] == [r["original"]] * 2
    # one of something else stays as it is, and has a report too
    file.write_bytes(other := srt(align.invented(77)[1], "nl"))
    assert (await again())["state"] == "bad" and file.read_bytes() == other and not json.loads(w.s.reports(most=1))["used"]
    file.unlink()
    assert (await again())["result"] == "There is no Dutch srt file beside this video."


@run
async def test_the_english_file_is_checked_with_the_video(w):
    """An English file of another release fits every Dutch one that is timed with it, and all of it is wrong on screen."""
    id, path = await film(w)
    w.store.put("subtitle_sites", {})
    nl, en = path.with_suffix(".nl.srt"), path.with_suffix(".en.srt")
    seen = [[("nl", [(*x, "") for x in DUTCH])]]

    async def again(by):
        nl.write_bytes(srt(DUTCH, "nl", 9))
        en.write_bytes(srt(ENGLISH, "en", by))
        await w.s.by_hand("film", id, timing=True)
        await asyncio.gather(*w.s.tasks)
        return w.s.now("film", id)["jobs"][0]["rows"][0]["steps"], json.loads(w.s.reports(most=1))["timed_to"]
    with pytest.MonkeyPatch.context() as m:
        m.setattr("server.series.lines.witnesses", lambda *a: seen[0])
        steps, to = await again(17)
        assert any(x.startswith("That file was up to 17") for x in steps) and f"Timing taken from the file beside the video: {en.name}" in steps and off(nl, DUTCH) < .3 and off(en, ENGLISH) < .3 and to["file"] == en.name and abs(to["moved"] - 17) < .3
        steps, to = await again(0)
        assert not any("corrected" in x for x in steps) and off(nl, DUTCH) < .3 and en.read_bytes() == srt(ENGLISH, "en")
        en_other = srt(align.invented(77)[0], "en")
        nl.write_bytes(srt(DUTCH, "nl", 9))
        en.write_bytes(en_other)
        await w.s.by_hand("film", id, timing=True)
        await asyncio.gather(*w.s.tasks)
        assert off(nl, DUTCH) < .3 and en.read_bytes() == en_other and json.loads(w.s.reports(most=1))["timed_to"]["refused"]
        # only pictures: an English one of any release can be tried then, because it can be checked
        nl.unlink(), en.unlink()
        w.store.put("subtitle_sites", {"opensubtitles": {"api_key": "open-key", "username": "sam", "password": " pass "}})
        w.net.open = [("en", "Paper.Harbour.2019.WEB-OTHER", srt(ENGLISH, "en", 30), {}), ("nl", "Paper.Harbour.2019.HDTV-Z", srt(DUTCH, "nl", -12), {})]
        assert (await hand(w, id))["result"] == "English subtitles added. Dutch subtitles added." and off(nl, DUTCH) < .3 and off(en, ENGLISH) < .3
        to = json.loads(w.s.reports(most=1))["timed_to"]
        assert to["found"] == "opensubtitles:0" and to["checked"]["pictures"]
    seen[0] = []
    steps, to = await again(17)
    assert any("can say whether that file is in time" in x for x in steps) and "moved" not in to


@run
async def test_each_site_through_the_vpn(w):
    asked, state = [], {"error": ""}

    async def vpn(method, path, json):
        assert (method, path) == ("POST", "/ask")
        if state["error"]:
            raise ConnectorError(state["error"])
        asked.append(json["url"])
        r = w.net(httpx.Request(json["method"], json["url"], headers=json["headers"], content=base64.b64decode(json["data"])))
        return {"status": r.status_code, "headers": {k: v for k, v in r.headers.items() if k in ("content-type", "location")}, "data": base64.b64encode(r.content).decode()}
    sites, saved = w.s.sites, lambda: w.store.get("subtitle_sites")
    with pytest.raises(ConnectorError, match="can't be reached through the VPN"):         # nothing there yet: no other way
        await sites.through_vpn("subdl", True)
    sites.behind(vpn)
    id, video = await film(w, eng=text(ENGLISH, "en"))
    w.net.open = [("nl", "Paper.Harbour.2019.WEB-OTHER", srt(DUTCH, "nl", 7.5), {})]
    w.net.subdl = [("nl", "Paper.Harbour.2019.BluRay-X", srt(DUTCH[:-3], "nl"), {})]

    # it only goes on when the site answers there
    for site, name in (("subdl", "SubDL"), ("opensubtitles", "OpenSubtitles")):
        state["error"] = "The VPN is not connected, so the torrent client is off."
        with pytest.raises(ConnectorError, match=f"The VPN is not connected, so {name} isn't asked"):
            await sites.through_vpn(site, True)
        assert not saved()[site].get("vpn")
        state["error"] = ""
        await sites.through_vpn(site, True)
        assert saved()[site]["vpn"] and saved()[site]["api_key"]
    assert saved()["opensubtitles"]["password"] == " pass "

    # everything goes that way: logging in, searching, downloading, and where a site sends you on
    asked.clear()
    w.net.calls = []
    assert (await hand(w, id))["state"] == "good" and (await hand(w, id))["result"] == "Another Dutch subtitle added."
    assert len(asked) == len(w.net.calls) and {httpx.URL(x).host for x in asked} == {"api.opensubtitles.com", "www.opensubtitles.com", "api.subdl.com", "dl.subdl.com", "files.example"}

    # without a VPN nothing is asked at all, also not with a new key
    state["error"], w.net.calls, sites.token = "The VPN is not connected, so the torrent client is off.", [], None
    row = await hand(w, id)
    assert row["state"] == "bad" and "The VPN is not connected, so SubDL isn't asked." in row["steps"] and w.net.calls == []
    with pytest.raises(ConnectorError, match="VPN is not connected"):
        await sites.save("subdl", {"api_key": "subdl-key"})
    assert w.net.calls == []

    # one of them back to the normal connection, and a limit is understood through the VPN too
    await sites.through_vpn("subdl", False)
    assert w.net.calls and "vpn" not in saved()["subdl"] and saved()["opensubtitles"]["vpn"]
    state["error"], w.net.left = "", 0
    w.net.open.append(("nl", RELEASE, srt(DUTCH[:-5], "nl"), {}))
    await hand(w, id)
    assert sites.awake() == ["subdl"]


@run
async def test_only_the_missing_language(w):
    """With Dutch there, only English is looked for: also by hand, which used to add a second Dutch one."""
    id, path = await film(w, dut=text(DUTCH, "nl"))
    w.net.open = [("en", RELEASE, srt(ENGLISH, "en"), {}), ("nl", RELEASE, srt(DUTCH, "nl"), {})]
    row = await hand(w, id)
    assert row["state"] == "good" and row["result"] == "English subtitles added." and w.net.asked[0]["languages"] == "en" and w.net.fetched() == 1
    assert {p.name for p in path.parent.iterdir()} == {path.name, path.stem + ".en.srt"} and off(path.with_suffix(".en.srt"), ENGLISH) < .2
    # both there: by hand another Dutch one, and by itself nothing
    assert (await hand(w, id))["result"] == "Another Dutch subtitle added."
    w.s.switch("film", True)
    w.s.filed("film", [id])
    await asyncio.gather(*w.s.tasks)
    assert w.s.now()["jobs"][0]["rows"][0]["result"] == ALREADY and not w.store.all("SELECT * FROM subtitle_hunts")


@run
async def test_one_of_the_two_keeps_being_looked_for(w):
    id, path = await film(w, eng=text(ENGLISH, "en"))
    w.s.switch("film", True)
    w.s.filed("film", [id])
    await asyncio.gather(*w.s.tasks)
    w.store.run("UPDATE subtitle_hunts SET next=1, tries=6")
    w.s.look()
    await asyncio.gather(*w.s.tasks)
    assert w.s.without() == {"nl": ["Paper Harbour"], "en": []} and w.e.log()[0]["what"] == LAST
    # neither of the two
    mkv(path)
    w.store.run("UPDATE subtitle_hunts SET next=1, tries=6")
    w.s.look()
    await asyncio.gather(*w.s.tasks)
    assert w.s.without() == {"nl": ["Paper Harbour"], "en": ["Paper Harbour"]} and w.e.log()[0]["what"] == "No Dutch or English subtitles found, also not after the last try."


@run
async def test_timed_with_a_file_in_another_language(w):
    """The Spanish file that came with a film: without it only a subtitle made for this release could be used."""
    id, path = await film(w)
    spanish = path.with_suffix(".es.srt")
    spanish.write_bytes(lines.to_srt(text(ENGLISH, "de")).encode())
    w.net.open = [("en", "Paper.Harbour.2019.WEB-OTHER", srt(ENGLISH, "en", 30), {}), ("nl", "Paper.Harbour.2019.HDTV-Z", srt(DUTCH, "nl", -12), {})]
    row = await hand(w, id)
    assert row["result"] == "English subtitles added. Dutch subtitles added."
    assert f"Timing taken from the file beside the video: {spanish.name}" in row["steps"] and "Nothing in the video itself can say whether that file is in time." in row["steps"]
    assert off(path.with_suffix(".en.srt"), ENGLISH) < .2 and off(path.with_suffix(".nl.srt"), DUTCH) < .3
    assert {x["source"] for x in w.store.all("SELECT source FROM subtitle_seen WHERE file!=''")} == {spanish.name}


def test_which_file_times(tmp_path):
    video = mkv(tmp_path / "Film.mkv", ger=text(ENGLISH, "de"))
    english = video.with_suffix(".en.srt")
    video.with_suffix(".es.srt").write_bytes(srt(ENGLISH, "de", 5))
    assert lines.for_timing(video)[::2] == ("de", "")           # text in the video goes before a file in another language
    english.write_bytes(srt(ENGLISH, "en"))
    assert lines.for_timing(video)[::2] == ("en", english.name)
    assert lines.for_timing(video, without=frozenset([english.name]))[::2] == ("de", "")
    mkv(video)
    assert lines.for_timing(video, without=frozenset([english.name]))[::2] == ("es", "Film.es.srt")


@run
async def test_align_again_never_compares_with_what_came_of_it(w):
    """An English one that got its timing from the Dutch file says nothing about that Dutch file."""
    id, path = await film(w)
    path.with_suffix(".nl.srt").write_bytes(srt(DUTCH, "nl"))
    w.net.open = [("en", "Paper.Harbour.2019.WEB-OTHER", srt(ENGLISH, "en", 30), {})]
    assert (await hand(w, id))["result"] == "English subtitles added."
    before = path.with_suffix(".nl.srt").read_bytes()
    await w.s.by_hand("film", id, timing=True)
    await asyncio.gather(*w.s.tasks)
    row = w.s.now("film", id)["jobs"][0]["rows"][0]
    assert row["result"] == "There is nothing in the video to compare the timing with." and path.with_suffix(".nl.srt").read_bytes() == before


@run
async def test_english_out_of_another_release(w):
    id, path = await film(w, dut=text(DUTCH, "nl"))
    name = "Paper.Harbour.2019.{}.WEB.H264-{}"
    w.browser.rows = [film_row(name.format("720p", "NONE"), gb=1), film_row(name.format("1080p", "ENG"), gb=3, subs=["English"])]
    assert "Goes on by itself" in (await hand(w, id))["result"] and [j["name"] for j in w.nzb] == [name.format("1080p", "ENG")]
    mkv(w.down / "NzbDownloads/Movie Downloads" / name.format("1080p", "ENG") / "a.mkv", eng=text(ENGLISH, "en", 4))
    w.nzb.jobs["job0"].update(state="done")
    row = await look_again(w)
    assert row["result"] == "English subtitles added." and off(path.with_suffix(".en.srt"), ENGLISH) < .2


async def settle_down(w):
    """Until the library has nothing more to start."""
    while w.s.tasks:
        await asyncio.gather(*w.s.tasks)


async def films_(w, n, **said):
    out = []
    for i in range(n):
        tmdb = 100 + i
        path = mkv(w.root / f"Film {i}" / f"Film {i}.mkv", **said)
        w.store.run("INSERT INTO films (tmdb,title,path,profile,added,file) VALUES (?,?,?,1,1,?)", tmdb, f"Film {i}", f"Film {i}", json.dumps({"path": str(path.relative_to(w.root)), "release": RELEASE, "subs": []}))
        out.append(w.store.one("SELECT id FROM films WHERE tmdb=?", tmdb)["id"])
        os.utime(path, (1000 + i, 1000 + i))
    return out


@run
async def test_complete_my_library(w):
    old, new = await films_(w, 2, eng=text(ENGLISH, "en"))
    w.net.open = [("nl", RELEASE, srt(DUTCH, "nl"), {})]
    assert await w.s.missing() == {"own": {"films": 2, "episodes": 0, "nl": 2, "en": 0, "both": 0}, "radarr": {"films": 0, "episodes": 0, "nl": 0, "en": 0, "both": 0}, "share": 10}
    assert w.s.library() == {"state": "off"} and not w.net.calls
    begun = []
    real = w.s.begin
    w.s.begin = lambda kind, id, *a, **k: begun.append(id) or real(kind, id, *a, **k)
    assert await w.s.complete(radarr=False, automatic=True) == 2
    assert w.s.automatic() == {"film": True, "series": True} and not w.s.planned() and w.s.public()["waiting"] == 0
    await settle_down(w)
    assert begun == [new, old]          # the newest first, one at a time
    done = w.s.library()
    assert (done["state"], done["total"], done["done"], done["used"]) == ("done", 2, 2, 2) and not w.store.all("SELECT * FROM subtitle_hunts")
    assert [j["library"] for j in w.s.now()["jobs"]] == [True, True] and (await w.s.missing())["own"]["films"] == 0


@run
async def test_the_library_leaves_downloads_for_new_ones(w):
    a, b, c = await films_(w, 3, eng=text(ENGLISH, "en"))
    w.net.open = [("nl", RELEASE, srt(DUTCH, "nl"), {})]
    w.store.put("subtitle_sites", {"opensubtitles": w.store.get("subtitle_sites")["opensubtitles"] | {"allowed": 4}})
    assert await w.s.complete(radarr=False, automatic=True) == 3
    await settle_down(w)
    got = w.s.library()
    assert (got["done"], got["share"], got["used"], got["state"]) == (2, 2, 2, "running") and w.net.fetched() == 2
    w.s.look()
    assert not w.s.tasks            # nothing more today
    # a new download still gets it from OpenSubtitles, and is off the list of the library
    w.s.filed("film", [a])
    await settle_down(w)
    assert w.net.fetched() == 3 and w.s.library()["state"] == "done"


@run
async def test_the_library_waits_in_line(w):
    """With the share used up, the other site is still asked, and what stays missing waits until tomorrow without that being a try."""
    a, b = await films_(w, 2, eng=text(ENGLISH, "en"))
    w.net.open = [("nl", RELEASE, srt(DUTCH, "nl"), {})]
    w.store.run("INSERT INTO subtitle_counts VALUES ('library',?,10)", time.strftime("%Y-%m-%d"))
    w.store.put("subtitle_release", {"on": False})
    await w.s.complete(radarr=False, automatic=False)
    await settle_down(w)
    assert not w.net.fetched() and w.s.automatic() == {"film": False, "series": False}
    rows = w.store.all("SELECT * FROM subtitle_hunts")
    assert len(rows) == 2 and all(r["tries"] == 0 and r["next"] > time.time() and r["next"] == tomorrow() for r in rows)
    steps = w.s.now()["jobs"][0]["rows"][0]["steps"]
    assert "OpenSubtitles is left for new downloads now: the library has had its share for today." in steps and w.s.now()["jobs"][0]["rows"][0]["result"] == "In line until a site gives downloads again."
    # turning looking by itself off doesn't throw the list away
    w.s.switch("film", False)
    assert len(w.store.all("SELECT * FROM subtitle_hunts")) == 2


@run
async def test_the_library_can_be_paused_and_new_ones_go_first(w):
    a, b, c = await films_(w, 3, eng=text(ENGLISH, "en"))
    w.net.open = [("nl", RELEASE, srt(DUTCH, "nl"), {})]
    held = asyncio.Event()
    real, seen = w.s.hunt, []

    async def hunt(want, step, *args):
        seen.append(want.item)
        await held.wait()
        return await real(want, step, *args)
    w.s.hunt = hunt
    await w.s.complete(radarr=False, automatic=True)
    await asyncio.sleep(.1)
    w.s.pause(False)
    assert w.s.library()["state"] == "paused" and seen == [c]
    held.set()
    await settle_down(w)
    assert seen == [c] and w.s.library()["done"] == 1           # the one that was busy is finished, and no next one
    held.clear()
    w.s.pause(True)
    await asyncio.sleep(.1)
    w.s.filed("film", [a])          # the oldest comes in anew while the library is busy
    held.set()
    await settle_down(w)
    assert seen == [c, b, a] and w.s.library()["state"] == "done"


@run
async def test_radarr_films_only_when_asked(w):
    mine, theirs = await films_(w, 2, eng=text(ENGLISH, "en"))
    w.store.run("UPDATE films SET keeper='radarr' WHERE id=?", theirs)
    w.net.open = [("nl", RELEASE, srt(DUTCH, "nl"), {})]
    missing = await w.s.missing()
    assert missing["own"]["films"] == 1 and missing["radarr"]["films"] == 1
    assert await w.s.complete(radarr=False, automatic=False) == 1
    await settle_down(w)
    assert await w.s.complete(radarr=True, automatic=False) == 1
    await settle_down(w)
    assert w.net.fetched() == 2


@run
async def test_english_after_a_dutch_one_of_this_release(w):
    """Nothing to time with: a Dutch one that was made for this release is, and then the English one gets its timing."""
    id, path = await film(w)
    w.net.open = [("en", "Paper.Harbour.2019.WEB-OTHER", srt(ENGLISH, "en", 30), {}), ("nl", RELEASE, srt(DUTCH, "nl"), {})]
    row = await hand(w, id)
    assert row["result"] == "English subtitles added. Dutch subtitles added." and off(path.with_suffix(".en.srt"), ENGLISH) < .3
    assert w.store.one("SELECT source FROM subtitle_seen WHERE file LIKE '%.en.srt'")["source"] == path.with_suffix(".nl.srt").name


@run
async def test_what_came_of_a_bad_one_times_nothing(w):
    id, path = await film(w)
    w.net.open = [("en", RELEASE, srt(ENGLISH, "en", 30), {}), ("nl", "Paper.Harbour.2019.WEB-A", srt(DUTCH, "nl"), {})]
    await hand(w, id)
    assert path.with_suffix(".nl.srt").exists()
    w.net.open.append(("en", "Paper.Harbour.2019.WEB-OTHER", lines.to_srt([(a, b, x + " you") for a, b, x in text(ENGLISH, "en")]).encode(), {}))
    await w.s.bad("film", id, None, "timing", file=path.with_suffix(".en.srt").name)
    await asyncio.gather(*w.s.tasks)
    # the Dutch one has the wrong timing of the bad one, so the next English one is not timed with it
    assert w.s.now("film", id)["jobs"][0]["rows"][0]["state"] == "bad" and not path.with_suffix(".en.srt").exists()


def said_at(times, by=0.0):
    """Speech as it would be heard: the lines that somebody says, a little off."""
    dice = random.Random(3)
    return [(a + by + dice.gauss(0, .08), b + by + dice.gauss(0, .1)) for a, b in times]


@run
async def test_the_speech_check_is_only_tried(w):
    id, path = await film(w, eng=text(ENGLISH, "en"))
    for n, theirs in enumerate(await films_(w, 2)):
        (w.root / f"Film {n}" / f"Film {n}.en.srt").write_bytes(srt(align.invented(77)[0], "en"))
    w.store.put("subtitle_sites", {})           # needs no site
    heard = {"speech": said_at(ENGLISH), "length": ENGLISH[-1][1] + 60, "took": 41.0, "track": "eng eac3 5.1", "reading": 30.0, "recognising": 5.0, "size": 1234, "heard": "0990"}

    async def listen(video, going):
        assert video == path
        going(.5)
        return heard

    async def test():
        await w.s.by_hand("film", id, speech=True)
        await asyncio.gather(*w.s.tasks)
        return w.s.now("film", id)["jobs"][0]["rows"][0]
    # not when it was last read: reading it is the whole point
    written = lambda: (s := path.stat()) and (s.st_ino, s.st_size, s.st_mtime_ns)
    before = written()
    with pytest.MonkeyPatch.context() as m:
        m.setattr("server.speech.listen", listen)
        row = await test()
        assert row["state"] == "good" and row["result"] == "Speech check: it works for this video.", row["steps"]
        assert "Passed, as it is: 100% of the lines within half a second." in row["steps"] and "Passed: a subtitle read from back to front was refused." in row["steps"]
        assert any(x.startswith("Passed: the subtitle of Film ") for x in row["steps"])
        assert "Listened in 41 seconds, 30 of them reading the file." in " ".join(row["steps"])
        # kept, with what was heard and when the lines are, but none of their words
        kept = json.loads(w.s.reports("film", id))
        assert kept["speech_test"] and len(kept["lines"]) == len(ENGLISH) and kept["speech"] and kept["heard"] == "0990" and len(kept["rows"]) == 9
        assert written() == before and [*path.parent.iterdir()] == [path] and not w.net.calls
        # speech of something else: the timing isn't found
        heard["speech"] = said_at(align.invented(123)[0])
        assert (await test())["result"] == "Speech check: the timing of this video wasn't found."

        async def deaf(video, going):
            raise speech.Deaf("silent")
        m.setattr("server.speech.listen", deaf)
        assert (await test())["result"] == "This video has no sound that can be listened to."


def test_speech_matching_tries_every_shift():
    """Where little is heard the right shift stands out in no part by itself: it is still found, and what can't be placed
    for sure is called unsure."""
    english = align.invented(5)[0]
    whole, dice = english[-1][1], random.Random(1)
    end = whole + 120
    # in the last part half of the lines go unheard, and there are noises that aren't speech
    heard = [(a + dice.gauss(0, .2), b + dice.gauss(-.3, .3)) for a, b in english if a < whole * .7 or dice.random() < .5]
    heard = sorted(heard + [(t, t + .6) for t in (dice.uniform(whole * .7, end) for _ in range(60))])
    broken = [x for x in align.DAMAGE["breaks"](english)]
    moved, about = speech.match(broken, heard, end + 150)
    assert about["sure"] and sum(abs(a - c) <= .5 for (a, _), (c, _) in zip(moved, english)) >= .95 * len(english), about
    other = speech.match(align.invented(77)[0], heard, end)[1]
    assert not other["sure"], other
    assert not speech.match(english, heard[:5], end)[1]["sure"]


def test_speech_that_starts_after_the_line_shows():
    """As on a real film: every line comes half a second before anybody speaks and ends with the speech. The lines are not
    moved the whole half second, and a repair that lands at half a second isn't called wrong over a rounding error."""
    english = align.invented(5)[0]
    heard = [(a + .5, b) for a, b in english if b - a > .8]
    moved, about = speech.match(english, heard, english[-1][1] + 60)
    assert about["sure"] and all(.2 <= c - a <= .3 for (a, _), (c, _) in zip(english, moved)), about
    assert all(x["passed"] for x in speech.trial(english, heard, english[-1][1] + 60, []))


def test_when_somebody_speaks():
    step = speech.CHUNK / speech.RATE
    chances = [0] * 10 + [.9] * 20 + [.4] * 3 + [.9] * 5 + [0] * 10 + [.9] * 2 + [0] * 10
    # a short dip doesn't end it, and a click is nothing
    assert speech.pieces(chances) == [(round(10 * step - speech.PAD, 3), round(38 * step + speech.PAD, 3))]


def _sound(path, seconds, late=0.0, channels="5.1"):
    """A video with only silence in it."""
    import av
    with av.open(str(path), "w") as box:
        track = box.add_stream("ac3", rate=48000, layout=channels)
        import numpy as np
        for i in range(int(seconds * 48000 / 1536)):
            frame = av.AudioFrame.from_ndarray(np.zeros((track.layout.nb_channels, 1536), np.float32), format="fltp", layout=channels)
            frame.sample_rate, frame.pts = 48000, int(late * 48000) + i * 1536
            box.mux(track.encode(frame))
        box.mux(track.encode(None))
    return path


def test_listening_reads_the_sound(tmp_path):
    """The whole way, with the program that listens, the model and a real sound track."""
    async def test():
        found = await speech.listen(_sound(tmp_path / "x.mkv", 20, late=5))
        assert found["speech"] == [] and 24.5 < found["length"] < 26 and "ac3" in found["track"]
        (tmp_path / "broken.mkv").write_bytes(b"not a video")
        with pytest.raises(speech.Deaf, match="broken"):
            await speech.listen(tmp_path / "broken.mkv")
        mkv(tmp_path / "mute.mkv", eng=text(ENGLISH, "en"))
        with pytest.raises(speech.Deaf):
            await speech.listen(tmp_path / "mute.mkv")
    asyncio.run(test())


@run
async def test_a_new_subtitle_is_timed_with_the_speech(w):
    """Nothing built in and nothing beside the video: the sound says where the first one belongs, the other one follows it."""
    id, path = await film(w)
    w.heard = said_at(ENGLISH)
    w.net.open = [("en", "Paper.Harbour.2019.WEB-OTHER", srt(ENGLISH, "en", 30), {}), ("nl", "Paper.Harbour.2019.HDTV-Z", srt(DUTCH, "nl", -12), {})]
    row = await hand(w, id)
    assert row["result"] == "English subtitles added. Dutch subtitles added.", row["steps"]
    assert off(path.with_suffix(".en.srt"), ENGLISH) < .4 and off(path.with_suffix(".nl.srt"), DUTCH) < .6
    assert any(x.startswith("Lined up with the speech: moved up to 30") for x in row["steps"]) and len(w.listened) == 1
    assert '"speech_used"' in w.s.reports("film", id)


@run
async def test_what_the_speech_cannot_confirm(w):
    """A subtitle of something else is refused. One that is made for this release is still taken, as without the sound."""
    id, path = await film(w)
    w.heard = said_at(align.invented(123)[0])
    w.net.open = [("en", f"Paper.Harbour.2019.WEB-{n}", srt(ENGLISH, "en"), {}) for n in range(5)]
    row = await hand(w, id)
    assert "Its timing can't be checked with the speech." in row["steps"] and w.net.fetched() == 3          # no more of the day's downloads
    assert not path.with_suffix(".en.srt").exists()
    w.net.open = [("en", RELEASE, srt(ENGLISH, "en"), {})]
    row = await hand(w, id)
    assert "The speech couldn't confirm its timing. It is made for this release, so it should be right." in row["steps"] and path.with_suffix(".en.srt").is_file()


@run
async def test_little_talking_is_not_used(w):
    id, path = await film(w)
    w.heard = said_at(ENGLISH)[:30]
    w.net.open = [("en", "Paper.Harbour.2019.WEB-OTHER", srt(ENGLISH, "en"), {})]
    row = await hand(w, id)
    assert "There is too little talking in this video to check timing with." in row["steps"] and not w.net.fetched()


@run
async def test_a_file_that_is_clearly_off_is_corrected_and_can_be_put_back(w):
    id, path = await film(w)
    en, nl = path.with_suffix(".en.srt"), path.with_suffix(".nl.srt")
    before = srt(ENGLISH, "en", 8)
    en.write_bytes(before)
    w.heard = said_at(ENGLISH)
    w.net.open = [("nl", "Paper.Harbour.2019.HDTV-Z", srt(DUTCH, "nl", -12), {})]
    row = await hand(w, id)
    assert row["result"] == "Dutch subtitles added." and off(en, ENGLISH) < .4 and off(nl, DUTCH) < .6, row["steps"]
    [change] = w.s.public()["changed"]
    assert change["file"].endswith(".en.srt") and abs(change["moved"] - 8) < .4
    await w.s.put_back(change["id"])
    assert en.read_bytes() == before and not w.s.public()["changed"]
    with pytest.raises(ConnectorError, match="no longer in the list"):
        await w.s.put_back(change["id"])
    nl.unlink()                                     # searched again: what you put back is left alone
    w.store.run("DELETE FROM subtitle_seen")
    row = await hand(w, id)
    assert en.read_bytes() == before and any(x.startswith("You put this file back before") for x in row["steps"])


@run
async def test_a_file_that_is_nearly_right_or_in_doubt_is_left_alone(w):
    id, path = await film(w)
    en = path.with_suffix(".en.srt")
    w.net.open = [("nl", "Paper.Harbour.2019.HDTV-Z", srt(DUTCH, "nl"), {})]
    for heard, by, said in ((said_at(ENGLISH), .7, "The speech says that file is in time."),
                            (said_at(align.invented(123)[0]), 8, "The speech can't say for sure whether that file is in time, so it is left as it is.")):
        en.write_bytes(srt(ENGLISH, "en", by))
        w.heard = heard
        w.store.run("DELETE FROM subtitle_speech")
        row = await hand(w, id)
        assert said in row["steps"] and en.read_bytes() == srt(ENGLISH, "en", by) and not w.s.public()["changed"], row["steps"]
        path.with_suffix(".nl.srt").unlink(missing_ok=True)
        w.store.run("DELETE FROM subtitle_seen")

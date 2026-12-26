"""The NZB engine against a news server of its own, with everything that goes wrong in real life."""
import itertools
import json
import os
import random
import shutil
import subprocess
import tempfile
import threading
import time
import zlib
from pathlib import Path

import pytest

sabctools = pytest.importorskip("sabctools")
from server.usenet import nzb as nzbfile  # noqa: E402
from server.usenet.engine import Engine, Job, LoginRefused, Server  # noqa: E402
from tests.news import News, certificate, post  # noqa: E402

pytestmark = pytest.mark.skipif(not all(map(shutil.which, ("rar", "unrar", "par2", "7z"))), reason="needs rar, unrar, par2 and 7z")
LOGIN = {"host": "localhost", "port": 25563, "username": "reader", "password": "secret", "connections": 6}


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    folder = tmp_path_factory.mktemp("news")
    mp = pytest.MonkeyPatch()
    mp.setenv("SSL_CERT_FILE", str(certificate(folder)))
    w = type("World", (), {})()
    w.folder, w.main, w.spare = folder, News(folder, 25563), News(folder, 25564)
    w.plain = News(folder, 25565, secure=False)
    w.engine = Engine(folder / "NzbDownloads") if (folder / "NzbDownloads").mkdir() is None else None
    w.engine.precheck = True            # off unless you choose it; most tests here are about both
    w.engine.set_servers([LOGIN])
    w.video = random.Random(1).randbytes(3_000_000)
    yield w
    w.engine.close()
    mp.undo()


def upload(world, tmp, name="film.mkv", rar=("-v700k",), par2=("-r20", "-s20000"), content=None):
    (tmp / name).write_bytes(content or world.video)
    if rar is not None:
        subprocess.run(["rar", "a", "-m0", "-ep", "-idq", *rar, "set.rar", name], cwd=tmp, check=True)
        (tmp / name).unlink()
    if par2:
        subprocess.run(["par2", "create", "-q", "-q", *par2, "set.par2", *sorted(p.name for p in tmp.iterdir())], cwd=tmp, check=True, capture_output=True)
    return sorted(tmp.iterdir())


def finish(engine, id, seconds=20):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        j = next(j for j in engine.listing() if j["id"] == id)
        if j["state"] in ("done", "failed"):
            return j
        time.sleep(.05)
    raise AssertionError((j, engine.status()))


def result(engine, j):
    return {p.name: p.read_bytes() for p in (engine.root / j["result"]).rglob("*") if p.is_file()}


def test_normal(world, tmp_path):
    e = world.engine
    data = post([world.main], upload(world, tmp_path))
    world.main.asked.clear()
    j = finish(e, e.add(data, "My Film (2020).nzb", "manual"))
    assert j["state"] == "done" and j["result"] == "Manual downloads/My Film (2020)", j
    assert result(e, j) == {"film.mkv": world.video}
    bodies = sum(1 for w, _ in world.main.asked if w == "BODY")
    needed = sum(len(f.segments) for f in nzbfile.parse(data).files if f.blocks in (None, 0))
    assert bodies == needed and sum(1 for w, _ in world.main.asked if w == "STAT") > needed      # repair files were checked, not downloaded
    end = time.monotonic() + 5              # cleaning up comes just after "done"
    while (e.store / j["id"] / "data").exists() and time.monotonic() < end:
        time.sleep(.02)
    assert not (e.store / j["id"] / "data").exists()


def test_places(world, tmp_path):
    data = post([world.main], upload(world, tmp_path, rar=None, par2=None, content=b"x" * 5000))
    for place, folder in (("film", "Movie Downloads"), ("series", "TV Downloads"), ("manual", "Manual downloads")):
        assert finish(world.engine, world.engine.add(data, "P", place))["result"] == f"{folder}/P"
    assert finish(world.engine, world.engine.add(data, "P", "manual"))["result"] == "Manual downloads/P (2)"


def test_removing_with_files(world, tmp_path):
    e = world.engine
    data = post([world.main], upload(world, tmp_path, rar=None, par2=None, content=b"x" * 5000))
    a, b, c = (finish(e, e.add(data, "Gone", "series")) for _ in range(3))
    assert [x["result"] for x in (a, b, c)] == ["TV Downloads/Gone", "TV Downloads/Gone (2)", "TV Downloads/Gone (3)"]
    e.remove(a["id"], files=True)
    e.remove(b["id"])
    assert sorted(p.name for p in (e.root / "TV Downloads").glob("Gone*")) == ["Gone (2)", "Gone (3)"]
    e.find(c["id"]).result = "TV Downloads/.."          # never anything but its own folder
    e.remove(c["id"], files=True)
    assert (e.root / "TV Downloads/Gone (3)").exists() and (e.root / "Manual downloads").exists()


def test_repair(world, tmp_path):
    files = upload(world, tmp_path)
    data = post([world.main], files, missing=[("set.part2.rar", 3), ("set.part1.rar", 1)], damaged=[("set.part3.rar", 2)])
    world.main.asked.clear()
    j = finish(world.engine, world.engine.add(data, "Damaged", "manual"))
    assert j["state"] == "done" and j["lost"] == 3 and j["verdict"]["state"] == "repairable" and j["verdict"]["missing"] == 2, j
    assert result(world.engine, j) == {"film.mkv": world.video}
    total = sum(len(f.segments) for f in nzbfile.parse(data).files)
    assert sum(1 for w, _ in world.main.asked if w == "BODY") < total       # only as many repair files as needed


def test_hidden_names(world, tmp_path):
    files = upload(world, tmp_path)
    hidden = {f.name: random.Random(f.name).randbytes(16).hex() for f in files}
    for subjects in (True, False):
        data = post([world.main], files, names=hidden, subjects=subjects, missing=[("set.part2.rar", 2)])
        j = finish(world.engine, world.engine.add(data, "Hidden", "manual"))
        assert j["state"] == "done", j["message"]
        assert result(world.engine, j) == {"film.mkv": world.video}


def test_meaningless_name_gets_the_title(world, tmp_path):
    data = post([world.main], upload(world, tmp_path, name="a8f7c6d5e4b3a2918070.mkv"))
    j = finish(world.engine, world.engine.add(data, "Nice Title", "manual"))
    assert list(result(world.engine, j)) == ["Nice Title.mkv"]


def test_broken_is_not_downloaded(world, tmp_path):
    files = upload(world, tmp_path, par2=("-r5", "-s20000"))
    gone = [(f"set.part{n}.rar", p) for n in (1, 2, 3) for p in range(1, 6)]
    data = post([world.main], files, missing=gone)
    assert world.engine.check(data)["state"] == "broken"
    world.main.asked.clear()
    id = world.engine.add(data, "Broken", "manual")
    j = finish(world.engine, id)
    assert j["state"] == "failed" and "15 of" in j["message"] and not any(w == "BODY" for w, _ in world.main.asked), j
    world.engine.act(id, "force")
    time.sleep(.2)
    j = finish(world.engine, id)
    assert j["state"] == "failed" and "Too much is damaged" in j["message"], j
    # the missing parts turn up later: only those are downloaded
    full = nzbfile.parse(data)
    good = post([world.spare], files)
    for a, b in zip(full.files, nzbfile.parse(good).files):
        for (m1, _), (m2, _) in zip(a.segments, b.segments):
            world.main.articles[m1] = world.spare.articles[m2]
    world.main.asked.clear()
    world.engine.act(id, "retry")
    time.sleep(.2)
    j = finish(world.engine, id)
    assert j["state"] == "done" and result(world.engine, j) == {"film.mkv": world.video}, j
    assert sum(1 for w, _ in world.main.asked if w == "BODY") < 25


def test_without_a_check_beforehand(world, tmp_path, monkeypatch):
    from server.usenet.client import Usenet
    e = world.engine
    monkeypatch.setattr(e, "precheck", False)
    # large enough to see that it stops on the way
    files = upload(world, tmp_path, rar=("-v400k",), par2=("-r5", "-s100000"), content=random.Random(8).randbytes(16_000_000))
    asked = lambda what: sum(w == what for w, _ in world.main.asked)
    world.main.asked.clear()
    assert finish(e, e.add(post([world.main], files), "Straight away", "manual"))["state"] == "done" and not asked("STAT")
    gone = [(f.name, p) for f in files if f.suffix == ".rar" for p in (1, 2)]
    data = post([world.main], files, missing=gone)
    world.main.asked.clear()
    world.main.delay = .02
    j = finish(e, e.add(data, "Bad", "manual"))
    world.main.delay = 0
    assert j["state"] == "failed" and "stopped" in j["message"]
    assert asked("BODY") < sum(len(f.segments) for f in nzbfile.parse(data).files if not f.par2)        # it didn't go on to the end
    # who had saved the old setting gets it off once, and can turn it on again
    store = type("S", (dict,), {"put": dict.__setitem__})({"usenet_settings": {"precheck": True, "limit_kb": 5}})
    assert Usenet(store).settings() == {"limit_kb": 5, "precheck": False, "paused": False}
    store.put("usenet_settings", {"precheck": True})
    assert Usenet(store).settings()["precheck"] is True


def test_gives_up_quickly(world, tmp_path, monkeypatch):
    """Providers are slow with parts they no longer have. A few all over the download have to be enough then."""
    e, rnd = world.engine, random.Random(3)
    monkeypatch.setattr(e, "precheck", False)
    files = []
    for i in range(24):
        files.append(tmp_path / f"set.part{i + 1:02}.rar")
        files[-1].write_bytes(rnd.randbytes(2_000_000))
    files.append(tmp_path / "set.vol00+10.par2")
    files[-1].write_bytes(rnd.randbytes(4_000_000))
    parts = [(f.name, n) for f in files for n in range(1, 21)]
    hidden = {"names": {f.name: rnd.randbytes(12).hex() for f in files}, "subjects": False}
    (tmp_path / "small.mkv").write_bytes(b"x" * 300_000)
    good = post([world.main], [tmp_path / "small.mkv"])
    for kw in ({}, hidden):
        data = post([world.main], files, missing=[p for p in parts if rnd.random() < .6], **kw)
        world.main.asked.clear()
        world.main.search = .15
        j = finish(e, e.add(data, "Mostly gone", "manual"))
        after = time.monotonic()
        nxt = finish(e, e.add(good, "The next one", "manual"))              # doesn't wait for old answers
        assert nxt["state"] == "done" and time.monotonic() - after < 1.5, time.monotonic() - after
        world.main.search = 0
        assert j["state"] == "failed" and "all over this download" in j["message"], (kw, j)
        assert len(world.main.asked) < 200, len(world.main.asked)           # of 520
    # one file completely gone is much in one place, but little of the whole: that goes on, and the repair decides
    data = post([world.main], files, missing=[p for p in parts if p[0] == "set.part01.rar"])
    j = finish(e, e.add(data, "One file gone", "manual"))
    assert "all over" not in j["message"] and "was stopped" not in j["message"] and j["done"] == j["size"], j
    # and after it nothing is left behind that holds up the next one
    assert not e.checks


def test_disguised_and_too_much_gone(world, tmp_path, monkeypatch):
    from server.usenet.engine import chance
    names = lambda n, size: type("F", (), {"name": n, "size": size, "par2": False, "blocks": None})()
    files = [names(random.Random(i).randbytes(12).hex(), 1000) for i in range(10)]
    assert chance(files, 0)[0] == "complete" and chance(files, 1400)[0] == "unclear" and chance(files, 1600)[0] == "broken"


def test_sample_first(world, tmp_path, monkeypatch):
    from server.usenet import engine as module
    monkeypatch.setattr(module, "SAMPLE", 10)
    e, files = world.engine, upload(world, tmp_path, par2=("-r5", "-s20000"))
    stats = lambda: sum(w == "STAT" for w, _ in world.main.asked)
    data = post([world.main], files)
    parts = sum(len(f.segments) for f in nzbfile.parse(data).files)
    world.main.asked.clear()
    j = finish(e, e.add(data, "Whole", "manual"))
    assert j["state"] == "done" and stats() == 10 and j["verdict"]["parts"] == parts
    # the first part is always in the sample, so here everything is asked for
    world.main.asked.clear()
    j = finish(e, e.add(post([world.main], files, missing=[(files[0].name, 1)]), "One gone", "manual"))
    assert j["state"] == "done" and stats() == 10 + parts and result(e, j) == {"film.mkv": world.video}
    # what the sample doesn't see is noticed on the way, and then it stops
    real = module.Check.__init__
    monkeypatch.setattr(module.Check, "__init__", lambda self, f, sample=0: (real(self, f, sample), setattr(self, "pending", {0: module.deque(list(self.pending[0])[:1])}), setattr(self, "total", 1), setattr(self, "left", 1))[0])
    gone = [(f"set.part{n}.rar", p) for n in (2, 3) for p in range(1, 8)]
    world.main.delay = .1           # otherwise everything is in before anyone has looked
    try:
        j = finish(e, e.add(post([world.main], files, missing=gone), "Broken later", "manual"))
    finally:
        world.main.delay = 0
    assert j["state"] == "failed" and "was stopped" in j["message"] and j["verdict"]["state"] == "broken", j


def test_whole_files_are_not_read_again(world, tmp_path, monkeypatch):
    e, seen = world.engine, []
    real = sabctools.Par2Repairer

    class Watch:
        """The real one, with a note of how many files it didn't have to read."""
        def __init__(self, *a, **k):
            self.__dict__["r"] = real(*a, **k)

        def __getattr__(self, name):
            return getattr(self.r, name)

        def __setattr__(self, name, value):
            setattr(self.r, name, value)

        def verify(self):
            out = self.r.verify()
            seen.append((self.r.quick_verified_files, self.r.recoverable_file_count))
            return out
    monkeypatch.setattr(sabctools, "Par2Repairer", Watch)
    files = upload(world, tmp_path)
    count = sum(f.suffix == ".rar" for f in files)
    hidden = {f.name: random.Random(f.name).randbytes(16).hex() for f in files}
    for kw, quick in (({}, count), ({"names": hidden, "subjects": False}, count), ({"missing": [("set.part2.rar", 2)]}, count), ({"damaged": [("set.part2.rar", 2)]}, count)):
        seen.clear()
        j = finish(e, e.add(post([world.main], files, **kw), "Quick", "manual"))
        assert j["state"] == "done" and result(e, j) == {"film.mkv": world.video}, j
        assert seen[0] == (quick, count), (kw, seen)
    # parts that are each fine, but not what par2 describes: then everything is read, and it's noticed
    wrong = files[1].read_bytes()
    files[1].write_bytes(wrong[:300_000] + b"!" + wrong[300_001:])
    seen.clear()
    j = finish(e, e.add(post([world.main], files), "Changed", "manual"))
    assert j["state"] == "done" and seen[0] == (count - 1, count) and result(e, j) == {"film.mkv": world.video}


def test_checking_goes_up_once(world, tmp_path, monkeypatch):
    """Two sets, one with a missing file: the percentage never starts again within one step."""
    monkeypatch.setattr(Engine, "vouch", staticmethod(lambda job, r, share: None))
    seen, files = [], []
    for name in ("one", "two"):
        d = tmp_path / name
        d.mkdir()
        for i in range(3):
            (d / f"{name}{i}.mkv").write_bytes(random.Random(name + str(i)).randbytes(2_000_000))
        subprocess.run(["par2", "create", "-q", "-q", "-r60", "-s20000", f"{name}.par2", *sorted(p.name for p in d.iterdir())], cwd=d, check=True, capture_output=True)
        files += sorted(d.iterdir())
    gone = next(f for f in files if f.name == "one1.mkv")
    data = post([world.main], [f for f in files if f != gone])
    real = Job.__setattr__

    def watch(self, k, v):
        real(self, k, v)
        if k == "stage" and v and getattr(self, "state", "") in ("verifying", "repairing"):
            seen.append((self.state, v))
    monkeypatch.setattr(Job, "__setattr__", watch)
    e = world.engine
    j = finish(e, e.add(data, "Two sets", "manual"))
    assert j["state"] == "done" and len(result(e, j)) == 6, j
    steps = [[v for _, v in g] for _, g in itertools.groupby(seen, key=lambda x: x[0])]
    assert len(steps) >= 2 and all(g == sorted(g) and g[-1] <= 100.01 for g in steps), steps


@pytest.mark.parametrize("rar", [("-v700k",), None])
def test_series_are_unpacked_where_they_stay(world, tmp_path, monkeypatch, rar):
    """The series folder is another disk. Filing afterwards may not copy anything."""
    from server.series import files
    far = Path(tempfile.mkdtemp(dir="/dev/shm"))
    (tmp_path / "up").mkdir()
    (tmp_path / "down").mkdir()
    e = Engine(tmp_path / "down", far)
    try:
        assert far.stat().st_dev != tmp_path.stat().st_dev
        (far / ".huisbios-incoming/old").mkdir(parents=True)
        e.set_servers([LOGIN])
        data = post([world.main], upload(world, tmp_path / "up", rar=rar))
        j = finish(e, e.add(data, "Show.S01E01", "series"))
        assert j["state"] == "done" and j["result"] == f".huisbios-incoming/{j['id']}/Show.S01E01", j
        assert [p.name for p in (far / j["result"]).iterdir()] == ["film.mkv"] and not list((tmp_path / "down/TV Downloads").iterdir())
        monkeypatch.setattr(files.disk, "copy", lambda *a: pytest.fail("copied"))
        files.bring_in(far / j["result"] / "film.mkv", far / "Show/Season 1/one.mkv", far, True)
        assert (far / "Show/Season 1/one.mkv").read_bytes() == world.video
        e.remove(j["id"], True)
        assert not list((far / ".huisbios-incoming/").glob(j["id"]))
        # a download chosen by hand stays in the downloads folder, and so does everything when the series folder is closed
        j = finish(e, e.add(data, "By hand", "manual"))
        assert j["result"] == "Manual downloads/By hand"
        shutil.rmtree(far / ".huisbios-incoming")
        (far / ".huisbios-incoming").write_text("in the way")
        j = finish(e, e.add(data, "Show.S01E02", "series"))
        assert j["result"] == "TV Downloads/Show.S01E02" and result(e, j) == {"film.mkv": world.video}
        (far / ".huisbios-incoming").unlink()
        (far / ".huisbios-incoming/lost").mkdir(parents=True)
        Engine(tmp_path / "down", far).close()
        assert not (far / ".huisbios-incoming/lost").exists()
    finally:
        e.close()
        shutil.rmtree(far)


@pytest.mark.parametrize("rar", (None, ("-v700k",)))
def test_manual_downloads_have_their_own_disk(world, tmp_path, monkeypatch, rar):
    from server.usenet import engine as module
    root, manual, up = tmp_path / "root", Path(tempfile.mkdtemp(dir="/dev/shm")), tmp_path / "up"
    root.mkdir(), up.mkdir()
    (manual / "Mine").mkdir()
    (manual / "Mine/film.mkv").write_text("already here")
    e = Engine(root, tmp_path / "no series", manual)
    try:
        e.set_servers([LOGIN])
        data = post([world.main], upload(world, up, rar=rar))
        j = finish(e, e.add(data, "Mine", "manual"))
        assert j["state"] == "done" and j["result"] == str(manual / "Mine (2)") and result(e, j) == {"film.mkv": world.video}, j
        assert (manual / "Mine/film.mkv").read_text() == "already here"
        time.sleep(.3)
        assert not list((manual / module.INCOMING).iterdir()) and not list((root / "Manual downloads").iterdir())
        assert finish(e, e.add(data, "Film", "film"))["result"] == "Movie Downloads/Film"
        e.remove(j["id"])                               # clearing the list keeps the files
        assert (manual / "Mine (2)/film.mkv").exists()
        k = finish(e, e.add(data, "Other", "manual"))
        e.remove(k["id"], files=True)
        assert not (manual / "Other").exists() and (manual / "Mine").exists()
    finally:
        e.close()
        shutil.rmtree(manual)


def test_connections_are_kept_after_giving_up(world, tmp_path):
    """The provider allows exactly as many as are set, and still counts closed ones for a while."""
    server = News(world.folder, 25571, most=4)
    server.linger, server.delay = 3, .02
    for n in ("a", "b"):
        (tmp_path / n).mkdir()
    bad = upload(world, tmp_path / "a", par2=None)
    bad = post([server], bad, missing=[(f.name, n) for f in bad for n in range(1, 8, 2)])
    good = post([server], upload(world, tmp_path / "b"))
    (tmp_path / "root").mkdir()
    e = Engine(tmp_path / "root")
    try:
        e.set_servers([LOGIN | {"port": 25571, "connections": 4}])
        problems = []
        for n in range(4):
            assert finish(e, e.add(bad, f"Bad {n}", "series"))["state"] == "failed"
            problems.append(e.status()["servers"][0]["problem"])
            start = time.monotonic()
            assert finish(e, e.add(good, f"Good {n}", "series"))["state"] == "done"
            assert time.monotonic() - start < 3
        assert not any(problems) and server.refused == 0 and server.opened == 4, (problems, server.refused, server.opened)
        # when the connections really are taken for a moment, it just waits
        e.set_servers([])
        time.sleep(1.5)
        server.now += 4
        e.set_servers([LOGIN | {"port": 25571, "connections": 4}])
        id = e.add(good, "Later", "series")
        time.sleep(2)
        assert server.refused and not e.status()["servers"][0]["problem"]
        server.now -= 4
        assert finish(e, id)["state"] == "done"
    finally:
        e.close()


def test_only_around_a_gap_is_read(world, tmp_path, monkeypatch):
    """A part missing from every file, which used to mean that everything was read again."""
    seen, real = [], Engine.vouch

    def vouch(self, job, r, share):
        text = real(self, job, r, share)
        seen.append((text, r.quick_verified_files))
        return text
    monkeypatch.setattr(Engine, "vouch", vouch)
    files = upload(world, tmp_path, rar=("-v700k",), par2=("-r60", "-s20000"))
    rars = [f.name for f in files if f.suffix == ".rar"]
    e = world.engine
    for n, case in enumerate(([(f, 3) for f in rars], [(rars[0], 1), (rars[1], 7), (rars[1], 4)], [(rars[-1], 1)])):
        j = finish(e, e.add(post([world.main], files, missing=case), f"Gaps {n}", "manual"))
        assert j["state"] == "done" and result(e, j) == {"film.mkv": world.video}, j
        text, quick = seen.pop()
        assert "0 to be read" in text and quick == len(rars), (text, quick)
    # a part that is damaged but says it isn't: then the files are read after all
    monkeypatch.setattr(Engine, "vouch", real)
    data = post([world.main], files, damaged=[(rars[1], 2)])
    j = finish(e, e.add(data, "Damaged", "manual"))
    assert j["state"] == "done" and result(e, j) == {"film.mkv": world.video}


def test_one_part_never_answered(world, tmp_path, monkeypatch):
    from server.usenet import engine as module
    real = module.time.sleep
    monkeypatch.setattr(module.time, "sleep", lambda s: real(min(s, .05)))
    data = post([world.main], upload(world, tmp_path))
    f = next(f for f in nzbfile.parse(data).files if f.name == "set.part2.rar")
    world.main.trap = f.segments[3][0]
    try:
        j = finish(world.engine, world.engine.add(data, "Hangs up", "manual"))
    finally:
        world.main.trap = ""
    assert j["state"] == "done" and result(world.engine, j) == {"film.mkv": world.video}


def test_waiting_for_its_turn(world, tmp_path, monkeypatch):
    busy, go = threading.Event(), threading.Event()
    real = Engine.repair

    def repair(self, job):
        busy.set()
        assert go.wait(20)
        real(self, job)
    monkeypatch.setattr(Engine, "repair", repair)
    e, data = world.engine, post([world.main], upload(world, tmp_path))
    one = e.add(data, "First", "manual")
    assert busy.wait(20)
    two = e.add(data, "Second", "manual")
    state = lambda id: next(j for j in e.listing() if j["id"] == id)["state"]
    end = time.monotonic() + 15
    while state(two) != "waiting" and time.monotonic() < end:
        time.sleep(.05)
    assert (state(one), state(two)) == ("verifying", "waiting")
    go.set()
    assert finish(e, one)["state"] == finish(e, two)["state"] == "done"


def watch_reading(monkeypatch):
    """How many blocks are read from the disk, and whether par2 has to read files itself."""
    read, whole, real, verify = [], [], Engine.read_blocks, Engine.vouch

    def blocks(self, *a):
        read.append(real(self, *a))
        return read[-1]

    def vouch(self, job, r, share):
        text = verify(self, job, r, share)
        whole.append(r.recoverable_file_count - r.quick_verified_files)
        return text
    monkeypatch.setattr(Engine, "read_blocks", blocks)
    monkeypatch.setattr(Engine, "vouch", vouch)
    return read, whole


@pytest.mark.parametrize("hidden", (False, True))
@pytest.mark.parametrize("end", ("stopped", "killed", "power cut", "old version"))
def test_restart_keeps_what_was_checked(world, tmp_path, monkeypatch, end, hidden):
    """After a stop, or when Huisbios is killed, nothing has to be read again. After a power cut everything has."""
    from server.usenet import engine as module
    read, whole = watch_reading(monkeypatch)
    (tmp_path / "up").mkdir()
    files = upload(world, tmp_path / "up", rar=("-v400k",))
    names = {f.name: random.Random(f.name).randbytes(16).hex() for f in files} if hidden else None
    data = post([world.main], files, names=names, subjects=not hidden)
    root = tmp_path / "root"
    root.mkdir()
    world.main.delay = .05
    first = Engine(root)
    first.set_servers([LOGIN | {"connections": 2}])
    id = first.add(data, "Again", "series")
    while first.listing()[0]["done"] < 1_500_000:
        time.sleep(.02)
    sums = first.store / id / "sums.json"
    first.close()
    time.sleep(.5)
    body = json.loads(sums.read_text())
    assert body["clean"]
    if end in ("killed", "power cut"):
        sums.write_text(json.dumps(body | {"clean": False}))
    elif end == "old version":
        sums.write_text(json.dumps([row[:2] for row in body["files"]]))
    if end == "power cut":
        monkeypatch.setattr(module, "boot", lambda: "another")
    world.main.delay = 0
    second = Engine(root)
    second.set_servers([LOGIN])
    j = finish(second, id)
    assert result(second, j) == {"film.mkv": world.video}
    assert bool(sum(read)) is (end == "power cut") and whole == [0], (read, whole)
    second.close()


def test_stopped_while_unpacking(world, tmp_path, monkeypatch):
    """Episodes without an archive, some of them already copied: after the restart nothing is read again or rebuilt."""
    from server.usenet import engine as module
    read, whole = watch_reading(monkeypatch)
    root, series, up = tmp_path / "root", Path(tempfile.mkdtemp(dir="/dev/shm")), tmp_path / "up"
    root.mkdir(), up.mkdir()
    videos = {f"Show.S01E0{n}.mkv": random.Random(n).randbytes(900_000) for n in (1, 2, 3)}
    for name, content in videos.items():
        (up / name).write_bytes(content)
    subprocess.run(["par2", "create", "-q", "-q", "-r20", "-s20000", "set.par2", *videos], cwd=up, check=True, capture_output=True)
    files = sorted(up.iterdir())
    data = post([world.main], files, names={f.name: random.Random(f.name).randbytes(16).hex() for f in files}, subjects=False)
    first, real, copied, go = Engine(root, series), module.disk.copy, threading.Event(), threading.Event()

    def copy(a, b, progress):
        if copied.is_set():
            go.wait(20)
            raise module.Trouble("Stopped.")
        real(a, b, progress)
        copied.set()
    monkeypatch.setattr(module.disk, "copy", copy)
    try:
        first.set_servers([LOGIN])
        id = first.add(data, "Show S01", "series")
        assert copied.wait(20)
        time.sleep(.2)
        first.stopping = True
        go.set()
        first.close()
        monkeypatch.setattr(module.disk, "copy", real)
        # also when the new names weren't saved, as in earlier versions
        job = first.store / id / "job.json"
        body = json.loads(job.read_text())
        assert {f["name"] for f in body["files"]} >= set(videos)
        for f in body["files"]:
            f["name"] = "x" + f["name"]
        job.write_text(json.dumps(body))
        second = Engine(root, series)
        second.set_servers([LOGIN])
        j = finish(second, id)
        assert j["state"] == "done" and {p.name: p.read_bytes() for p in (series / j["result"]).iterdir()} == videos, j
        assert whole == [0, 0] and not sum(read), (whole, read)
        second.close()
    finally:
        shutil.rmtree(series)


def test_reading_goes_on_after_a_restart(world, tmp_path, monkeypatch):
    """One large disguised file about which nothing is known any more: the update that stopped the check doesn't undo it."""
    from server.usenet import engine as module
    read, whole = watch_reading(monkeypatch)
    (tmp_path / "up").mkdir()
    files = upload(world, tmp_path / "up", name="TKil2OoPWOF7GQPFG9j0OTqPP6w3Bmys.mkv", rar=None)
    data = post([world.main], files, names={f.name: random.Random(f.name).randbytes(16).hex() for f in files}, subjects=False)
    root = tmp_path / "root"
    root.mkdir()
    first = Engine(root)
    real, seen = Engine.keep_sums, threading.Event()

    def forget(self, jobs, clean=False):
        if self is first and not clean:
            for w in jobs[0].files:             # as in a job from before this was kept
                w.start, w.sums = None, {}
        real(self, jobs, clean)
    monkeypatch.setattr(Engine, "keep_sums", forget)
    crc = module.zlib.crc32

    class Slow:
        crc32 = staticmethod(lambda piece, start=0: (seen.set() if first.jobs[0].stage > 40 else None, time.sleep(.01), crc(piece, start))[2])
    monkeypatch.setattr(module, "zlib", Slow)
    first.set_servers([LOGIN])
    id = first.add(data, "Again", "series")
    assert seen.wait(20)
    first.close()
    assert first.jobs[0].state == "verifying"           # stopping isn't failing
    monkeypatch.setattr(module, "zlib", zlib)
    second = Engine(root)
    second.set_servers([LOGIN])
    j = finish(second, id)
    assert result(second, j) == {"Again.mkv": world.video}, j
    assert whole == [0] and 0 < read[0] < 100, (read, whole)          # 150 blocks in all
    second.close()


@pytest.mark.parametrize("missing", (False, True))
def test_damage_on_the_disk_is_found_when_reading(world, tmp_path, monkeypatch, missing):
    files = upload(world, tmp_path, name="film.mkv", rar=None)
    real = Engine.vouch

    def vouch(self, job, r, share):
        for w in job.files:
            w.start, w.sums = None, {}
            if w.source.size > 2_500_000:
                with (job.data / w.real_name).open("r+b") as f:
                    f.seek(1_000_000)
                    f.write(b"wrong")
        return real(self, job, r, share)
    monkeypatch.setattr(Engine, "vouch", vouch)
    data = post([world.main], files, missing=[("film.mkv", 25)] if missing else [])
    j = finish(world.engine, world.engine.add(data, "Disk", "manual"))
    assert j["state"] == "done" and result(world.engine, j) == {"film.mkv": world.video}, j


def test_check(world, tmp_path):
    files = upload(world, tmp_path)
    c = world.engine.check(post([world.main], files))
    assert c["state"] == "complete" and c["missing"] == 0 and c["parts"] > 30
    assert world.engine.check(post([world.main], files, missing=[("set.part1.rar", 1)]))["state"] == "repairable"
    with pytest.raises(nzbfile.BadNzb):
        world.engine.check(b"<html/>")


def test_spare_server(world, tmp_path):
    e = world.engine
    files, gone = upload(world, tmp_path, par2=None), [("set.part1.rar", 2), ("set.part2.rar", 1)]
    world.spare.asked.clear()
    e.set_servers([LOGIN, LOGIN | {"port": 25564, "connections": 2}])
    j = finish(e, e.add(post([world.main, world.spare], files, missing=gone), "Filled in", "manual"))
    assert j["state"] == "done" and sum(1 for w, _ in world.spare.asked if w == "BODY") == 2 and result(e, j) == {"film.mkv": world.video}
    data = post([world.main, world.spare], files, missing=gone, damaged=[("set.part3.rar", 1)])
    world.spare.asked.clear()
    j = finish(e, e.add(data, "Spare", "manual"))
    # the damaged part went to the spare too, and there it is the same upload, so it stays damaged there
    assert j["state"] == "failed" and "1 part is gone or damaged" in j["message"]
    assert sum(1 for w, _ in world.spare.asked if w == "BODY") in (1, 2, 3)       # it stops as soon as that is clear
    e.set_servers([LOGIN, LOGIN | {"port": 25999}])         # a spare that is switched off holds nothing up
    j = finish(e, e.add(data, "Spare 2", "manual"))
    assert j["state"] == "failed"
    e.set_servers([LOGIN])


def test_password(world, tmp_path):
    files = upload(world, tmp_path, rar=("-hpsesame", "-v900k"), par2=None)
    e = world.engine
    assert "needs a password" in finish(e, e.add(post([world.main], files), "Locked", "manual"))["message"]
    assert "is wrong" in finish(e, e.add(post([world.main], files), "Locked", "manual", "nope"))["message"]
    assert finish(e, e.add(post([world.main], files), "Locked {{sesame}}.nzb", "manual"))["result"] == "Manual downloads/Locked"
    assert finish(e, e.add(post([world.main], files, password="sesame"), "Locked", "manual"))["state"] == "done"


def test_other_archives(world, tmp_path):
    a, b, c = (tmp_path / x for x in "abc")
    for p in (a, b, c):
        p.mkdir()
    (a / "file.bin").write_bytes(world.video)
    subprocess.run(["7z", "a", "-bd", "-v900k", "x.7z", "file.bin"], cwd=a, check=True, capture_output=True)
    (a / "file.bin").unlink()
    (b / "file.bin").write_bytes(world.video)
    subprocess.run(["rar", "a", "-idq", "-m0", "in.rar", "file.bin"], cwd=b, check=True)
    subprocess.run(["7z", "a", "-tzip", "-bd", "out.zip", "in.rar"], cwd=b, check=True, capture_output=True)
    (b / "file.bin").unlink(), (b / "in.rar").unlink()
    # an archive that tries to point outside its folder
    (c / "evil").symlink_to("/etc")
    (c / "ok.txt").write_text("fine")
    subprocess.run(["rar", "a", "-idq", "-ol", "l.rar", "evil", "ok.txt"], cwd=c, check=True)
    (c / "evil").unlink(), (c / "ok.txt").unlink()
    e = world.engine
    for folder, want in ((a, {"file.bin": world.video}), (b, {"file.bin": world.video}), (c, {"ok.txt": b"fine"})):
        j = finish(e, e.add(post([world.main], sorted(folder.iterdir())), "Archive", "manual"))
        assert j["state"] == "done" and result(e, j) == want, j


def test_only_ssl(world):
    def why(**change):
        with pytest.raises((OSError, LoginRefused)) as x:
            Server(LOGIN | change, 0).connect()
        return Server.explain(x.value)
    Server(LOGIN, 0).connect().close()
    assert "doesn't offer SSL" in why(port=25565)
    assert "certificate is not valid" in why(host="127.0.0.1")
    assert "rejected" in why(password="wrong")
    assert "failed" in why(port=25998)


def test_parts_belong_together(world, tmp_path):
    """All parts of an archive are one archive, in the new and the old way of naming."""
    from server.usenet.engine import RAR_MAGIC
    for names in (["a.b.part01.rar", "a.b.part02.rar", "a.b.part10.rar"], ["x.S01.rar", "x.S01.r00", "x.S01.r01", "x.S01.s00"], ["one.rar"]):
        folder = tmp_path / names[0]
        folder.mkdir()
        for n in names:
            (folder / n).write_bytes(RAR_MAGIC + b"x" * 20)
        assert [(k, f.name, [p.name for p in ps]) for k, f, ps in world.engine.archives(folder)] == [("rar", names[0], names)]


def test_progress_while_unpacking(world, tmp_path, monkeypatch):
    from server.usenet import engine as module
    e, tools, folder = world.engine, tmp_path / "bin", tmp_path / "files"
    tools.mkdir()
    folder.mkdir()
    data = post([world.main], upload(world, folder))
    real = shutil.which("unrar")
    monkeypatch.setenv("PATH", f"{tools}:{os.environ['PATH']}")

    def unrar(script):
        (tools / "unrar").write_text(f"#!/bin/bash\n{script}\n")
        (tools / "unrar").chmod(0o755)
    # half of it, a pause, and then the rest
    unrar(f'printf x >> {tmp_path}/times; to="${{@: -1}}"; head -c 1500000 /dev/urandom > "$to/film.mkv"; sleep 3; exec {real} "$@"')
    id, seen = e.add(data, "Slow", "manual"), set()
    end = time.monotonic() + 20
    while (j := next(j for j in e.listing() if j["id"] == id))["state"] not in ("done", "failed") and time.monotonic() < end:
        if j["state"] == "unpacking":
            seen.add(j["stage"])
        time.sleep(.05)
    assert (tmp_path / "times").read_text() == "x", "each part of the archive was unpacked on its own"
    assert j["state"] == "done" and any(35 < x < 65 for x in seen), (j, seen)
    assert result(e, j) == {"film.mkv": world.video}
    # one that really hangs is stopped, and nothing stays running
    monkeypatch.setattr(module, "STUCK", 2)
    unrar("exec sleep 60")
    j = finish(e, e.add(data, "Hangs", "manual"))
    assert j["state"] == "failed" and "stood still" in j["message"]
    # and what comes after it goes on
    unrar(f'exec {real} "$@"')
    assert finish(e, e.add(data, "After", "manual"))["state"] == "done"


def test_restart_in_the_middle(world, tmp_path):
    folder = tmp_path / "files"
    folder.mkdir()
    data = post([world.main], upload(world, folder, rar=("-v400k",)))
    root = tmp_path / "root"
    root.mkdir()
    world.main.delay = .05
    first = Engine(root)
    first.limit = 1200
    first.set_servers([LOGIN | {"connections": 2}])
    id = first.add(data, "Again", "series")
    while first.listing()[0]["done"] < 900_000:
        time.sleep(.05)
    first.act(id, "pause")
    time.sleep(1)
    before = first.listing()[0]
    assert before["state"] == "paused" and before["done"] < before["size"]
    first.close()
    world.main.asked.clear()
    second = Engine(root)
    assert second.listing()[0]["done"] >= before["done"] * .9
    second.act(id, "resume")
    second.set_servers([LOGIN])
    j = finish(second, id)
    assert result(second, j) == {"film.mkv": world.video} and j["place"] == "TV Downloads"
    assert sum(1 for w, _ in world.main.asked if w == "BODY") < len(nzbfile.parse(data).files) * 4
    second.remove(id)
    assert second.listing() == [] and (root / j["result"] / "film.mkv").exists() and not (second.store / id).exists()
    second.close()
    world.main.delay = 0


def test_too_many_connections(world, tmp_path):
    busy = News(world.folder, 25566, most=3)
    data = post([busy], upload(world, tmp_path))
    e = world.engine
    e.set_servers([LOGIN | {"port": 25566, "connections": 12}])
    assert finish(e, e.add(data, "Busy", "manual"))["state"] == "done"
    e.set_servers([LOGIN])


def test_names():
    assert nzbfile.file_name('"../../etc/passwd" yEnc (1/1)') == "_.._etc_passwd"
    assert nzbfile.file_name("some.file.part01.rar (1/20)") == "some.file.part01.rar"
    assert nzbfile.safe_name("..") == "download" and len(nzbfile.safe_name("é" * 300).encode()) <= 200
    with pytest.raises(nzbfile.BadNzb):
        nzbfile.parse(b'<!DOCTYPE nzb [<!ENTITY a "b">]><nzb/>')


def test_left_behind(world, tmp_path, monkeypatch):
    """What belongs to no job goes after a day. Finished manual downloads never do."""
    (tmp_path / "up").mkdir()
    down, far = tmp_path / "down", tmp_path / "far"
    down.mkdir()
    far.mkdir()
    e = Engine(down, far)
    try:
        e.set_servers([LOGIN])
        data = post([world.main], upload(world, tmp_path / "up"))
        kept = [finish(e, e.add(data, name, place)) for name, place in (("Show.S01E01", "series"), ("Mine", "manual"))]
        for folder in (down / ".huisbios/0123456789ab", down / "TV Downloads/Lost", far / ".huisbios-incoming/ba9876543210", down / "Manual downloads/Other"):
            folder.mkdir(parents=True)
            (folder / "x").write_bytes(b"x" * 1000)
        (down / ".huisbios/0123456789ab/job.json").write_text("{")
        assert e.sweep() == []
        real = time.time
        monkeypatch.setattr(time, "time", lambda: real() + 2 * 86400)
        assert {x["name"] for x in e.sweep()} == {"0123456789ab", "Lost", "ba9876543210"}
        assert (far / kept[0]["result"]).is_dir() and (down / kept[1]["result"]).is_dir() and (down / "Manual downloads/Other/x").exists()
        assert all((down / ".huisbios" / j["id"]).is_dir() for j in kept)
    finally:
        e.close()

"""Which subtitles are in and beside a video. The two small videos were made with ffmpeg."""
import random
import shutil
import zlib
from pathlib import Path

import pytest

from server.series import align, lines, tracks

HERE = Path(__file__).parent / "subtitles"


def short(found):
    return [(t["language"], *(k for k in ("forced", "hi", "image") if t[k])) for t in found]


def el(id: str, *content: bytes, unknown=False) -> bytes:
    body = b"".join(content)
    return bytes.fromhex(id) + (b"\x01" + b"\xff" * 7 if unknown else (1 << 56 | len(body)).to_bytes(8)) + body


def entry(kind=0x11, codec=b"S_TEXT/UTF8", **kw):
    names = {"lang": "22b59c", "bcp": "22b59d", "name": "536e", "forced": "55aa"}
    return el("ae", el("83", bytes([kind])), el("86", codec), *(el(names[k], v) for k, v in kw.items()))


def mkv(tmp_path, *parts, **kw):
    p = tmp_path / "x.mkv"
    p.write_bytes(el("1a45dfa3", b"") + el("18538067", *parts, **kw))
    return p


def test_real_files():
    # the same as ffprobe says; the chapters of the mp4 are a text track too, and don't count
    assert short(tracks.built_in(HERE / "normal.mkv")) == [("en",), ("en", "hi"), ("nl",), ("nl", "forced")]
    assert short(tracks.built_in(HERE / "chapters.mp4")) == [("nl",), ("en",)]


def test_languages_and_kinds(tmp_path):
    p = mkv(tmp_path, el("1654ae6b", el("bf", b"abcd"), entry(kind=1), entry(kind=2, lang=b"dut"), entry(), entry(lang=b"und"), entry(lang=b"und", name=b"Nederlands (Forced)"),
                         entry(lang=b"por", bcp=b"pt-BR"), entry(codec=b"S_HDMV/PGS", lang=b"dut\0")), unknown=True)
    assert short(tracks.built_in(p)) == [("en",), ("",), ("nl", "forced"), ("pt-BR",), ("nl", "image")]


def test_list_behind_the_film(tmp_path):
    film, head = el("1f43b675", b"\xff" * 5000), lambda at: el("114d9b74", el("bf", b"\x01\x02\x03\x04"), el("4dbb", el("53ab", bytes.fromhex("1654ae6b")), el("53ac", at.to_bytes(8))))
    at = len(head(0)) + len(film)
    assert short(tracks.built_in(mkv(tmp_path, head(at), film, el("1654ae6b", entry(lang=b"dut"))))) == [("nl",)]
    assert tracks.built_in(mkv(tmp_path, film)) is None


def test_broken_is_not_the_same_as_none(tmp_path):
    whole = (HERE / "normal.mkv").read_bytes()
    dice = random.Random(1)
    for name, data in (("a.mkv", whole), ("a.mp4", (HERE / "chapters.mp4").read_bytes())):
        p = tmp_path / name
        for _ in range(400):        # whatever is in it, it answers
            b = bytearray(data)
            for _ in range(5):
                b[dice.randrange(len(b))] = dice.randrange(256)
            p.write_bytes(b[:dice.randrange(len(b))])
            assert tracks.built_in(p) is None or isinstance(tracks.built_in(p), list)
        p.write_bytes(b"x" * 1000)
        assert tracks.built_in(p) is None
    assert tracks.built_in(tmp_path / "gone.mkv") is None and tracks.built_in(tmp_path / "x.avi") is None
    assert tracks.built_in(mkv(tmp_path, el("1654ae6b", entry(kind=1)))) == []


@pytest.mark.parametrize("name, says", [("nl.srt", ("nl",)), ("dut.srt", ("nl",)), ("Dutch.srt", ("nl",)), ("nl.forced.srt", ("nl", "forced")), ("en.hi.srt", ("en", "hi")), ("en.sdh.ass", ("en", "hi")), ("hi.srt", ("hi",)),
                                        ("pt-br.srt", ("pt-BR",)), ("srt", ("",)), ("1.srt", ("",)), ("track3.eng.srt", ("en",)), ("nl.sup", ("nl", "image"))])
def test_separate(tmp_path, name, says):
    video = tmp_path / "Bad Kiwi - S01E01 - One.mkv"
    shutil.copy(HERE / "normal.mkv", video)
    (tmp_path / f"Bad Kiwi - S01E01 - One.{name}").write_text("x")
    (tmp_path / "Bad Kiwi - S01E02 - Two.nl.srt").write_text("x")
    assert short(tracks.separate(video)) == [says] and len(tracks.look(video)["built_in"]) == 4


def test_two_files_that_are_one(tmp_path):
    for x in ("mkv", "nl.idx", "nl.sub"):
        (tmp_path / f"a.{x}").write_text("x")
    assert short(tracks.separate(tmp_path / "a.mkv")) == [("nl", "image")]


# ---- the timing
def srt(path, found, said=lambda i: "hello"):
    clock = lambda t: f"{int(t // 3600):02}:{int(t // 60 % 60):02}:{int(t % 60):02},{int(t % 1 * 1000):03}"
    path.write_text("".join(f"{i}\n{clock(a)} --> {clock(b)}\n{said(i)}\n\n" for i, (a, b) in enumerate(found, 1)))


@pytest.mark.parametrize("seed", range(3))
@pytest.mark.parametrize("loose", [1, 2])
def test_broken_timing_is_repaired(seed, loose):
    english, dutch = align.invented(seed, 45, loose)
    *rows, other = align.trial(dutch, english)
    assert [r["damage"] for r in rows] == [*align.DAMAGE][:len(rows)] and len(rows) == 7
    for r in rows:
        assert r["sure"] and r["after"] < .1 and r["worst"] < .2 and r["good"] >= 98, r
    assert not other["sure"]


@pytest.mark.parametrize("seed", range(4))
def test_another_episode_is_left_alone(seed):
    assert not align.align(align.invented(seed + 50)[1], align.invented(seed)[0]).sure
    assert align.align([(1, 2)] * 5, align.invented(seed)[0]) is None


def test_lines_of_files(tmp_path):
    srt(tmp_path / "a.srt", [(1.5, 2.25), (3661, 3662)])
    (tmp_path / "a.vtt").write_text("WEBVTT\n\n00:01.500 --> 00:02.250 line:0\nhi\n")
    (tmp_path / "a.ass").write_text("[Events]\nDialogue: 0,0:00:01.50,0:00:02.25,Default,,0,0,0,,Hi, you\n")
    assert lines.of_file(tmp_path / "a.srt") == [(1.5, 2.25, "hello"), (3661, 3662, "hello")]
    assert lines.of_file(tmp_path / "a.vtt") == [(1.5, 2.25, "hi")] and lines.of_file(tmp_path / "a.ass") == [(1.5, 2.25, "Hi, you")]
    (tmp_path / "b.srt").write_bytes("1\r\n00:00:01,500 --> 00:00:02,250\r\nEén\r\ntwee\r\n\r\n2\r\n00:00:03,000 --> 00:00:04,000\r\ndrie".encode("cp1252"))
    assert lines.of_file(tmp_path / "b.srt") == [(1.5, 2.25, "Eén\ntwee"), (3, 4, "drie")]


def test_lines_of_a_video(tmp_path):
    assert lines.of_video(HERE / "normal.mkv", {2, 4}) == {2: [(.1, .9, "Hallo")], 4: [(.1, .9, "Hallo")]}
    video = tmp_path / "a.mkv"
    shutil.copy(HERE / "normal.mkv", video)
    # the full subtitles, and not the forced one or the one for the hard of hearing
    assert lines.pair(video) == [("built in", [(.1, .9, "Hallo")])] * 2
    (tmp_path / "b.mp4").write_bytes((HERE / "chapters.mp4").read_bytes())
    srt(tmp_path / "b.nl.srt", [(1, 2)])
    assert lines.pair(tmp_path / "b.mp4") == [("built in", [(.1, .9, "Hallo")])] * 2


def test_packed_lines(tmp_path):
    packed = lambda *how: el("6d80", el("6240", el("5034", *how)))
    group = lambda n, data: el("a0", el("a1", bytes([0x80 | n]) + (500).to_bytes(2) + b"\0" + data), el("9b", (1000).to_bytes(2)))
    track = lambda n, *more: el("ae", el("d7", bytes([n])), el("83", b"\x11"), el("86", b"S_TEXT/UTF8"), *more)
    p = mkv(tmp_path, el("1654ae6b", track(1, packed()), track(2, packed(el("4254", b"\3"), el("4255", b"Ha"))), track(3)),
            el("1f43b675", el("e7", (2000).to_bytes(2)), group(1, zlib.compress(b"Hallo")), group(2, b"llo"), group(3, b"x" * 40)))
    assert lines.of_video(p, {1, 2, 3}) == {1: [(2.5, 3.5, "Hallo")], 2: [(2.5, 3.5, "Hallo")], 3: [(2.5, 3.5, "x" * 40)]}


def words(i):
    return " ".join(f"w{random.Random(i * 7 + k).randrange(900)}" for k in range(6))


def test_a_subtitle_from_elsewhere():
    """Someone else's Dutch lines for the same episode: other speed, a piece missing, own timing, and only partly the same words."""
    english, dutch = align.invented(3)
    dice = random.Random(9)
    known = [(a, b, words(i)) for i, (a, b) in enumerate(dutch)]
    moved = align.DAMAGE["cut"]([(a * align.PAL / align.FILM + 6, b * align.PAL / align.FILM + 6) for a, b in dutch])
    theirs = [(x[0] + (n := dice.gauss(0, .1)), x[1] + n, words(i if dice.random() < .4 else i + 5000)) for i, x in enumerate(moved) if x]
    r = align.outside(theirs, english, known)
    assert r["sure"] and r["compared"] > 100 and r["before"] > 10 and r["after"] < .2 and r["good"] >= 95, r
    # nothing to compare with, and another episode
    assert "good" not in align.outside([(a, b, words(i + 5000)) for i, (a, b, _) in enumerate(theirs)], english, known)
    other = align.outside([(a, b, words(i + 9000)) for i, (a, b) in enumerate(align.invented(77)[1])], english, known)
    assert not other["sure"] and other["compared"] < align.ENOUGH


def test_index_of_the_lines(tmp_path):
    """With an index only the lines are read, and it gives the same as going through all of it."""
    n = lambda x: x.to_bytes(4)
    line = lambda track, at, text: el("a0", el("a1", bytes([0x80 | track]) + at.to_bytes(2) + b"\0" + text), el("9b", n(900)))
    entries = el("1654ae6b", *(el("ae", el("d7", bytes([i])), el("83", b"\x11"), el("86", b"S_TEXT/UTF8")) for i in (1, 2)))
    clusters, cues, at = [], [], 0
    for c in range(30):
        head, film = el("e7", n(c * 10_000)), el("a3", b"\x83\0\0\0" + b"x" * 9000)
        parts = [head, film, line(1, 500, b"one %d" % c), film, line(2, 1500, b"two %d" % c)]
        starts = [sum(map(len, parts[:i])) for i in (2, 4)]
        clusters.append(el("1f43b675", *parts))
        cues.append((c, at, starts))
        at += len(clusters[-1])
    info = el("1549a966", el("2ad7b1", n(1_000_000)))

    def make(place=True, tracks_=(1, 2)):
        seek = lambda where: el("114d9b74", el("4dbb", el("53ab", bytes.fromhex("1c53bb6b")), el("53ac", n(where))))
        first = len(seek(0)) + len(info) + len(entries)
        index = el("1c53bb6b", *(el("bb", el("b3", n(c * 10_000)), *(el("b7", el("f7", bytes([t])), el("f1", n(first + a)), *([el("f0", n(starts[t - 1]))] if place else [])) for t in tracks_)) for c, a, starts in cues))
        return mkv(tmp_path, seek(first + at), info, entries, *clusters, index)
    good = {1: [(c * 10 + .5, c * 10 + 1.4, f"one {c}") for c in range(30)], 2: [(c * 10 + 1.5, c * 10 + 2.4, f"two {c}") for c in range(30)]}
    parts = []
    assert lines.of_video(make(), {1, 2}, parts.append) == good and not parts
    # an index of only the clusters, or of only one of the two
    assert lines.of_video(make(place=False), {1, 2}, parts.append) == good and len(parts) == 30 and 0 < parts[0] < parts[-1] < 1
    p = make(tracks_=(2,))
    assert lines.of_video(p, {1, 2}) == good and lines.of_video(p, {1, 2}, quick=True) == {1: [], 2: good[2]}
    parts.clear()
    assert lines.for_timing(p, 20, going=parts.append) == ("en", [x for x in good[2]]) and not parts


def test_stops_reading(tmp_path):
    p = mkv(tmp_path, el("1654ae6b", el("ae", el("d7", b"\1"), el("83", b"\x11"), el("86", b"S_TEXT/UTF8"))), el("1f43b675", el("e7", b"\0")))

    def stop(part):
        raise lines.TooLong
    with pytest.raises(lines.TooLong):
        lines.for_timing(p, going=stop)

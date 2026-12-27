"""Which subtitles are in and beside a video. The two small videos were made with ffmpeg."""
import random
import shutil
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
def srt(path, found):
    clock = lambda t: f"{int(t // 3600):02}:{int(t // 60 % 60):02}:{int(t % 60):02},{int(t % 1 * 1000):03}"
    path.write_text("".join(f"{i}\n{clock(a)} --> {clock(b)}\nhello\n\n" for i, (a, b) in enumerate(found, 1)))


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
    assert lines.of_file(tmp_path / "a.srt") == [(1.5, 2.25), (3661, 3662)]
    assert lines.of_file(tmp_path / "a.vtt") == lines.of_file(tmp_path / "a.ass") == [(1.5, 2.25)]


def test_lines_of_a_video(tmp_path):
    assert lines.of_video(HERE / "normal.mkv", {2, 4}) == {2: [(.1, .9)], 4: [(.1, .9)]}
    video = tmp_path / "a.mkv"
    shutil.copy(HERE / "normal.mkv", video)
    # the full subtitles, and not the forced one or the one for the hard of hearing
    assert lines.pair(video) == [("built in", [(.1, .9)])] * 2
    (tmp_path / "b.mp4").write_bytes((HERE / "chapters.mp4").read_bytes())
    srt(tmp_path / "b.nl.srt", [(1, 2)])
    assert lines.pair(tmp_path / "b.mp4") == [("b.nl.srt", [(1, 2)]), ("", [])]

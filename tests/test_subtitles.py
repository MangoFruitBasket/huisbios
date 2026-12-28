"""Which subtitles are in and beside a video. The two small videos were made with ffmpeg."""
import random
import shutil
import zlib
from pathlib import Path

import pytest

from server.series import align, lines, match, tracks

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
    english = [(a, b, words(i + 20000)) for i, (a, b) in enumerate(english)]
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
    assert lines.for_timing(p, 20, going=parts.append) == ("en", [x for x in good[2]], "") and not parts


def test_stops_reading(tmp_path):
    p = mkv(tmp_path, el("1654ae6b", el("ae", el("d7", b"\1"), el("83", b"\x11"), el("86", b"S_TEXT/UTF8"))), el("1f43b675", el("e7", b"\0")))

    def stop(part):
        raise lines.TooLong
    with pytest.raises(lines.TooLong):
        lines.for_timing(p, going=stop)


# ---- the second step: each line its own place
SAYS = ["the dog is in the house;de hond is in het huis", "where is my mother?;waar is mijn moeder?", "give me the money;geef me het geld", "we have two minutes;we hebben twee minuten", "tomorrow is a good day;morgen is een goede dag",
        "he killed the doctor;hij heeft de dokter vermoord", "what is your name?;wat is je naam?", "I hear nothing;ik hoor niets", "she knows the truth;ze kent de waarheid", "call the police;bel de politie", "that was my idea;dat was mijn idee", "wait for your brother;wacht op je broer"]


def spoken(seed):
    """Lines with words that belong together. Dutch by someone else, so with other moments."""
    dice, t, en, nl = random.Random(seed), 20.0, [], []
    for i in range(500):
        a, b = dice.choice(SAYS).split(";")
        t += dice.choice((.1, .1, .4, 1, 6))
        long = dice.uniform(1, 3.5)
        en.append((t, t + long, f"{a} {'Miller' if i % 9 == 0 else ''}"))
        nl.append((t + dice.gauss(0, .12), t + long + .2, f"{b} {'Miller' if i % 9 == 0 else ''}"))
        t += long
    return en, nl


@pytest.mark.parametrize("seed", range(3))
def test_lines_that_are_off_here_and_there(seed):
    en, nl = spoken(seed)
    dice, bad, i = random.Random(seed), [], 0
    while i < len(nl):
        n, by = dice.choice((1, 2, 4)), dice.choice((-1, 1)) * dice.uniform(1, 3) if dice.random() < .1 else 0
        bad += [(a + 5 + by, b + 5 + by, x) for a, b, x in nl[i:i + n]]
        i += n
    wrong = lambda now: sum(abs(x[0] - y[0]) > .7 for x, y in zip(now, nl))
    fit, placed = align.repair(bad, en)
    assert fit.sure and placed.fits and wrong(fit.apply([x[:2] for x in bad])) > 30 and wrong(placed.times) <= 10 and placed.own > 20 and placed.sure > .85
    # what is right stays as it is, also when the words say nothing
    for said in (nl, [(a, b, "x" * len(x)) for a, b, x in nl]):
        _, placed = align.repair(said, en)
        assert placed.fits and wrong(placed.times) <= 5


def test_half_of_it_belongs_to_something_else():
    en, nl = spoken(1)
    other = nl[:250] + [(a, b, x) for (a, b, _), (_, _, x) in zip(nl[250:], nl[330:] + nl[250:330])]
    assert align.repair(nl, en)[1].weakest - align.repair(other, en)[1].weakest > .3


def test_the_answer_waits_until_it_is_said():
    en, nl = spoken(2)
    k = next(k for k in range(50, 400) if en[k][0] - en[k - 1][1] > 5 and en[k + 1][0] - en[k][0] > 2 and en[k + 2][0] - en[k + 1][1] > .3)
    both = [*nl[:k], (nl[k][0], nl[k + 1][1], f"- {nl[k][2].strip()}.\n- {nl[k + 1][2].strip().capitalize()}."), *nl[k + 2:]]
    _, placed = align.repair(both, en)
    said = [x for x in placed.lines if both[k][0] - .5 < x[0] < both[k][1]]
    assert placed.split == 1 and [x[2] for x in said] == [nl[k][2].strip() + ".", nl[k + 1][2].strip().capitalize() + "."]
    assert abs(said[1][0] - en[k + 1][0]) < .1 and said[0][1] <= said[1][0]


def test_sentences():
    from server.series.match import _sentences
    assert _sentences("Kreeg je haar terug?\n-Nee.") == ["Kreeg je haar terug?", "-Nee."]
    assert _sentences("Dit is Mr. Bean. Ja...\nen dan") == ["Dit is Mr. Bean.", "Ja...\nen dan"]
    assert _sentences("<i>Eén. Twee.</i>") == ["<i>Eén. Twee.</i>"] and _sentences("'Ga.' Nu 20.00 uur") == ["'Ga.'", "Nu 20.00 uur"]


def test_a_moved_line_makes_room():
    from server.series import match
    said = [(1.0, 3.0, "a"), (6.0, 8.0, "b"), (8.0, 9.0, "c")]
    assert match._apart(said, [(1.0, 3.0), (2.0, 4.0), (8.0, 9.0)]) == [(1.0, 1.96), (2.0, 4.0), (8.0, 9.0)]
    assert match.place([(1, 2, "a")], []).lines == [(1, 2, "a")]


def test_two_speakers_in_one_line_of_the_other():
    """From when a sentence is said can be certain while its exact line isn't: here the answer shares a line with another."""
    from server.series import match
    en, nl = spoken(4)
    k = next(k for k in range(50, 400) if en[k][0] - en[k - 1][1] > 5)
    t = en[k][0]
    en[k:k + 3] = [(t, t + 2, "out of what? Pride?"), (t + 2.1, t + 5, "- Snobbery?\n- No. The person"), (t + 5.1, t + 6, "that she becomes.")]
    nl[k:k + 3] = [(t, t + 6, "Trots? Snobisme?\n-Nee, de persoon die ze dan wordt.")]
    after = [x for x in en[k + 3:] if x[0] > t + 7]
    en[k + 3:], nl[k + 1:] = after, [x for x in nl[k + 1:] if x[0] > t + 7]
    made = match.place(nl, en).made[k]
    assert made[-1][2].startswith("Nee") and t + 2 <= made[-1][0] <= t + 5.2
    assert match._from({3: .5, 4: .46, 9: .04}, [(j, j + 1, "") for j in range(10)]) == 3 and match._from({3: .5}, [(j, j + 1, "") for j in range(10)]) is None


@pytest.mark.parametrize("end, until, place, says", [
    (4.2, 20, 4, (4, 4.84)),            # the old end says nothing when there is room behind it
    (5, 5, 4.5, (4.16, 5)),             # little room: a bit sooner than it is said
    (5, 5, 4.9, None),                  # but not when that is much sooner
    (3, 20, 1.2, None)])                # and the first part has to be readable too
def test_a_split_line_can_be_read(end, until, place, says):
    from server.series.match import _parted
    pieces = ["Geef me nog dertig minuten, alsjeblieft." * (2 if place == 1.2 else 1), "Bedankt."]
    made = _parted(0, end, "\n-".join(pieces).replace("-Bedankt", "Bedankt"), pieces, [0, place], until)
    assert len(made) == 1 if says is None else made[1][:2] == pytest.approx(says) and made[0][1] == pytest.approx(says[0] - .04)


def test_no_line_goes_past_a_long_silence():
    """An answer that the other one doesn't have isn't looked for minutes later, and nothing waits on screen for it."""
    en, nl = spoken(4)
    late = lambda rows: [(a + (120 if i >= 250 else 0), b + (120 if i >= 250 else 0), x) for i, (a, b, x) in enumerate(rows)]
    en, nl = late(en), late(nl)
    a, b, x = nl[249]
    nl[249] = a, b, x.strip() + ". Rennen."
    placed = match.place(nl, en)
    assert placed.most < 7 and max(b - a for a, b, _ in placed.lines) < 8 and max(b for _, b, _ in placed.made[249]) < en[249][1] + 7


def test_pictures(tmp_path):
    """Pictures have no words, but do tell when there is speech. They are packed, and an empty one ends what was there."""
    n = lambda x: x.to_bytes(4)
    pgs = lambda some, state=0x80: zlib.compress(b"\x16\0\x0b" + bytes([7, 128, 4, 56, 16, 0, 0, state, 0, 0, some]) + bytes(3000))
    block = lambda at, data: el("a3", b"\x81" + at.to_bytes(2) + b"\0" + data)
    entries = el("1654ae6b", el("ae", el("d7", b"\1"), el("83", b"\x11"), el("86", b"S_HDMV/PGS"), el("6d80", el("6240", el("5034")))))
    clusters, places, at = [], [], 0
    for c in range(25):
        parts = [el("e7", n(c * 10_000)), block(500, pgs(1)), block(900, pgs(1, 0x40)), block(2000, pgs(0, 0)), block(4000, pgs(1)), block(6000, pgs(0, 0))]
        places += [(c, at, sum(map(len, parts[:i]))) for i in range(1, 6)]
        clusters.append(el("1f43b675", *parts))
        at += len(clusters[-1])
    seek = lambda where: el("114d9b74", el("4dbb", el("53ab", bytes.fromhex("1c53bb6b")), el("53ac", n(where))))
    first = len(seek(0)) + len(entries)
    index = el("1c53bb6b", *(el("bb", el("b3", n(c * 10_000)), el("b7", el("f7", b"\1"), el("f1", n(first + a)), el("f0", n(i)))) for c, a, i in places))
    p = mkv(tmp_path, seek(first + at), entries, *clusters, index)
    want = [x for c in range(25) for x in ((c * 10 + .5, c * 10 + 2.0, ""), (c * 10 + 4.0, c * 10 + 6.0, ""))]
    assert lines.of_pictures(p, {1}) == {1: want} and lines.witnesses(p) == [("en", want)] and lines.for_timing(p) == ("", [], "")


def test_what_others_are_timed_with_is_checked():
    english, dutch = align.invented(5)
    said = [(a + 17, b + 17, "words") for a, b in english]
    said = sorted([*said, *((a + 18, a + 19, "(DOOR SLAMS)") for a, _ in english[::9])])
    (good, moved, score), = align.check(said, [("nl", [(*x, "") for x in dutch])])
    assert score > .5 and abs(moved - 17) < .2 and max(abs(a[0] - b[0]) for a, b in zip([x for x in good if x[2] == "words"], english)) < .2
    assert not align.check(said, [("nl", [(*x, "") for x in align.invented(77)[1]])])[0][0]

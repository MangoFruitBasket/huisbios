"""Gives a subtitle the timing of another one for the same video, also when the languages differ.

Two people who time the same speech start most lines at nearly the same moment. So for every line the
difference with all lines nearby in the other subtitle is counted: the right shift comes up again and again,
all others only by chance. That is done for each speed that exists in practice, and per part of the
video, because one version can have a piece that the other doesn't have.

Nothing here writes a file.
"""
from __future__ import annotations

import bisect
import random
import re
from collections import Counter
from dataclasses import dataclass
from statistics import median

from . import match

Lines = list[tuple[float, float]]           # start and end in seconds

FILM, PAL, WHOLE = 24000 / 1001, 25.0, 24.0
SPEEDS = sorted({a / b for a in (FILM, PAL, WHOLE) for b in (FILM, PAL, WHOLE)}, key=lambda x: abs(x - 1))
FAR = 120                   # seconds that a subtitle can be off
NEAR = .4                   # what still counts as the same moment
PART, STEP = 50, 25         # lines that are looked at together
SWITCH = 6                  # another shift halfway has to explain this many lines better
AROUND = 15                 # lines on both sides of a jump that can belong to the other side
ENOUGH = 20                 # lines with the same words, to say something about the result
SURE = .3                   # below this the two don't belong together


@dataclass
class Fit:
    speed: float
    parts: list[tuple[int, float]]      # from this line on, this shift
    score: float                        # 0 is chance, 1 is every line at exactly the same moment
    weakest: float                      # the same for the worst quarter

    @property
    def sure(self) -> bool:
        return self.score >= SURE and self.weakest >= SURE / 2

    def apply(self, lines: Lines) -> Lines:
        out = []
        for i, (a, b) in enumerate(lines):
            shift = next(s for n, s in reversed(self.parts) if n <= i)
            out.append((a * self.speed + shift, b * self.speed + shift))
        return out


def _gap(times: list[float], t: float) -> float:
    """How far it is to the nearest of these, with its sign."""
    i = bisect.bisect(times, t)
    return min((x - t for x in times[max(0, i - 1):i + 1]), key=abs, default=9e9)


def _worth(gap: float) -> float:
    return max(0.0, 1 - (gap / NEAR) ** 2)


def _peaks(starts: list[float], good: list[float], most: int) -> list[tuple[int, float]]:
    votes = Counter()
    for s in starts:
        for r in good[bisect.bisect(good, s - FAR):bisect.bisect(good, s + FAR)]:
            votes[round((r - s) * 10)] += 1
    wide = {k: votes[k - 1] + votes[k] + votes[k + 1] for k in votes}
    out = []
    for k, n in sorted(wide.items(), key=lambda x: -x[1]):
        if all(abs(k - o) > 2 for _, o in out):
            out.append((n, k))
            if len(out) == most:
                break
    return [(n, k / 10) for n, k in out]


def _path(starts: list[float], good: list[float], shifts: list[float]) -> tuple[float, list[int]]:
    """The best shift for each line, where changing costs something."""
    best, back = [0.0] * len(shifts), []
    for s in starts:
        top = max(range(len(shifts)), key=best.__getitem__)
        from_ = [i if best[i] >= best[top] - SWITCH else top for i in range(len(shifts))]
        best = [max(best[i], best[top] - SWITCH) + _worth(_gap(good, s + x)) for i, x in enumerate(shifts)]
        back.append(from_)
    at = max(range(len(shifts)), key=best.__getitem__)
    total, path = best[at], []
    for from_ in reversed(back):
        path.append(at)
        at = from_[at]
    return total, path[::-1]


def align(lines: Lines, good: Lines) -> Fit | None:
    """How to change the first so that it runs along with the second. Nothing when there is too little to compare."""
    if len(lines) < 20 or len(good) < 20:
        return None
    theirs = sorted(a for a, _ in good)
    found = []
    for speed in SPEEDS:
        starts = [a * speed for a, _ in lines]
        groups = [starts[i:i + PART] for i in range(0, max(1, len(starts) - PART + STEP), STEP)]
        peaks = [_peaks(g, theirs, 3) for g in groups]
        found.append((sum(p[0][0] for p in peaks if p), speed, starts, sorted({x for p in peaks for _, x in p} | {x for _, x in _peaks(starts, theirs, 5)})))
    found.sort(key=lambda x: -x[0])
    # the speeds that differ only a little look the same in one part, so those are worked out in full
    options = [(*_path(starts, theirs, shifts), speed, starts, shifts) for _, speed, starts, shifts in found[:4] if shifts]
    if not options:
        return None
    _, path, speed, starts, shifts = max(options, key=lambda x: x[0])
    parts = []
    for i, at in enumerate(path):
        if not i or at != path[i - 1]:
            parts.append((i, shifts[at]))
    exact = []
    for (i, shift), (end, _) in zip(parts, [*parts[1:], (len(starts), 0)]):
        for _ in range(3):
            near = [g for s in starts[i:end] if abs(g := _gap(theirs, s + shift)) < NEAR]
            shift += median(near) if near else 0
        exact.append((i, shift))
    fit = Fit(speed, exact, 0, 0)
    moved = [a for a, _ in fit.apply(lines)]

    def score(some: list[float]) -> float:
        value = lambda by: sum(_worth(_gap(theirs, s + by)) for s in some) / len(some)
        chance = sum(value(x) for x in (-17.3, -11.9, -7.1, 6.7, 12.7, 18.1)) / 6
        return max(0.0, (value(0) - chance) / (1 - chance))
    quarter = max(5, -(-len(moved) // 4))
    fit.score, fit.weakest = score(moved), min(score(moved[i:i + quarter]) for i in range(0, len(moved), quarter) if len(moved) - i >= 5)
    return fit


# ---- the test: break a good subtitle on purpose, repair it, and measure what is left
def _length(lines: Lines) -> float:
    return max(b for _, b in lines)


def _insert(lines: Lines, *pieces: tuple[float, float]) -> Lines:
    """Pieces of so many seconds at these parts of the video. Less than nothing is something cut out, with its lines."""
    whole, out = _length(lines), []
    for a, b in lines:
        if any(n < 0 and whole * at <= a < whole * at - n for at, n in pieces):
            out.append(None)
            continue
        by = sum(n for at, n in pieces if a >= whole * at)
        out.append((a + by, b + by))
    return out


DAMAGE = {
    "none": lambda x: list(x),
    "late": lambda x: [(a + 3.7, b + 3.7) for a, b in x],
    "far": lambda x: [(a - 48.2, b - 48.2) for a, b in x],
    "speed": lambda x: [(a * FILM / PAL, b * FILM / PAL) for a, b in x],
    "both": lambda x: [(a * PAL / FILM + 12.4, b * PAL / FILM + 12.4) for a, b in x],
    "cut": lambda x: _insert(x, (.45, -25)),
    "breaks": lambda x: _insert(x, (.2, 30), (.5, 45), (.8, 30)),
}


def trial(lines: Lines, good: Lines) -> list[dict]:
    """Per kind of damage: how far lines were off, and how far they are after the repair."""
    out = []
    for name, damage in DAMAGE.items():
        broken = damage(lines)
        kept = [(was, now) for was, now in zip(lines, broken) if now]
        fit = align([now for _, now in kept], good)
        fixed = fit.apply([now for _, now in kept]) if fit else [now for _, now in kept]
        off = lambda after: sorted(abs(x[0] - was[0]) for (was, _), x in zip(kept, after))
        before, after = off([now for _, now in kept]), off(fixed)
        out.append({"damage": name, "sure": bool(fit and fit.sure), "score": round(fit.score, 2) if fit else 0, "before": round(median(before), 2), "after": round(median(after), 2),
                    "worst": round(after[int(len(after) * .95)], 2), "good": round(100 * sum(x <= .5 for x in after) / len(after))})
    # and one that doesn't belong here: the same lines from back to front. The right answer is to leave it alone
    end = _length(lines)
    fit = align(sorted((end - b, end - a) for a, b in lines), good)
    out.append({"damage": "other", "sure": bool(fit and fit.sure), "score": round(fit.score, 2) if fit else 0})
    return out


def repair(said: match.Said, good: match.Said, dutch: bool = True) -> tuple[Fit | None, match.Placed | None]:
    """First the shift for whole stretches, then each line by itself. Without the second there is no timing to trust."""
    fit = align([x[:2] for x in said], [x[:2] for x in good])
    if not fit or not fit.sure:
        return fit, None
    if not any(x[2].strip() for x in good):         # pictures
        return fit, match.shifted([(*t, x[2]) for t, x in zip(fit.apply([x[:2] for x in said]), said)], fit.score)
    # where one shift changes into the next is only known roughly
    also = {}
    for (_, before), (i, after) in zip(fit.parts, fit.parts[1:]):
        also |= {k: after - before for k in range(max(0, i - AROUND), i)} | {k: before - after for k in range(i, min(len(said), i + AROUND))}
    placed = match.place([(*t, x[2]) for t, x in zip(fit.apply([x[:2] for x in said]), said)], good, dutch, also)
    return fit, placed


def check(said: match.Said, seen: list[tuple[str, match.Said]]) -> tuple[match.Said, float, str] | None:
    """A subtitle that others are going to be timed with, compared with what is in the video itself. Gives it with the right
    times, how far it was off and what it was compared with. Nothing when it fits none of them."""
    spoken = [x[:2] for x in said if re.search(r"\w", match._said(x[2]))]     # a sound is described by only one of them
    best = None
    for language, good in seen:
        fit = align(spoken, [x[:2] for x in good])
        if fit and fit.sure and (not best or fit.score > best[0].score):
            best = fit, language
    if not best:
        return None
    fit, language = best
    # the shifts count from a line on, and here there are more lines
    starts = [spoken[i][0] for i, _ in fit.parts]
    by = lambda t: next((s for a, (_, s) in reversed([*zip(starts, fit.parts)]) if a <= t), fit.parts[0][1])
    out = [(a * fit.speed + by(a), b * fit.speed + by(a), x) for a, b, x in said]
    return out, max(abs(x[0] - y[0]) for x, y in zip(out, said)), language


def _words(text: str) -> frozenset[str]:
    text = re.sub(r"<[^>]*>|\{[^}]*\}|\\[Nnh]|\[[^]]*\]", " ", text)
    return frozenset(re.findall(r"\w+", text.lower()))


def same_lines(mine, known) -> list[tuple[int, int]]:
    """Lines of two subtitles in one language that say the same, found by their words only and never by their time."""
    a, b = [_words(x[2]) for x in mine], [_words(x[2]) for x in known]
    where: dict[str, list[int]] = {}
    for j, words in enumerate(b):
        for w in words:
            where.setdefault(w, []).append(j)

    def best(words: frozenset, others: list[frozenset], place: dict[str, list[int]]) -> int | None:
        near = Counter(j for w in words for j in place.get(w, []))
        like = sorted(((n / len(words | others[j]), j) for j, n in near.items()), reverse=True)[:2]
        # said twice in one episode proves nothing
        return like[0][1] if like and like[0][0] >= .6 and (len(like) < 2 or like[1][0] < like[0][0] - .15) else None
    back: dict[str, list[int]] = {}
    for i, words in enumerate(a):
        for w in words:
            back.setdefault(w, []).append(i)
    return [(i, j) for i, words in enumerate(a) if len(words) >= 3 and (j := best(words, b, where)) is not None and best(b[j], a, back) == i]


def outside(mine, good, known) -> dict:
    """A subtitle from elsewhere, repaired, and compared with one in the same language that is known to be right."""
    times = [x[:2] for x in mine]
    fit, placed = repair(mine, good)
    fixed = placed.times if placed else fit.apply(times) if fit else times
    pairs = same_lines(mine, known)
    off = lambda now: sorted(abs(now[i][0] - known[j][0]) for i, j in pairs)
    before, after = off(times), off(fixed)
    return {"sure": bool(placed and placed.fits), "score": round(fit.score, 2) if fit else 0, "certain": round(placed.sure, 2) if placed else 0, "own": placed.own + placed.along if placed else 0, "speed": round(fit.speed, 4) if fit else 1, "parts": [[round(times[i][0]), round(s, 2)] for i, s in fit.parts] if fit else [],
            "compared": len(pairs), **({"before": round(median(before), 2), "after": round(median(after), 2), "good": round(100 * sum(x <= .5 for x in after) / len(after))} if len(pairs) >= ENOUGH else {})}


def invented(seed: int, minutes: float = 45, loose: float = 1) -> tuple[Lines, Lines]:
    """English lines and a Dutch translation by someone else: other moments, joined, split and left out. For tests."""
    dice = random.Random(seed)
    t, english = 20.0, []
    while t < minutes * 60:
        for _ in range(dice.randint(1, 14)):            # a conversation
            long = min(6, max(.7, dice.lognormvariate(.75, .45)))
            english.append((t, t + long))
            t += long + dice.choice((.08, .08, .3, .8, 1.5)) * dice.uniform(.8, 1.3)
        t += dice.expovariate(1 / 9)
    dutch, i = [], 0
    while i < len(english):
        a, b = english[i]
        luck = dice.random()
        if luck < .1 * loose:
            i += 1
            continue
        if luck < .25 * loose and i + 1 < len(english) and english[i + 1][0] - b < 1:
            b = english[i + 1][1]
            i += 1
        a, b = a + dice.gauss(0, .12 * loose), b + dice.gauss(.2, .3 * loose)
        if luck > 1 - .06 * loose and b - a > 3:
            half = (a + b) / 2
            dutch += [(a, half), (half + .08, b)]
        else:
            dutch.append((a, max(b, a + .5)))
        i += 1
    return english, sorted(dutch)

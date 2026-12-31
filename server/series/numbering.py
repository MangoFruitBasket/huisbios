"""Does an episode have the same number at TVmaze and at Sonarr, which uses TheTVDB?

Only a different order matters, because then files end up under the wrong episode. Dates alone don't tell:
one site notes the day that a season came online in one go, the other the weekly broadcast on television, or the day in another country.
"""
from __future__ import annotations

import re
import unicodedata
from datetime import date
from difflib import SequenceMatcher

NEAR = 3                    # days: a time zone, or a preview online
SEASON = 200                # days between two notions of when the same season began
NUMBERS = ["one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven", "twelve"]
SAYS_NOTHING = re.compile(r"(?:(?:episode|part|chapter|aflevering|deel|folge|episodio|week|day|night|tba|tbd|to be (?:announced|determined)|season|series|finale) ?|\d+ ?)*")


def plain(title: str | None) -> str:
    """Empty when the title is only a number, such as Episode 4."""
    text = unicodedata.normalize("NFKD", title or "").encode("ascii", "ignore").decode().lower().replace("&", " and ").replace("'", "")
    words = [str(NUMBERS.index(w) + 1) if w in NUMBERS else w for w in re.sub(r"[^a-z0-9]+", " ", text).split() if w not in ("the", "a", "an", "pt")]
    text = " ".join(words)
    return "" if SAYS_NOTHING.fullmatch(text) else re.sub(r"\bpart (?=\d)", "", text)


def alike(a: str, b: str) -> bool:
    return a == b or re.findall(r"\d+", a) == re.findall(r"\d+", b) and SequenceMatcher(None, a, b, autojunk=False).ratio() >= .85


def in_order(eps: list[dict]) -> bool:
    days = [e["date"] for e in sorted(eps, key=lambda e: e["number"]) if e["date"]]
    return days == sorted(days)


def began(eps: list[dict]) -> date | None:
    return min((date.fromisoformat(e["date"]) for e in eps if e["date"]), default=None)


def look(ours: list[dict], theirs: list[dict], today: str) -> tuple[list[int], list[int], set[int], int]:
    """Their seasons of the episodes that don't fit, once per episode: those that are wrong, and those of which the title has another number.
    Then every season, of either side, that such a title touches, and how many episodes could be compared."""
    ours, theirs = ([e | {"plain": plain(e["title"])} for e in x if e["season"]] for x in (ours, theirs))
    mine = {(e["season"], e["number"]): e for e in ours}
    named: dict[str, list] = {}
    for key, e in mine.items():
        named.setdefault(e["plain"], []).append(key)
    seasons = lambda eps, n: [e for e in eps if e["season"] == n]

    def same_season(n: int) -> bool:
        """Without titles to go by: as many episodes, in the order of their dates, and no other season that fits better."""
        a, b = seasons(ours, n), seasons(theirs, n)
        start = began(b)
        if {e["number"] for e in a} != {e["number"] for e in b} or not in_order(a) or not in_order(b) or not start:
            return False
        away = {m: abs((d - start).days) for m in {e["season"] for e in ours} if (d := began(seasons(ours, m)))}
        return n in away and away[n] <= SEASON and all(away[n] < x for m, x in away.items() if m != n)

    wrong: list[int] = []
    moved: list[int] = []
    touched: set[int] = set()
    checked = 0
    fits: dict[int, bool] = {}
    for e in theirs:
        if not e["date"] or e["date"] >= today:
            continue
        checked += 1
        key = e["season"], e["number"]
        own = mine.get(key)
        if not own:
            wrong.append(e["season"])
        elif e["plain"] and e["plain"] != own["plain"] and len(named.get(e["plain"], [])) == 1:
            moved.append(e["season"])   # the same title has another number
            touched.add(named[e["plain"]][0][0])
        elif e["plain"] and own["plain"] and alike(e["plain"], own["plain"]):
            continue
        elif own["date"] and abs((date.fromisoformat(own["date"]) - date.fromisoformat(e["date"])).days) <= NEAR:
            continue
        elif e["plain"] and own["plain"]:
            wrong.append(e["season"])   # another title and another date
        else:
            if not fits.setdefault(e["season"], same_season(e["season"])):
                wrong.append(e["season"])
    return wrong, moved, touched, checked


def compare(ours: list[dict], theirs: list[dict], today: str) -> tuple[int, int]:
    """How many episodes have another number, and how many could be compared. Both lists: season, number, title and date."""
    wrong_in, moved_in, _, checked = look(ours, theirs, today)
    wrong, moved = len(wrong_in), len(moved_in)
    few = checked * .05
    return (wrong + moved if wrong + moved > max(2, few) or moved > max(1, few) else 0), checked


def differing(ours: list[dict], theirs: list[dict], today: str) -> set[int]:
    """Their seasons that can't be followed as ours has them. Stricter than compare(): once a series is known to differ, a season is only
    followed when nothing in it points the other way. An episode that they have a file of counts as out, whatever its date says."""
    wrong, moved, touched, _ = look(ours, theirs, today)
    out = set(wrong) | set(moved) | touched
    numbers = lambda eps: {(e["season"], e["number"]) for e in eps if e["season"]}
    old = lambda eps: numbers(e for e in eps if e.get("has_file") or e["date"] and e["date"] < today)
    out |= {s for s, _ in (old(theirs) - numbers(ours)) | (old(ours) - numbers(theirs))}
    return out & {e["season"] for e in theirs if e["season"]}

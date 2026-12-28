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


def compare(ours: list[dict], theirs: list[dict], today: str) -> tuple[int, int]:
    """How many episodes have another number, and how many could be compared. Both lists: season, number, title and date."""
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

    wrong = moved = checked = 0
    fits: dict[int, bool] = {}
    for e in theirs:
        if not e["date"] or e["date"] >= today:
            continue
        checked += 1
        key = e["season"], e["number"]
        own = mine.get(key)
        if not own:
            wrong += 1
        elif e["plain"] and e["plain"] != own["plain"] and len(named.get(e["plain"], [])) == 1:
            moved += 1                  # the same title has another number
        elif e["plain"] and own["plain"] and alike(e["plain"], own["plain"]):
            continue
        elif own["date"] and abs((date.fromisoformat(own["date"]) - date.fromisoformat(e["date"])).days) <= NEAR:
            continue
        elif e["plain"] and own["plain"]:
            wrong += 1                  # another title and another date
        else:
            wrong += not fits.setdefault(e["season"], same_season(e["season"]))
    few = checked * .05
    return (wrong + moved if wrong + moved > max(2, few) or moved > max(1, few) else 0), checked

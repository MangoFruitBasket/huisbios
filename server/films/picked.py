"""Why a release was taken, written down at that moment for the download history: what else there was, and what was
known about the subtitles of each.

The indexers answer differently a day later, so it can't be worked out afterwards.
"""
from __future__ import annotations

from pathlib import Path

from ..series import hints, tracks
from . import choose

OTHERS, REFUSED = 20, 15        # releases that are written down besides the chosen one
SUBTITLES = ("both", "dutch", "other", "english")           # what of the order is about subtitles


def known(c: choose.Choice) -> dict:
    """What was known about the subtitles, read the way the choosing read it."""
    return hints.read(c.row | {"title": c.parsed.release_title})


def plain(c: choose.Choice, largest: dict) -> tuple:
    """How it would rank if subtitles didn't matter."""
    per = c.row["size"] / choose.GB / ((c.film["runtime"] or 120) / 60) if c.row["size"] else 0
    return choose.rank(c.row, c.parsed, c.parsed.release_title, choose.fits_edition(c.film["edition"], c.editions), per, ["quality"], largest)


def behind(taken: choose.Choice, other: choose.Choice, order: list[str]) -> str:
    """The first thing on which the chosen one is ahead of another one, or nothing when they are equal."""
    at = order.index("quality") + 1
    names = ["edition", *order[:at], "repair", "repair", *order[at:], "size", "usenet", "shared" if taken.row["protocol"] == "torrent" else "newer"]
    return next((name for name, a, b in zip(names, taken.score, other.score) if a != b), "")


def option(c: choose.Choice) -> dict:
    return {"title": c.row["title"], "source": c.row.get("source") or "", "protocol": c.row["protocol"], "quality": c.parsed.quality.label, "size": c.row["size"] or 0, "subs": known(c)}


def about(c: choose.Choice, among: list[choose.Choice], order: list[str], largest: dict, how: str) -> dict:
    """c was taken out of among, which is what there was, the best first. how is what started it; "hand" when you chose it yourself."""
    out = {"how": how, "earlier": c.row.get("kept"), "order": order, "picked": option(c) | {"why": c.why}}
    if how == "hand":
        return out | {"verdict": "hand", "others": [], "refused": []}
    at = next((i for i, x in enumerate(among) if x is c), 0)
    suitable = [x for x in among if x.ok]
    failed = [x for x in among[:at] if x.ok]                # ranked higher, but couldn't be started
    rest = [x for x in suitable if x is not c and x not in failed]
    refused = sorted((x for x in among if not x.ok), key=lambda x: (known(x)["points"], x.score), reverse=True)
    said = known(c)
    if not (said["listed"] or said["named"] or said["several"]):
        verdict, instead = "unknown", None
    elif not rest:
        verdict, instead = "only", None
    else:
        scores = [(plain(x, largest), x) for x in [c, *rest]]
        top = max(s for s, _ in scores)
        winners = [x for s, x in scores if s == top]
        # without subtitles another one wins, or it is a tie that only the subtitles settled
        instead = winners[0] if c not in winners else next((x for x in winners if x is not c and behind(c, x, order) in SUBTITLES), None)
        verdict = "preference" if instead else "same"
    return out | {"verdict": verdict, "instead": option(instead) if instead else None,
                  "found": len(among), "suitable": len(suitable), "told": sum(any(known(x)[k] for k in ("listed", "named", "several")) for x in suitable),
                  "others": [option(x) | {"behind": "failed" if x in failed else behind(c, x, order)} for x in [*failed, *rest][:OTHERS]],
                  "refused": [option(x) | {"why": x.why} for x in refused[:REFUSED]]}


def came_with(video: Path, more: list[tuple[Path, str]]) -> dict:
    """The subtitles that are in a download: in the video, beside it, and in a folder of their own (more)."""
    there = tracks.look(video)
    found = [*(there["built_in"] or []), *there["separate"]]
    found += [tracks.track(tag.split(".")[0], forced="forced" in tag.split("."), image=p.suffix.lower() in (".idx", ".sup")) for p, tag in more]
    full = [x for x in found if not x["forced"]]             # forced ones only translate a few lines
    languages = lambda image: {x["language"].split("-")[0] for x in full if x["language"] and x["image"] == image}
    return {"text": sorted(languages(False)), "pictures": sorted(languages(True) - languages(False)), "unnamed": any(not x["language"] for x in full), "unread": there["built_in"] is None}

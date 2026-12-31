"""Why a release was taken, written down at that moment for the download history: what else there was, and what was
known about the subtitles of each.

The indexers answer differently a day later, so it can't be worked out afterwards.
"""
from __future__ import annotations

from pathlib import Path

from .series import hints, tracks
from .series.choose import SUBTITLE_KEYS, compared, level, repair_at

OTHERS, REFUSED = 20, 15        # releases that are written down besides the chosen one
SUBTITLES = (*SUBTITLE_KEYS, "multi")           # what of the order is about subtitles


def of_film(c, among: list, order: list[str], how: str, bluray_first: bool = False) -> dict:
    """c was taken out of among, which is what there was, the best first. how is what started it; "hand" when you chose it yourself."""
    keys = compared(order, False, bluray_first)
    at = repair_at(keys)
    names = ["edition", *keys[:at], "repair", "repair", *keys[at:], "size", "usenet", "shared" if c.row["protocol"] == "torrent" else "newer"]
    failed = [x for x in among[:next((i for i, x in enumerate(among) if x is c), 0)] if x.ok]                # ranked higher, but couldn't be started
    return _about(c, among, compared(order, True, bluray_first), names, lambda x: hints.read(x.row | {"title": x.parsed.release_title}), how, failed)


def of_episodes(c, among: list, order: list[str], how: str, failed: list = [], season: dict | None = None, bluray_first: bool = False) -> dict:
    """The same for episodes of a series. failed are those that were tried first and couldn't be started. season says what was
    done with a season in one piece: "apart" (c was taken instead of the season["pack"]), "whole", "rest" or "back"."""
    keys = compared(order, False, bluray_first)
    at = repair_at(keys)
    names = [*keys[:at], "repair", "repair", *keys[at:], "usenet", "whole", "fewer", "first", "shared" if c.row["protocol"] == "torrent" else "newer", "size"]
    ids = {e["id"] for e in c.episodes}
    # a season in one piece is only held against other seasons
    among = [x for x in among if x is c or ids & {e["id"] for e in x.episodes} and (x.parsed.full_season or not c.parsed.full_season)]
    # among the newest uploads, nothing else is looked up for an episode that has both
    narrow = how == "news" and not season and not c.parsed.full_season
    out = _about(c, among, compared(order, True, bluray_first), names, lambda x: hints.read(x.row), how, failed, season, narrow)
    return out | {"episodes": sorted([e["season"], e["number"]] for e in c.episodes), "season": season and season["as"]}


def _about(c, among: list, order: list[str], names: list[str], read, how: str, failed: list, season: dict | None = None, narrow: bool = False) -> dict:
    """names say what each part of a score is about; read gives what is known about the subtitles, the way the choosing read it."""
    option = lambda x: {"title": x.row["title"], "source": x.row.get("source") or "", "protocol": x.row["protocol"], "quality": x.parsed.quality.label, "size": x.row["size"] or 0, "subs": read(x)}
    out = {"how": how, "earlier": c.row.get("kept"), "order": [k for k in order if k != "multi"], "picked": option(c) | {"why": c.why}}
    if how == "hand":
        return out | {"verdict": "hand", "others": [], "refused": []}
    told = lambda x: any(read(x)[k] for k in ("listed", "named", "several"))
    def behind(other) -> str:
        """The first thing on which c is ahead. Of the same resolution, "picture quality" would say too little."""
        first = next((name for name, a, b in zip(names, c.score, other.score) if a != b), "")
        return "source" if first == "quality" and level(c.parsed.quality.name) == level(other.parsed.quality.name) else first
    plain = lambda x: tuple(v for name, v in zip(names, x.score) if name not in SUBTITLES)                     # how it ranks if subtitles don't matter
    pack = season.get("pack") if season else None
    suitable = [x for x in among if x.ok]
    rest = [x for x in suitable if x is not c and not any(x is f for f in failed)]
    refused = sorted((x for x in among if not x.ok), key=lambda x: (read(x)["points"], x.score), reverse=True)
    said, instead = read(c), None
    if pack:                                    # taken on its own only because of the subtitles
        verdict, instead = "preference", pack
    elif not told(c):
        verdict = "unknown"
    elif not rest:
        verdict = "fresh" if narrow and said["points"] >= hints.BOTH else "only"
    else:
        top = max(plain(x) for x in [c, *rest])
        winners = [x for x in [c, *rest] if plain(x) == top]
        # without subtitles another one wins, or it is a tie that only the subtitles settled
        instead = winners[0] if winners[0] is not c else next((x for x in winners[1:] if behind(x) in SUBTITLES), None)
        verdict = "preference" if instead else "same"
    # a release of one episode that ranks higher, but doesn't beat the season on your order
    short = lambda x: pack is not None and x.score > c.score
    return out | {"verdict": verdict, "instead": option(instead) if instead else None,
                  "found": len(among), "suitable": len(suitable), "told": sum(map(told, suitable)),
                  "others": [option(x) | {"behind": "failed" if any(x is f for f in failed) else "pack" if short(x) else behind(x)} for x in [*failed, *rest][:OTHERS]],
                  "refused": [option(x) | {"why": x.why} for x in refused[:REFUSED]]}


def came_with(video: Path, more: list[tuple[Path, str]]) -> dict:
    """The subtitles that are in a download for one video: in it, beside it, and in a folder of their own (more)."""
    there = tracks.look(video)
    found = [*(there["built_in"] or []), *there["separate"]]
    found += [tracks.track(tag.split(".")[0], forced="forced" in tag.split("."), image=p.suffix.lower() in (".idx", ".sup")) for p, tag in more]
    full = [x for x in found if not x["forced"]]             # forced ones only translate a few lines
    languages = lambda image: {x["language"].split("-")[0] for x in full if x["language"] and x["image"] == image}
    return {"text": sorted(languages(False)), "pictures": sorted(languages(True) - languages(False)), "unnamed": any(not x["language"] for x in full), "unread": there["built_in"] is None}


def together(each: list[dict]) -> dict:
    """came_with of the videos of one download: what all have, and apart from that what only some have."""
    every = set.intersection(*(set(x["text"]) for x in each))
    some = set().union(*(x["text"] for x in each)) - every
    return {"text": sorted(every), "some": sorted(some), "pictures": sorted(set().union(*(x["pictures"] for x in each)) - every - some),
            "unnamed": any(x["unnamed"] for x in each), "unread": any(x["unread"] for x in each)}

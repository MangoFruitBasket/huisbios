"""Sonarr's own episode list, for the series that TVmaze can't be followed for.

Sonarr uses TheTVDB's numbering, and the files on disk are named by that. For the seasons where TVmaze counts differently, or for a
series that TVmaze doesn't have, Thuisbios takes Sonarr's list over and keeps it, so it still works when Sonarr is gone. It also keeps
which episode Sonarr says a file is, when the name of the file can't be read. Changes nothing on disk.

What is kept of a series, by its TheTVDB number:
  show      what is known about it, to add it again without Sonarr
  folder    the name of its folder
  seasons   the season numbers that Sonarr had
  own       those of them that come from Sonarr's list; the others, and new ones, still come from TVmaze
  until     the last day on which Sonarr had an episode out
  episodes  the episodes of the own seasons
  files     path in the series folder → the episodes in it and the quality, for names that can't be read
"""
from __future__ import annotations

import re
from datetime import date

from . import names, numbering

SAME = .9               # so much of Sonarr's list must be there to call a show without the number the same one


def rows(theirs: list[dict]) -> list[dict]:
    """Sonarr's episodes in our form."""
    return [{"season": e["seasonNumber"], "number": e["episodeNumber"], "absolute": e.get("absoluteEpisodeNumber") or None, "title": e.get("title") or "",
             "date": e.get("airDate") or None, "stamp": e.get("airDateUtc") or None, "runtime": e.get("runtime") or 0, "has_file": bool(e.get("hasFile"))} for e in theirs]


def out_by(eps: list[dict], today: str) -> str:
    return max((e["date"] for e in eps if e["season"] and e["date"] and e["date"] < today), default="")


def take(theirs: list[dict], own: set[int], today: str) -> dict:
    """The part of the list that says which seasons come from Sonarr. Their specials come along then: files are numbered their way."""
    eps = rows(theirs)
    own = own | {0} if own else set()
    return {"seasons": sorted({e["season"] for e in eps} | ({0} if own else set())), "own": sorted(own), "until": out_by(eps, today),
            "episodes": [{k: v for k, v in e.items() if k != "has_file"} for e in eps if e["season"] in own]}


def merge(eps: list[dict], data: dict | None) -> list[dict]:
    """TVmaze's list, with the own seasons as Sonarr had them. A season that Sonarr didn't know is only taken when it is new:
    TVmaze can also just have split an old one in two."""
    if not data or not data.get("own"):
        return eps
    own, known = set(data["own"]), set(data["seasons"])
    by: dict[int, list] = {}
    for e in eps:
        by.setdefault(e["season"], []).append(e)
    out = [dict(e) for e in data["episodes"]]
    for season, part in by.items():
        new = season > max(known, default=0) and all(not e["date"] or e["date"] > data["until"] for e in part)
        if season not in own and (season in known or new):
            out += part
    given = {(e["season"], e["number"]): e["absolute"] for e in data["episodes"]}
    for n, e in enumerate(sorted((e for e in out if e["season"]), key=lambda e: (e["season"], e["number"])), 1):
        e["absolute"] = given.get((e["season"], e["number"])) or n
    return out


def same_show(ours: list[dict], eps: list[dict], today: str) -> bool:
    """Is a show that was found by its name the one that Sonarr has? Nearly all of Sonarr's episodes (eps, in our form) must be there:
    under the same number, or with the same title on the same day, as TVmaze can make a special of what Sonarr counts in a season."""
    out = [e for e in eps if e["season"] and e["date"] and e["date"] < today]
    mine = {(e["season"], e["number"]): e for e in ours}

    def titled(own: dict, e: dict) -> bool:
        a, b = numbering.plain(own["title"]), numbering.plain(e["title"])
        return bool(a and b and numbering.alike(a, b))

    def dated(own: dict, e: dict) -> bool:
        return bool(own["date"]) and abs((date.fromisoformat(own["date"]) - date.fromisoformat(e["date"])).days) <= numbering.NEAR

    def there(e: dict) -> bool:
        own = mine.get((e["season"], e["number"]))
        return bool(own) and (titled(own, e) or dated(own, e)) or any(titled(x, e) and dated(x, e) for x in ours)
    return bool(out) and sum(map(there, out)) >= SAME * len(out) and not numbering.compare(ours, eps, today)[0]


def bare(title: str) -> str:
    """Without the year or the country that sets it apart from another one."""
    return re.sub(r"\s*\((?:19\d\d|20\d\d|US|UK|AU|NZ|CA|NL|BE)\)\s*$", "", title) or title


def same_name(a: str, b: str) -> bool:
    plain = lambda t: re.sub(r"[\W_]+", "", names.clean_title(bare(t).replace("&", "and")).lower())
    return plain(a) == plain(b) != ""


def show_from(x: dict, poster: str | None) -> dict:
    """What Sonarr says about a series, in the form of a show of TVmaze. maze 0: TVmaze doesn't have it."""
    language = (x.get("originalLanguage") or {}).get("name") or ""
    return {"maze": 0, "tvdb": x["tvdbId"], "title": bare(x["title"]), "year": x.get("year") or None, "ended": x.get("status") == "ended",
            "started": x.get("status") != "upcoming", "overview": x.get("overview") or "", "poster": poster, "language": "" if language == "Unknown" else language,
            "runtime": x.get("runtime") or 0, "kind": x.get("seriesType") or "standard", "names": [a["title"] for a in x.get("alternateTitles") or [] if a.get("title")],
            "imdb": x.get("imdbId") or ""}


def linked(data: dict, show: dict, ours: list[dict], today: str) -> dict:
    """What is kept, once TVmaze turns out to have a series that came from Sonarr as a whole. From then on only the seasons
    that differ stay Sonarr's, and always the specials: the files here are numbered that way."""
    own = numbering.differing(ours, data["episodes"], today) | {0}
    return data | {"show": data["show"] | {"maze": show["maze"]}, "own": sorted(own), "episodes": [e for e in data["episodes"] if e["season"] in own]}


def links(theirs: list[dict], records: list[dict], lost: set[str]) -> dict:
    """For the files that couldn't be read: which episodes Sonarr says they are. lost and relativePath are both seen from the series folder."""
    out = {}
    for f in records:
        path = str(f.get("relativePath") or "").replace("\\", "/")
        eps = [[e["seasonNumber"], e["episodeNumber"]] for e in theirs if f.get("id") and e.get("episodeFileId") == f["id"]]
        if path not in lost or not eps:
            continue
        said = ((f.get("quality") or {}).get("quality") or {}).get("name") or ""
        q = names.quality(path.rsplit("/", 1)[-1])
        if q.name == "Unknown" or q.source_from != "Name" and said:
            q = names.quality(said)
        out[path] = {"episodes": eps, "quality": q.name, "version": q.version, "real": q.real, "group": f.get("releaseGroup") or "",
                     "languages": [x["name"] for x in f.get("languages") or []]}
    return out

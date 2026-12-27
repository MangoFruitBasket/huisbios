"""What is known about the subtitles of a release before it is downloaded: from the indexer, and from its name.

An indexer reads this from an upload once it has looked inside, and many uploads have nothing filled in. A name is only a hint.
Used for the comparison "Test subtitle choice"; the real choice doesn't look at this yet.
"""
from __future__ import annotations

import re
from dataclasses import replace

from . import tracks
from .names import Parsed

NAMES = {"nl": "nl|dutch|nederlandse?|flemish|vlaamse?", "en": "en|eng|english", "da": "dk|dan|danish|dansk", "sv": "se|swe|swedish|svensk", "no": "nor|norwegian|norsk", "fi": "fi|fin|finnish",
         "de": "de|ger|german", "fr": "fr|fre|french", "es": "es|spa|spanish", "it": "it|ita|italian", "pl": "pl|pol|polish", "pt": "pt|por|portuguese"}
ANY = "|".join(NAMES.values())
SUBS = r"(?:subs?|subbed|subtitles?|ondertiteld|ondertiteling|ondertitels?)"
# "NL.Subs", "DKsubs" and "EN-NL Subs", or the other way around: "Subs.NL"
BEFORE = re.compile(rf"(?<![a-z])((?:(?:{ANY})[-_. +&]{{0,3}})+){SUBS}(?![a-z])", re.I)
# only the word right beside it: in "Dutch.Eng.Subs" people can speak Dutch
BESIDE = re.compile(rf"(?<![a-z])(?:(?:{ANY})[-_. ]?[+&][-_. ]?)*(?:{ANY})[-_. ]?{SUBS}(?![a-z])", re.I)
BEHIND = re.compile(rf"(?<![a-z]){SUBS}[-_. ]((?:(?:{ANY})(?![a-z])[-_. +&]?)+)", re.I)
SEVERAL_SUBS = re.compile(rf"(?<![a-z])multi(?:ple)?[-_. ]?{SUBS}(?![a-z])", re.I)
SEVERAL = re.compile(r"(?<![a-z])multi(?![a-z])", re.I)
NORDIC = re.compile(r"(?<![a-z])nordic(?![a-z])", re.I)
FRENCH = re.compile(r"(?<![a-z])(?:vostfr|subfrench)(?![a-z])", re.I)
START = re.compile(r"(?<![a-z0-9])s\d{1,4}(?![a-z])|(?<![a-z0-9])s\d{1,4}e\d+|(?<!\d)\d{4}[-. ]\d\d[-. ]\d\d(?!\d)", re.I)


def in_name(title: str) -> tuple[list[str], str]:
    """The languages of the subtitles that a name tells, and "subs" or "audio" when it only says that there are several."""
    m = START.search(title)
    text = title[m.end():] if m else title              # "The Dutch Subs" can be the series itself
    found = [w for r in (BEFORE, BEHIND) for hit in r.finditer(text) for w in re.findall(ANY, hit[1], re.I)]
    out = [code for w in found for code, words in NAMES.items() if w.lower() in re.sub(r"(\w+)e\?", r"\1|\1e", words).split("|")]
    out += ["da", "sv", "no", "fi"] if NORDIC.search(text) else []
    out += ["fr"] if FRENCH.search(text) else []
    return list(dict.fromkeys(out)), "subs" if SEVERAL_SUBS.search(text) else "audio" if SEVERAL.search(text) else ""


def from_indexer(values: list[str]) -> list[str]:
    """Indexers write "English", "Dutch / French", "nld" and "Portuguese (BR)"."""
    out = []
    for v in values:
        for part in re.split(r"[/,;|]", v):
            part = re.sub(r"\(.*?\)", "", part).strip()
            if code := tracks.WORDS.get(part.lower()) or (tracks.code(part) if len(part) in (2, 3) else "") or part[:30]:
                out.append(code)
    return list(dict.fromkeys(out))


def read(row: dict) -> dict:
    """What is known, and points: Dutch counts most, then English. Below nothing are subtitles of only other languages."""
    listed = from_indexer(row.get("subs") or [])
    named, several = in_name(row["title"])
    known = {*listed, *named}
    # an indexer lists separate tracks; two languages in a name are most likely separate too, and one can be part of the picture
    points = 4 * ("nl" in listed) + 2 * ("en" in listed) or (3 if {"nl", "en"} <= set(named) else int(bool({"nl", "en"} & set(named))))
    if not points:
        # MULTi is mostly about sound, so it is worth little
        points = -1 if known else {"subs": 3, "audio": 1}.get(several, 0)
    return {"points": points, "listed": listed, "named": named, "several": several}


def doubtful(x: dict) -> bool:
    """Only the name says Dutch subtitles, and nothing shows that they are separate, or that there are English ones."""
    return "nl" in x["named"] and "nl" not in x["listed"] and "en" not in x["named"] and x["several"] != "subs"


def without_subs(p: Parsed, title: str) -> Parsed:
    """"Dutch subs" in a name isn't the language that is spoken, while the name reader takes it for that."""
    text = BEHIND.sub(" ", BESIDE.sub(" ", title))
    gone = {n for n, words in (("Dutch", r"dutch"), ("Flemish", r"flemish"), ("Danish", r"danish"), ("Swedish", r"swedish"), ("Norwegian", r"norwegian"), ("Finnish", r"finnish"))
            if not re.search(words, text, re.I)}
    return replace(p, languages=[x for x in p.languages if x not in gone] or ["Unknown"])

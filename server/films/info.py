"""Where film data comes from: TMDB (themoviedb.org).

This product uses the TMDB API but is not endorsed or certified by TMDB.
"""
from __future__ import annotations

import asyncio
import os
import re
import time

import httpx

from ..connectors import ConnectorError
from ..connectors.base import exact, fame
from ..store import Store

TMDB = os.environ.get("TMDB_URL", "https://api.themoviedb.org/3")
IMAGES = os.environ.get("TMDB_IMAGES", "https://image.tmdb.org/t/p")
LANGUAGES = {"en": "English", "nl": "Dutch", "de": "German", "fr": "French", "es": "Spanish", "it": "Italian", "pt": "Portuguese", "ja": "Japanese", "ko": "Korean", "zh": "Chinese", "cn": "Chinese",
             "da": "Danish", "sv": "Swedish", "no": "Norwegian", "nb": "Norwegian", "nn": "Norwegian", "fi": "Finnish", "pl": "Polish", "tr": "Turkish", "ru": "Russian", "is": "Icelandic", "hu": "Hungarian",
             "cs": "Czech", "sk": "Slovak", "he": "Hebrew", "ar": "Arabic", "hi": "Hindi", "uk": "Ukrainian", "bg": "Bulgarian", "vi": "Vietnamese", "ro": "Romanian", "el": "Greek", "th": "Thai", "lv": "Latvian",
             "lt": "Lithuanian", "ml": "Malayalam", "ta": "Tamil", "te": "Telugu", "fa": "Persian"}
PREMIERE, LIMITED, CINEMA, DIGITAL, DISC, TV = range(1, 7)


def year_of(date: str | None) -> int | None:
    return int(date[:4]) if date and re.match(r"\d{4}-", date) else None


class Films:
    def __init__(self, store: Store):
        self.store = store
        self.web = httpx.AsyncClient(timeout=30, headers={"user-agent": "Huisbios (home media server)"})
        self.gate, self.next = asyncio.Lock(), 0.0

    @property
    def key(self) -> str:
        return self.store.get("tmdb", {}).get("api_key", "")

    async def save_key(self, key: str) -> None:
        """Only a key that works is kept."""
        await self.ask("/configuration", key=key)
        self.store.put("tmdb", {"api_key": key})

    async def ask(self, path: str, key: str | None = None, **params):
        key = key or self.key
        if not key:
            raise ConnectorError("Thuisbios needs a TMDB key for films. Fill it in under Settings, Films without Radarr.")
        # TMDB gives two kinds: a short key, and a long token
        headers, extra = ({"authorization": f"Bearer {key}"}, {}) if len(key) > 60 else ({}, {"api_key": key})
        for attempt in range(4):
            async with self.gate:
                await asyncio.sleep(max(0, self.next - time.monotonic()))
                self.next = time.monotonic() + .06
            try:
                r = await self.web.get(TMDB + path, params=params | extra, headers=headers)
            except httpx.HTTPError:
                raise ConnectorError("TMDB, where the film data comes from, can't be reached.") from None
            if r.status_code == 429:
                await asyncio.sleep(2 * (attempt + 1))
                continue
            if r.status_code == 404:
                return None
            if r.status_code == 401:
                raise ConnectorError("TMDB doesn't accept this key. Copy it again from your TMDB account.")
            if r.status_code >= 400:
                break
            try:
                return r.json()
            except ValueError:
                break
        raise ConnectorError("TMDB, where the film data comes from, is not answering normally.")

    @staticmethod
    def brief(m: dict) -> dict:
        """What a search result, a part of a collection and a film have in common."""
        date = m.get("release_date") or None
        return {"tmdb": m["id"], "title": m.get("title") or m.get("original_title") or "", "original": m.get("original_title") or "", "year": year_of(date), "date": date, "overview": m.get("overview") or "",
                "poster": f"{IMAGES}/w342{m['poster_path']}" if m.get("poster_path") else None, "language": LANGUAGES.get(m.get("original_language") or "", "")}

    async def search(self, term: str) -> list[dict]:
        term = term.strip()
        if m := re.fullmatch(r"tmdb:(\d+)", term):
            found = await self.details(int(m[1]))
            return [found] if found else []
        if re.fullmatch(r"tt\d{6,10}", term):
            found = await self.ask(f"/find/{term}", external_source="imdb_id") or {}
            return [self.brief(x) for x in found.get("movie_results") or []]
        rows, title = await self.listed(query=term), term
        # "Title 2019" finds nothing as one text
        if not rows and (m := re.fullmatch(r"(.+?)\s*\(?((?:19|20)\d\d)\)?", term)):
            rows, title = await self.listed(query=m[1], year=m[2]), m[1]
        found = [self.brief(x) | {"known": fame(x.get("vote_count"), x.get("popularity")) + exact(title, x.get("title"), x.get("original_title"))} for x in rows if not x.get("adult")]
        return sorted(found, key=lambda x: x["known"], reverse=True)

    async def listed(self, **ask) -> list[dict]:
        """The first three pages: TMDB puts titles that look most like the words first, so a well-known film can be further down."""
        first = await self.ask("/search/movie", **ask) or {}
        more = await asyncio.gather(*(self.ask("/search/movie", page=n, **ask) for n in range(2, min(first.get("total_pages") or 1, 3) + 1)), return_exceptions=True)
        pages = [first, *(p for p in more if isinstance(p, dict))]          # without a later page there is still a list
        return list({x["id"]: x for p in pages for x in p.get("results") or []}.values())

    async def details(self, tmdb: int) -> dict | None:
        m = await self.ask(f"/movie/{tmdb}", append_to_response="release_dates,alternative_titles,translations")
        if not m:
            return None
        out = self.brief(m)
        dates: dict[int, list[str]] = {}
        for country in (m.get("release_dates") or {}).get("results") or []:
            for d in country.get("release_dates") or []:
                if d.get("release_date"):
                    dates.setdefault(d.get("type"), []).append(d["release_date"][:10])
        first = lambda *kinds: min((x for k in kinds for x in dates.get(k, [])), default=None)
        cinema = first(CINEMA) or first(LIMITED) or (first(PREMIERE) or out["date"] if not first(DIGITAL, DISC, TV) else None)
        names = [out["title"], out["original"], *(x.get("title") for x in (m.get("alternative_titles") or {}).get("titles") or []),
                 *((x.get("data") or {}).get("title") for x in (m.get("translations") or {}).get("translations") or [])]
        # a film can be from the year of the festival or from the year it came out
        years = {out["year"], *(year_of(x) for k in (PREMIERE, LIMITED, CINEMA, DIGITAL, TV) for x in dates.get(k, []))} - {None}
        part = m.get("belongs_to_collection") or {}
        return out | {"imdb": m.get("imdb_id") or "", "runtime": m.get("runtime") or 0, "cinema": cinema, "digital": first(DIGITAL, TV), "disc": first(DISC),
                      "names": list(dict.fromkeys(n.strip() for n in names if n and n.strip())), "years": sorted(y for y in years if not out["year"] or abs(y - out["year"]) <= 1),
                      "collection": part.get("id"), "collection_title": part.get("name") or ""}

    async def trailer(self, ref: str) -> str | None:
        """A trailer on YouTube, as TMDB lists it. Series are known here by TheTVDB's number, which TMDB can look up."""
        source, number = ref.split(":")
        kind = "movie"
        if source == "tvdb":
            found = await self.ask(f"/find/{number}", external_source="tvdb_id") or {}
            kind, number = "tv", next((x["id"] for x in found.get("tv_results") or []), None)
        videos = number and await self.ask(f"/{kind}/{number}/videos") or {}
        rows = [v for v in videos.get("results") or [] if v.get("site") == "YouTube" and v.get("type") in ("Trailer", "Teaser") and re.fullmatch(r"[\w-]{5,20}", v.get("key") or "")]
        # a trailer before a teaser, the maker's own before others, and of a series the newest season
        best = max(rows, key=lambda v: (v["type"] == "Trailer", bool(v.get("official")), v.get("published_at") or ""), default=None)
        return f"https://www.youtube.com/watch?v={best['key']}" if best else None

    async def collection(self, id: int) -> dict | None:
        c = await self.ask(f"/collection/{id}")
        if not c:
            return None
        parts = [self.brief(x) for x in c.get("parts") or []]
        return {"id": id, "title": c.get("name") or "", "parts": sorted(parts, key=lambda p: p["date"] or "9999")}

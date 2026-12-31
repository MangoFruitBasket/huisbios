"""The contract between the app and whatever does the work behind it.

Nothing outside this folder knows that Sonarr, Radarr, Prowlarr, NZBGet or Bazarr
exist. To replace one of them, write a class with the same methods and register it
in ENGINES (see __init__.py). The interface, accounts and requests stay the same.
"""
from __future__ import annotations

import abc
import math
import re
import unicodedata
from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any, ClassVar


class ConnectorError(Exception):
    """A problem with a connected app, in words the owner can act on."""


class Unreachable(ConnectorError):
    """The app gives no answer at all, for example because it is turned off."""


def own_days(start: datetime, end: datetime) -> tuple[str, str]:
    """The first and last day of a period on your own clock. A film comes out on a day, not at a moment, so today counts until it is over."""
    return start.astimezone().date().isoformat(), end.astimezone().date().isoformat()


def _bare(title: str | None) -> str:
    letters = "".join(c for c in unicodedata.normalize("NFD", (title or "").lower().replace("&", " and ")) if not unicodedata.combining(c))
    return re.sub(r"^(the|an?|de|het|een) (?=.)", "", " ".join(re.sub(r"[^\w\s]", "", letters).split()))


def exact(term: str, *titles: str | None) -> float:
    """What the title that was typed is worth: enough to put a known title above a somewhat better known one with that word
    in it, and not enough for a title hardly anyone knows."""
    return 10.0 if _bare(term) in map(_bare, titles) else 0.0


def fame(votes: float | None, popularity: float | None = 0) -> float:
    """How well known a title is, from 0 to about 100, so films can stand between series: TVmaze gives those such a number itself.

    How often something is downloaded isn't known anywhere. The number of votes on TMDB comes close, and its popularity
    of this moment lifts new films that few people could vote on yet.
    """
    return 100 * math.log1p((votes or 0) + 50 * (popularity or 0)) / math.log1p(30000)


@dataclass
class Title:
    kind: str                      # "series" or "film"
    ref: str                       # public id: "tvdb:81189" or "tmdb:603"
    title: str
    year: int | None = None
    overview: str = ""
    poster: str | None = None
    id: int | None = None          # id in the library, None when not added
    state: str | None = None       # available, partial, wanted, unreleased; None when not added
    have: int = 0
    total: int = 0
    size: int = 0
    monitored: bool = False
    added: str | None = None
    seasons: list[dict] = field(default_factory=list)
    dates: dict[str, str] = field(default_factory=dict)        # of a film: cinema, digital and disc
    airing: str | None = None      # of a series: continuing, ended, undecided (may or may not return) or upcoming
    known: float = 0               # in search results: how well known it is, the best known comes first

    def dict(self) -> dict:
        return asdict(self)


@dataclass
class QueueItem:
    id: int
    download_id: str | None
    title_id: int | None
    label: str                     # "Show S01E02" or "Film (2020)"
    release: str
    size: float
    left: float
    state: str
    client: str | None = None
    protocol: str | None = None
    problems: list[str] = field(default_factory=list)


@dataclass
class Download:
    id: int
    name: str
    size: float                    # bytes
    left: float
    state: str                     # queued, paused, downloading, unpacking
    detail: str = ""
    link: str | None = None        # the download_id a library knows it by


class Connector(abc.ABC):
    label: ClassVar[str]
    needs: ClassVar[tuple[str, ...]] = ("url", "api_key")

    def __init__(self, config: dict):
        self.config = config

    @abc.abstractmethod
    async def check(self) -> str:
        """Return the version, or raise ConnectorError."""

    async def warnings(self) -> list[str]:
        return []

    async def close(self) -> None:
        return None


class Library(Connector):
    """Knows what you have and want, finds releases and files them."""
    kind: ClassVar[str]

    @abc.abstractmethod
    async def titles(self) -> list[Title]: ...
    @abc.abstractmethod
    async def lookup(self, term: str) -> list[Title]: ...
    @abc.abstractmethod
    async def add(self, ref: str, scope: str = "all", profile: int | None = None,
                  folder: str | None = None) -> int: ...
    @abc.abstractmethod
    async def want_all(self, id: int) -> None: ...
    @abc.abstractmethod
    async def watch(self, id: int, on: bool) -> None: ...
    @abc.abstractmethod
    async def remove(self, id: int, delete_files: bool) -> None: ...
    @abc.abstractmethod
    async def search_now(self, id: int, season: int | None = None) -> None: ...
    async def search_many(self, wanted: dict[int, list[int] | None]) -> None:
        """Several titles, each with the episodes to search for, or None for everything that is missing."""
        for id in wanted:
            await self.lift(id)
            await self.search_now(id)

    async def unfollow(self, episodes: list[int]) -> None:
        raise ConnectorError("Only series have episodes.")

    @abc.abstractmethod
    async def releases(self, id: int, season: int | None = None,
                       episode_id: int | None = None) -> list[dict]: ...
    @abc.abstractmethod
    async def grab(self, guid: str, indexer_id: int) -> None: ...
    @abc.abstractmethod
    async def queue(self) -> list[QueueItem]: ...
    @abc.abstractmethod
    async def drop(self, queue_id: int, retry: bool) -> None: ...
    @abc.abstractmethod
    async def calendar(self, start: datetime, end: datetime) -> list[dict]: ...
    @abc.abstractmethod
    async def missing(self, limit: int = 50) -> dict: ...
    @abc.abstractmethod
    async def options(self) -> dict: ...

    async def lift(self, id: int) -> None:
        """Someone wants this after all: forget which releases were blocked."""

    async def episodes(self, id: int) -> list[dict]:
        return []

    async def preview(self, ref: str) -> tuple[Title | None, list[dict]]:
        """A title that isn't in the library, with its episodes when they are known."""
        return next((t for t in await self.lookup(ref) if t.ref == ref), None), []

    async def watch_season(self, id: int, season: int, on: bool) -> None:
        raise ConnectorError("Only series have seasons.")


class Downloader(Connector):
    @abc.abstractmethod
    async def status(self) -> dict: ...
    @abc.abstractmethod
    async def downloads(self) -> list[Download]: ...
    @abc.abstractmethod
    async def history(self, limit: int = 30) -> list[dict]: ...
    @abc.abstractmethod
    async def pause(self) -> None: ...
    @abc.abstractmethod
    async def resume(self) -> None: ...
    @abc.abstractmethod
    async def limit(self, kb_per_second: int) -> None: ...
    @abc.abstractmethod
    async def act(self, id: int, action: str) -> None:
        """action: pause, resume, top or delete"""


class Indexers(Connector):
    @abc.abstractmethod
    async def indexers(self) -> list[dict]: ...

    async def details(self) -> list[dict]:
        return []

    async def search(self, query: str, category: int | None = None, only: list[int] | None = None, protocol: str = "torrent") -> list[dict]:
        """Results: title, source, size, seeds, leeches, date, magnet and url."""
        raise ConnectorError("This app can't search.")


class Subtitles(Connector):
    @abc.abstractmethod
    async def wanted(self, limit: int = 50) -> dict: ...
    @abc.abstractmethod
    async def fetch(self, item: dict[str, Any]) -> None: ...

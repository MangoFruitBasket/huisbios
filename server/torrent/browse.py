"""Your indexers, and finding torrents with them."""
from __future__ import annotations

import asyncio
import base64
import ipaddress
import secrets
import time
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime
from urllib.parse import urlencode, urljoin, urlsplit, urlunsplit

import httpx

from ..connectors import ConnectorError
from ..hub import Hub
from ..sites import Sites
from ..usenet.client import Usenet
from .vpn import Vpn

ATTR = ("{http://torznab.com/schemas/2015/feed}attr", "{http://www.newznab.com/DTD/2010/feeds/attributes/}attr")
MAX_ANSWER = 20 * 1024 * 1024
CATEGORIES = {"films": 2000, "audio": 3000, "software": 4000, "series": 5000, "books": 7000, "games": 1000, "other": 8000}


def at_home(url: str) -> bool:
    """Is this on your own network? Those can't be reached through the VPN."""
    host = urlsplit(url).hostname or ""
    try:
        return ipaddress.ip_address(host).is_private
    except ValueError:
        return "." not in host


def number(x) -> int | None:
    try:
        return int(float(x))
    except (TypeError, ValueError):
        return None


def parse_feed(data: bytes) -> list[dict]:
    if b"<!DOCTYPE" in data[:2000].upper() or b"<!ENTITY" in data.upper():
        raise ConnectorError("This address doesn't give a feed.")
    try:
        root = ET.fromstring(data)
    except ET.ParseError:
        raise ConnectorError("This address doesn't give a feed.") from None
    if root.tag == "error":
        raise ConnectorError("The indexer says: " + root.get("description", "error")[:200])
    out = []
    for i in root.iter("item"):
        attr = {a.get("name"): a.get("value") for tag in ATTR for a in i.iter(tag)}
        enclosure = i.find("enclosure")
        links = [attr.get("magneturl"), enclosure.get("url") if enclosure is not None else None, i.findtext("link"), i.findtext("guid")]
        links = [x.strip() for x in links if x and x.strip().startswith(("magnet:", "http://", "https://"))]
        magnet = next((x for x in links if x.startswith("magnet:")), None)
        if not magnet and attr.get("infohash"):
            magnet = "magnet:?xt=urn:btih:" + attr["infohash"]
        web = next((x for x in links if not x.startswith("magnet:")), None)
        if not (magnet or web):
            continue
        try:
            date = parsedate_to_datetime(i.findtext("pubDate", "")).isoformat()
        except (ValueError, TypeError):
            date = None
        seeds, peers = number(attr.get("seeders")), number(attr.get("peers"))
        out.append({"guid": (i.findtext("guid") or "").strip(), "title": (i.findtext("title") or "Untitled").strip()[:400], "magnet": magnet, "url": web, "date": date, "seeds": seeds,
                    "leeches": max(peers - (seeds or 0), 0) if peers is not None else None, "grabs": number(attr.get("grabs")),
                    "locked": (attr.get("password") or "0") not in ("0", ""),
                    "subs": [a.get("value", "") for tag in ATTR for a in i.iter(tag) if a.get("name") == "subs"],
                    "imdb": (attr.get("imdb") or attr.get("imdbid") or "").strip(),
                    "size": number(attr.get("size")) or number(i.findtext("size")) or number(enclosure.get("length") if enclosure is not None else None) or 0})
    return out


def add_query(url: str, **extra) -> str:
    p = urlsplit(url)
    return urlunsplit(p._replace(query="&".join(x for x in (p.query, urlencode(extra)) if x)))


class Browser:
    """Your indexers. They are stored in Huisbios.

    kind: rss, torznab or newznab talk to the site directly. "site" reads the pages of a site without
    a feed (see sites.py). "prowlarr" is a bridge for what only Prowlarr can read.
    """

    def __init__(self, hub: Hub, vpn: Vpn, usenet: Usenet):
        self.hub, self.vpn, self.usenet = hub, vpn, usenet
        self.found: dict[str, tuple[float, dict]] = {}      # links can contain keys, so the browser only gets a ticket
        self.coming_in = asyncio.Lock()
        self.sites = Sites(hub.store, self.fetch)

    # the list
    def indexers(self) -> list[dict]:
        return self.hub.store.get("indexers", [])

    def store(self, rows: list[dict]) -> None:
        self.hub.store.put("indexers", rows)

    def one(self, id: str) -> dict:
        found = next((x for x in self.indexers() if x["id"] == id), None)
        if not found:
            raise ConnectorError("This indexer no longer exists.")
        return found

    @staticmethod
    def public(x: dict) -> dict:
        """Addresses can contain keys, so only the host name leaves the server."""
        return {k: x.get(k) for k in ("id", "name", "protocol", "kind", "on", "vpn")} | {
            "host": urlsplit(x.get("url") or "").hostname, "home": bool(x.get("url")) and at_home(x["url"]),
            "direct": x["kind"] != "prowlarr", "suggest": (x.get("suggest") or "") if x["kind"] == "prowlarr" else ""}

    async def bring_in(self) -> int:
        """Copies the indexers from Prowlarr. Ones that are already here stay as you set them."""
        rows = self.indexers()
        known = {x.get("prowlarr_id") for x in rows}
        new = [x for x in await self.hub.use("indexers").details() if x["prowlarr_id"] not in known]
        self.store([*self.indexers(), *({"id": secrets.token_hex(4), "kind": "prowlarr", "vpn": False} | x for x in new)])
        self.hub.store.put("indexers_brought_in", True)
        return len(new)

    async def first_time(self) -> str:
        """Once Prowlarr is connected its indexers come in by themselves, one time. Returns a problem, if any."""
        async with self.coming_in:
            if self.hub.config("indexers") and not self.hub.store.get("indexers_brought_in"):
                try:
                    await self.bring_in()
                except ConnectorError as e:
                    return str(e)
        return ""

    async def fetch(self, url: str, vpn: bool, headers: dict) -> bytes:
        return base64.b64decode((await self.open(url, vpn, headers)).get("data", ""))

    async def put_site(self, site: str, url: str, vpn: bool) -> None:
        """Adds a site from the list, after reading its latest page as a test."""
        d = next((d for d in await self.sites.listing() if d["id"] == site), None)
        if not d or url not in d["links"]:
            raise ConnectorError("This site is not in the list.")
        if not await self.sites.search(site, url, vpn, "", None) and not await self.sites.search(site, url, vpn, str(time.localtime().tm_year), None):
            raise ConnectorError("The site answered, but there were no torrents to read on it. Try another address, or another site.")
        # what came in through Prowlarr for the same site isn't needed any more
        rows = [r for r in self.indexers() if r.get("site") != site and not (r["kind"] == "prowlarr" and r["name"].casefold() == d["name"].casefold())]
        self.store([*rows, {"id": secrets.token_hex(4), "name": d["name"], "protocol": "torrent", "kind": "site", "site": site, "url": url, "vpn": vpn, "on": True}])

    async def test(self, x: dict) -> dict:
        """Tries the address as given and with /api behind it, and returns the version that works."""
        if x["kind"] == "rss":
            parse_feed(await self.read(x, x["url"]))
            return x
        p = urlsplit(x["url"])
        longer = urlunsplit(p._replace(path=p.path.rstrip("/") + "/api"))
        options = [x["url"]] if p.path.rstrip("/").endswith("/api") else [longer, x["url"]]
        problem = None
        for url in options:
            try:
                key = {"apikey": x["api_key"]} if x.get("api_key") else {}
                answer = await self.read(x, add_query(url, t="caps", **key))
                if b"<caps" not in answer[:5000]:
                    raise ConnectorError("This address doesn't answer like an indexer. Check the address and the type.")
                parse_feed(await self.read(x, add_query(url, t="search", q="", limit=1, **key)))     # caps often works without a key
                return x | {"url": url}
            except ConnectorError as e:
                problem = problem or e
        raise problem

    async def put(self, x: dict, id: str | None = None) -> None:
        x = x | {"vpn": x["vpn"] and not at_home(x["url"]), "protocol": "usenet" if x["kind"] == "newznab" else "torrent"}
        old = self.one(id) if id else {"id": secrets.token_hex(4)}
        x = {"on": True} | await self.test(x) | {"id": old["id"], "prowlarr_id": old.get("prowlarr_id")}
        rows = self.indexers()
        self.store([x if r["id"] == id else r for r in rows] if id else [*rows, x])

    def change(self, id: str, **what) -> None:
        x = self.one(id)
        if what.get("vpn") and x["kind"] == "prowlarr":
            raise ConnectorError("Prowlarr connects to this site itself, so Thuisbios can't send it through the VPN.")
        if what.get("vpn") and at_home(x["url"]):
            raise ConnectorError("This indexer is on your own network, which the VPN can't reach.")
        self.store([r | what if r["id"] == id else r for r in self.indexers()])

    def remove(self, id: str) -> None:
        self.store([r for r in self.indexers() if r["id"] != id])

    # reading
    async def open(self, url: str, vpn: bool, headers: dict | None = None) -> dict:
        """Through the VPN when that was chosen. If the VPN is off this fails: it never falls back."""
        for _ in range(6):
            if url.startswith("magnet:"):
                return {"magnet": url}
            if vpn and not at_home(url):
                return await self.vpn.ask_outside("POST", "/fetch", json={"url": url, "headers": headers or {}})
            try:
                async with httpx.AsyncClient(timeout=60, trust_env=False, headers={"user-agent": "Mozilla/5.0 Huisbios"} | (headers or {})) as web:
                    async with web.stream("GET", url) as r:
                        if r.is_redirect:
                            target = urljoin(url, r.headers.get("location", ""))
                            if not target.startswith(("magnet:", "http://", "https://")) or at_home(target) and not at_home(url):
                                raise ConnectorError("This address points to another one that can't be used.")
                            url = target
                            continue
                        if r.status_code in (401, 403):
                            raise ConnectorError("The indexer rejected the login or API key.")
                        if r.status_code >= 400:
                            raise ConnectorError(f"The indexer answered with error {r.status_code}.")
                        data = bytearray()
                        async for part in r.aiter_bytes():
                            data += part
                            if len(data) > MAX_ANSWER:
                                raise ConnectorError("The answer is too large.")
                        return {"data": base64.b64encode(data).decode()}
            except (httpx.HTTPError, httpx.InvalidURL):
                raise ConnectorError("This address can't be reached.") from None
        raise ConnectorError("The address keeps redirecting.")

    async def read(self, x: dict, url: str) -> bytes:
        return base64.b64decode((await self.open(url, x["vpn"])).get("data", ""))

    async def newest(self, x: dict, category: str, offset: int = 0) -> tuple[list[dict], bool]:
        """The latest uploads of one indexer, and whether it can give the ones before those."""
        if x["kind"] == "prowlarr":
            rows = await self.hub.use("indexers").search("", CATEGORIES[category], [x["prowlarr_id"]], x["protocol"])
        else:
            rows = await self.search_one(x, "", CATEGORIES[category], offset)
        return [r | {"protocol": x["protocol"]} for r in rows], x["kind"] in ("newznab", "torznab")

    async def search_one(self, x: dict, query: str, category: int | None, offset: int | None = None) -> list[dict]:
        if x["kind"] == "rss":
            words = query.casefold().split()
            rows = [r for r in parse_feed(await self.read(x, x["url"])) if all(w in r["title"].casefold() for w in words)]
        elif x["kind"] == "site":
            rows = await self.sites.search(x["site"], x["url"], x["vpn"], query, category)
            # a page on the internet may not make Huisbios open something on your own network
            rows = [r | {"site": x["site"], "home": x["url"]} for r in rows if not r["url"] or at_home(x["url"]) or not at_home(r["url"]) or r["magnet"]]
        else:
            # extended: everything the indexer knows of an upload, such as its subtitles
            extra = {"t": "search", "q": query} | ({"cat": category} if category else {}) | ({"apikey": x["api_key"]} if x.get("api_key") else {}) | {"extended": 1} | ({"limit": 100, "offset": offset} if offset is not None else {})
            rows = parse_feed(await self.read(x, add_query(x["url"], **extra)))
        return [r | {"source": x["name"], "vpn": x["vpn"]} for r in rows]

    async def find(self, source: str, query: str, category: str, protocol: str = "torrent") -> tuple[list[dict], list[str]]:
        number_ = CATEGORIES.get(category)
        chosen = [x for x in self.indexers() if x["protocol"] == protocol and (x["on"] if source == "all" else x["id"] == source)]
        if not chosen:
            raise ConnectorError("There is no indexer to search. Add one, or turn one on, under Indexers.")
        jobs, names = [], []
        for x in chosen:
            if x["kind"] != "prowlarr":
                jobs.append(self.search_one(x, query, number_))
                names.append(x["name"])
        bridge = [x["prowlarr_id"] for x in chosen if x["kind"] == "prowlarr"]
        if bridge:
            async def through_prowlarr():
                return await self.hub.use("indexers").search(query, number_, bridge, protocol)
            jobs.append(through_prowlarr())
            names.append("Prowlarr")
        rows, errors = [], []
        for name, r in zip(names, await asyncio.gather(*jobs, return_exceptions=True)):
            if isinstance(r, ConnectorError):
                errors.append(f"{name}: {r}")
            elif isinstance(r, BaseException):
                raise r
            else:
                rows += [x | {"protocol": protocol} for x in r]
        if query and protocol == "torrent":
            rows.sort(key=lambda r: -(r["seeds"] or 0))
        else:
            rows.sort(key=lambda r: r["date"] or "", reverse=True)
        return rows, errors

    async def browse(self, source: str, query: str, category: str, protocol: str = "torrent") -> dict:
        """For the screen: links stay here, the page gets tickets."""
        rows, errors = await self.find(source, query, category, protocol)
        now = time.monotonic()
        self.found = {k: v for k, v in self.found.items() if v[0] > now}
        return {"items": [{k: r.get(k) for k in ("title", "source", "size", "seeds", "leeches", "date", "grabs", "locked")} | {"ticket": self.ticket(r)} for r in rows[:300]], "errors": errors}

    def ticket(self, row: dict) -> str:
        ticket = secrets.token_urlsafe(9)
        self.found[ticket] = (time.monotonic() + 3600, row)
        return ticket

    def result(self, ticket: str, protocol: str) -> dict:
        hit = self.found.get(ticket)
        if not hit or hit[1]["protocol"] != protocol:
            raise ConnectorError("This result is too old. Search again.")
        return hit[1]

    async def nzb(self, ticket: str) -> tuple[str, str]:
        r = self.result(ticket, "usenet")
        return await self.nzb_of(r), r["title"]

    async def nzb_of(self, r: dict) -> str:
        """The NZB file behind a result."""
        got = await self.open(r["url"], r.get("vpn", False)) if r.get("url") else {}
        if not got.get("data"):
            raise ConnectorError("This result has no download link.")
        return got["data"]

    async def add(self, ticket: str) -> str:
        got = await self.torrent_of(self.result(ticket, "torrent"))
        return await self.start(magnet=got.get("magnet"), file=got.get("data"))

    async def torrent_of(self, r: dict) -> dict:
        """The magnet link or torrent file behind a result."""
        got = {"magnet": r["magnet"]} if r.get("magnet") else None
        if r.get("url") and not (r.get("site") and got):       # a site's magnet link is enough
            try:
                url = await self.sites.link(r["site"], r["home"], r.get("vpn", True), r["url"]) if r.get("site") else r["url"]
                if r.get("site") and not url.startswith("magnet:") and at_home(url) and not at_home(r["home"]):
                    raise ConnectorError("This result points to an address that can't be used.")
                got = await self.open(url, r.get("vpn", True))
            except ConnectorError:
                if not got:
                    raise
        if not got:
            raise ConnectorError("This result has no download link.")
        return got

    async def start(self, magnet: str | None = None, file: str | None = None) -> str:
        """Added by hand, so it goes to Manual downloads."""
        body = {"place": "manual"} | ({"magnet": magnet} if magnet else {"file": file})
        return (await self.vpn.ask("POST", "/torrents", json=body))["hash"]

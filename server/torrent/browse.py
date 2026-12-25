"""Finding torrents: through Prowlarr, and through RSS or Torznab feeds of your own."""
from __future__ import annotations

import base64
import ipaddress
import secrets
import time
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime
from urllib.parse import urlencode, urlsplit, urlunsplit

import httpx

from ..connectors import ConnectorError
from ..hub import Hub
from .vpn import Vpn

TORZNAB = "{http://torznab.com/schemas/2015/feed}attr"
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
        raise ConnectorError("The feed says: " + root.get("description", "error")[:200])
    out = []
    for i in root.iter("item"):
        attr = {a.get("name"): a.get("value") for a in i.iter(TORZNAB)}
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
        out.append({"title": (i.findtext("title") or "Untitled").strip()[:400], "magnet": magnet, "url": web, "date": date, "seeds": seeds,
                    "leeches": max(peers - (seeds or 0), 0) if peers is not None else None,
                    "size": number(attr.get("size")) or number(i.findtext("size")) or number(enclosure.get("length") if enclosure is not None else None) or 0})
    return out


class Browser:
    def __init__(self, hub: Hub, vpn: Vpn):
        self.hub, self.vpn = hub, vpn
        self.found: dict[str, tuple[float, dict]] = {}      # links can contain keys, so the browser only gets a ticket

    def feeds(self) -> list[dict]:
        return self.hub.store.get("feeds", [])

    async def open(self, url: str) -> dict:
        """Your own network directly, everything else only through the VPN."""
        if not at_home(url):
            return await self.vpn.ask("POST", "/fetch", json={"url": url})
        try:
            async with httpx.AsyncClient(timeout=60, trust_env=False) as web:
                r = await web.get(url)
        except (httpx.HTTPError, httpx.InvalidURL):
            raise ConnectorError("This address can't be reached.") from None
        if r.is_redirect:
            target = r.headers["location"]
            if target.startswith("magnet:"):
                return {"magnet": target}
            if target.startswith(("http://", "https://")) and not at_home(target):
                return await self.vpn.ask("POST", "/fetch", json={"url": target})
            raise ConnectorError("This address points to another one that can't be used.")
        if r.status_code >= 400:
            raise ConnectorError(f"The address answered with error {r.status_code}.")
        return {"data": base64.b64encode(r.content).decode()}

    async def browse(self, source: str, query: str, category: str) -> list[dict]:
        number_ = CATEGORIES.get(category)
        if source == "prowlarr":
            rows = await self.hub.use("indexers").search(query, number_)
        else:
            feed = next((f for f in self.feeds() if f["id"] == source), None)
            if not feed:
                raise ConnectorError("This feed no longer exists.")
            url = feed["url"]
            if feed["kind"] == "torznab":
                p = urlsplit(url)
                extra = {"t": "search", "q": query} | ({"cat": number_} if number_ else {})
                url = urlunsplit(p._replace(query="&".join(x for x in (p.query, urlencode(extra)) if x)))
            rows = parse_feed(base64.b64decode((await self.open(url)).get("data", "")))
            if feed["kind"] == "rss" and query:
                words = query.casefold().split()
                rows = [r for r in rows if all(w in r["title"].casefold() for w in words)]
            rows = [r | {"source": feed["name"]} for r in rows]
        now = time.monotonic()
        self.found = {k: v for k, v in self.found.items() if v[0] > now}
        out = []
        for r in rows[:300]:
            ticket = secrets.token_urlsafe(9)
            self.found[ticket] = (now + 3600, r)
            out.append({k: r.get(k) for k in ("title", "source", "size", "seeds", "leeches", "date")} | {"ticket": ticket})
        return out

    async def add(self, ticket: str) -> str:
        hit = self.found.get(ticket)
        if not hit:
            raise ConnectorError("This result is too old. Search again.")
        r = hit[1]
        got = {"magnet": r["magnet"]} if r.get("magnet") else None
        if r.get("url"):
            try:
                got = await self.open(r["url"])
            except ConnectorError:
                if not got:
                    raise
        if not got:
            raise ConnectorError("This result has no download link.")
        return await self.start(magnet=got.get("magnet"), file=got.get("data"))

    async def start(self, magnet: str | None = None, file: str | None = None) -> str:
        """Added by hand, so it goes to Manual downloads."""
        body = {"place": "manual"} | ({"magnet": magnet} if magnet else {"file": file})
        return (await self.vpn.ask("POST", "/torrents", json=body))["hash"]

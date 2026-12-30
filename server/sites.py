"""Reads torrent sites that have no feed, by the public site descriptions of the Prowlarr project.

A description (https://github.com/Prowlarr/Indexers) says which page to open and where on it the
title, size and link are. They are not part of Huisbios: your own server downloads them, and renews
them every day. The way they are applied follows Prowlarr's own code (GPL-3.0).

Only public sites without a login. A site that asks visitors to prove that they are human can't be
read, and Huisbios doesn't try to get around that.
"""
from __future__ import annotations

import asyncio
import base64
import html
import io
import json
import os
import re as plain
import time
import unicodedata
import warnings
import zipfile
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from urllib.parse import parse_qs, quote, quote_plus, unquote_plus, urlencode, urljoin, urlsplit

import regex
import soupsieve
import yaml
from bs4 import BeautifulSoup
from dateutil import parser as dates

from .connectors import ConnectorError

SOURCES = os.environ.get("SITE_LISTS", "https://indexers.prowlarr.com/master/12/package.zip https://codeload.github.com/Prowlarr/Indexers/zip/refs/heads/master").split()
DAY = 86400
GROUPS = {2000: "Movies", 3000: "Audio", 4000: "PC", 5000: "TV", 7000: "Books", 1000: "Console", 8000: "Other"}
OPTIONAL = {"imdb", "imdbid", "tmdbid", "rageid", "tvdbid", "tvmazeid", "traktid", "doubanid", "poster", "banner", "description", "genre"}
# help to find other people for a torrent of which a site only gives the number; public ones Prowlarr uses too
TRACKERS = "".join("&tr=" + quote(t, safe="") for t in ("udp://tracker.opentrackr.org:1337/announce", "udp://open.demonii.com:1337/announce", "udp://open.stealth.si:80/announce",
                                                        "udp://tracker.torrent.eu.org:451/announce", "udp://exodus.desync.com:6969/announce", "udp://explodie.org:6969/announce"))
BLOCKED = "This site only lets people in, not programs, so Thuisbios can't read it."
# Only what is on the page that asks whether you are human. Cloudflare also puts a script from /cdn-cgi/challenge-platform in
# every normal page: with that in this list, each search that found nothing looked like a site that keeps programs out.
HUMAN = (b"_cf_chl_opt", b"/orchestrate/", b"cf-turnstile", b"g-recaptcha", b"h-captcha", b"ddos-guard/js-challenge")
warnings.filterwarnings("ignore", module="bs4")


class Miss(Exception):
    """A selector found nothing."""


# ---- the descriptions
@lru_cache(200)
def load(text: str) -> dict:
    d = yaml.load(text, yaml.BaseLoader)        # every value stays text, as the descriptions mean them
    s = d["search"]
    s["paths"] = [{"path": p} if isinstance(p, str) else p for p in s.get("paths") or [{"path": s.get("path", "")}]]
    return d


def usable(d: dict) -> bool:
    kinds = {x.get("type") for x in d.get("settings") or []}
    return (d.get("type") == "public" and not d.get("login") and not kinds & {"info_cookie", "cardigannCaptcha", "password"} and bool(d.get("links")) and "search" in d
            and not any("post" in (p.get("method") or "") for p in d["search"].get("paths") or []) and not (d.get("download") or {}).get("before"))


def readable(d: dict) -> bool:
    """Leaves out the few that use selectors we don't have."""
    if any((p.get("response") or {}).get("type") == "json" for p in d["search"]["paths"]):
        return True
    fields = [d["search"]["rows"], *d["search"]["fields"].values(), *((d.get("download") or {}).get("selectors") or [])]
    try:
        for f in fields:
            for s in (f.get("selector"), f.get("remove"), *(k for k in f.get("case") or {} if k != "*")):
                if s:
                    s = css(plain.sub(r"{{.*?}}", "", s))
                    soupsieve.compile(s[5:].strip() or "*" if s.startswith(":root") else s)
    except soupsieve.SelectorSyntaxError:
        return False
    return True


def unpack(data: bytes) -> dict[str, str]:
    """The usable descriptions in the archive; the highest version of each."""
    found: dict[str, tuple[int, str]] = {}
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        for i in z.infolist():
            if not i.filename.endswith(".yml") or i.file_size > 500_000 or len(found) > 3000:
                continue
            version = plain.search(r"/v(\d+)/", "/" + i.filename)
            text = z.read(i).decode("utf-8", "replace")
            if not plain.search(r"^type:\s*[\"']?public", text, plain.M):
                continue            # most are private; reading those takes seconds
            try:
                d = load(text)
                if usable(d) and readable(d) and (int(version[1]) if version else 0) >= found.get(d["id"], (-1, ""))[0]:
                    found[d["id"]] = (int(version[1]) if version else 0, text)
            except (yaml.YAMLError, KeyError, TypeError, AttributeError):
                continue
    return {k: v[1] for k, v in found.items()}


class Sites:
    def __init__(self, store, fetch):
        """fetch(url, vpn, headers) gives the bytes of a page."""
        self.store, self.fetch = store, fetch
        self.kept: dict | None = None
        self.lock, self.turns, self.last = asyncio.Lock(), {}, {}

    def known(self) -> dict:
        if self.kept is None:
            self.kept = self.store.get("sites", {"at": 0, "rows": {}})
        return self.kept

    async def renew(self) -> None:
        async with self.lock:
            k = self.known()
            if time.time() - k["at"] < DAY or time.monotonic() - self.last.get("", -1e9) < 3600 and k["rows"]:
                return
            self.last[""] = time.monotonic()
            for url in SOURCES:
                try:
                    rows = await asyncio.to_thread(unpack, await self.fetch(url, False, {}))
                except (ConnectorError, zipfile.BadZipFile, OSError):
                    continue
                if rows:
                    self.kept = {"at": time.time(), "rows": rows}
                    self.store.put("sites", self.kept)
                    return
            if not k["rows"]:
                raise ConnectorError("The list of sites can't be downloaded right now. Try again later.")

    async def listing(self) -> list[dict]:
        await self.renew()
        out = []
        for d in map(load, self.known()["rows"].values()):
            out.append({"id": d["id"], "name": d["name"], "description": d.get("description", ""), "language": d.get("language", ""), "links": d["links"][:30],
                        "guarded": any(x.get("type") == "info_flaresolverr" for x in d.get("settings") or [])})
        return sorted(out, key=lambda x: x["name"].casefold())

    async def site(self, id: str, link: str) -> Site:
        try:
            await self.renew()
        except ConnectorError:
            pass
        text = self.known()["rows"].get(id)
        if not text:
            raise ConnectorError("There is no description of this site any more, so it can't be read.")
        return Site(load(text), link)

    async def page(self, site: Site, url: str, vpn: bool) -> bytes:
        """One page at a time, with the pause between them that the site asks for."""
        if urlsplit(url).scheme not in ("http", "https"):
            raise ConnectorError("This site points to an address that can't be opened.")
        async with self.turns.setdefault(site.id, asyncio.Lock()):
            await asyncio.sleep(max(0, self.last.get(site.id, -1e9) + site.pause - time.monotonic()))
            try:
                data = await self.fetch(url, vpn, site.headers())
            except ConnectorError as e:
                if any(x in str(e) for x in ("rejected the login", "error 403", "error 503", "error 429")):
                    raise ConnectorError(BLOCKED) from None
                raise
            finally:
                self.last[site.id] = time.monotonic()
        return data

    async def search(self, id: str, link: str, vpn: bool, query: str, category: int | None) -> list[dict]:
        site, rows, seen = await self.site(id, link), [], set()
        for url, kind, variables in site.requests(query, category):
            data = await self.page(site, url, vpn)
            found = await asyncio.to_thread(site.read, data, kind, variables, url)
            if not found and any(x in data for x in HUMAN):
                raise ConnectorError(BLOCKED)
            for r in found:
                key = r["magnet"] or r["url"]
                if key not in seen and site.fits(r, query, category):
                    seen.add(key)
                    rows.append({k: v for k, v in r.items() if k != "groups"})
        return rows

    async def link(self, id: str, link: str, vpn: bool, url: str) -> str:
        """Some sites only have the download link on the page of the torrent itself."""
        site = await self.site(id, link)
        if not site.d.get("download") or url.startswith("magnet:"):
            return url
        data = await self.page(site, url, vpn)
        return await asyncio.to_thread(site.download, data, url)


# ---- applying one
class Site:
    def __init__(self, d: dict, link: str):
        self.d, self.id = d, d["id"]
        # an address the list has dropped is replaced by the first one that works now
        self.home = link if link in d["links"] else d["links"][0]
        self.encoding = d.get("encoding") or "UTF-8"
        try:
            self.pause = min(max(float(d.get("requestDelay") or 2), 1), 10)
        except ValueError:
            self.pause = 2
        self.groups: dict[str, set[str]] = {}
        caps = d.get("caps") or {}
        for id, cat in [*(caps.get("categories") or {}).items(), *((m["id"], m.get("cat")) for m in caps.get("categorymappings") or [])]:
            if cat:
                self.groups.setdefault(id, set()).add(cat.split("/")[0])
        self.usual = [m["id"] for m in caps.get("categorymappings") or [] if m.get("default") == "true"]

    def base(self) -> dict:
        v = {".Config.sitelink": self.home, ".True": "True", ".False": None, ".Today.Year": str(datetime.now().year)}
        for s in self.d.get("settings") or []:
            kind, value = s.get("type"), s.get("default")
            if kind == "checkbox":
                value = ".True" if (value or "").lower() == "true" else None
            elif kind == "select" and value not in (s.get("options") or {}):
                value = next(iter(sorted(s.get("options") or {})), None)
            v[f".Config.{s['name']}"] = value
        return v

    def headers(self) -> dict[str, str]:
        out = {}
        for k, v in (self.d["search"].get("headers") or {}).items():
            v = fill(v[0] if isinstance(v, list) else v, self.base())
            if k.lower() in ("accept", "accept-language", "referer", "x-requested-with", "user-agent", "authorization") and "\n" not in v:
                out[k.lower()] = v
        return out

    def requests(self, query: str, category: int | None):
        s, v = self.d["search"], self.base()
        group = GROUPS.get(category)
        ids = [i for i, g in self.groups.items() if group in g] if category else self.usual
        if category and not ids:
            return                      # this site doesn't have that kind
        v |= {".Query.Q": query, ".Query.Keywords": query, ".Query.Type": "search", ".Categories": ids}
        v[".Keywords"] = filters(query, s.get("keywordsfilters"), v)
        done = set()
        for p in s["paths"]:
            v[".Categories"] = ids
            if (only := p.get("categories")) and ids:
                both = [i for i in ids if i in only]
                if bool(both) == (only[0] == "!"):
                    continue
                v[".Categories"] = both if only[0] != "!" else [i for i in ids if i not in only]
            code = lambda x: quote_plus(x or "", encoding=self.encoding, errors="replace")
            url = urljoin(self.home, fill(p.get("path", ""), v, code).replace("+", "%20"))
            pairs = []
            for inputs in ((s.get("inputs") if p.get("inheritinputs") != "false" else None), p.get("inputs")):
                for k, x in (inputs or {}).items():
                    if k == "$raw":
                        pairs += [tuple(unquote_plus(y) for y in (part + "=").split("=")[:2]) for part in fill(x, v, code).split("&") if part.split("=")[0]]
                    elif (value := fill(x, v)) and value.strip() or s.get("allowEmptyInputs") == "true":
                        pairs.append((k, value or ""))
            if pairs:
                url += ("&" if "?" in url else "?") + urlencode(pairs, encoding=self.encoding, errors="replace")
            url = url.replace(" ", "%20")
            if url not in done:
                done.add(url)
                yield url, (p.get("response") or {}).get("type") or "html", dict(v)

    def fits(self, r: dict, query: str, category: int | None) -> bool:
        if category and r["groups"] and GROUPS.get(category) not in r["groups"]:
            return False
        if any(f.get("name") == "andmatch" for f in self.d["search"]["rows"].get("filters") or []):
            title = r["title"].casefold()
            return all(w in title for w in plain.findall(r"\w+", query.casefold()))
        return True

    # reading
    def read(self, data: bytes, kind: str, v: dict, url: str) -> list[dict]:
        text = data.decode(self.encoding, "replace") if kind != "xml" else data
        try:
            rows = self.json_rows(text, v) if kind == "json" else self.page_rows(text, kind, v)
        except (ValueError, KeyError, TypeError) as e:
            raise ConnectorError("The site gave an answer that can't be read. It may have changed.") from e
        out = []
        for row, parent in rows:
            try:
                r = self.row(row, parent, dict(v), url)
            except (Miss, ValueError, KeyError, TypeError, IndexError, AttributeError, TimeoutError, OverflowError):
                continue
            if r:
                out.append(r)
        return out

    def json_rows(self, text: str, v: dict):
        doc, rows = json.loads(text), self.d["search"]["rows"]
        if rows.get("count"):
            try:
                if int(self.json_value(rows["count"], doc, v)) < 1:
                    return []
            except (Miss, ValueError):
                pass
        chosen = fill(rows["selector"], v)
        path = chosen.split(":")[0]
        found = token(doc, path)
        if not isinstance(found, list):
            return []
        out = []
        for x in found:
            if not json_match(x, chosen[len(path):]):
                continue
            if at := rows.get("attribute"):
                inner = token(x, at)
                out += [(y, x) for y in (inner if isinstance(inner, list) else [inner] if inner else [])]
            else:
                out.append((x, x))
        return out

    def page_rows(self, text, kind: str, v: dict):
        s = self.d["search"]
        if kind == "xml":
            if b"<!ENTITY" in text.upper():
                return []
            soup = BeautifulSoup(text, "xml")
        else:
            if s.get("preprocessingfilters"):
                text = filters(text, s["preprocessingfilters"], v)
            soup = BeautifulSoup(text, "html5lib")
        rows = soupsieve.select(css(fill(s["rows"]["selector"], v)), soup)
        after = int(s["rows"].get("after") or 0)
        if after:
            whole = []
            for i in range(0, len(rows) - after, after + 1):
                for extra in rows[i + 1:i + 1 + after]:
                    for node in list(extra.children):
                        rows[i].append(node)
                whole.append(rows[i])
            rows = whole
        return [(r, None) for r in rows]

    def row(self, row, parent, v: dict, url: str) -> dict | None:
        r = {"title": "", "size": 0, "seeds": None, "leeches": None, "date": None, "grabs": None, "magnet": None, "url": None, "groups": set(), "locked": False}
        infohash = None
        for key, field in self.d["search"]["fields"].items():
            name, *how = key.split("|")
            loose = name in OPTIONAL or "optional" in how or field.get("optional") == "true"
            try:
                value = self.json_value(field, parent if (field.get("selector") or "").startswith("..") else row, v) if parent is not None else self.value(field, row, v)
                if loose and not (value or "").strip():
                    value = fill(field.get("default") or "", v)
                    if not value.strip():
                        v[".Result." + name] = None
                        continue
            except (Miss, ValueError, IndexError, KeyError, TypeError, AttributeError):
                value = fill(field.get("default") or "", v) if loose else ""
                if not value.strip():
                    v.setdefault(".Result." + name, None)
                    if loose:
                        v[".Result." + name] = None
                    continue
            value = value or ""
            if name == "title":
                r["title"] = value = (r["title"] + value if "append" in how else value)
            elif name in ("download", "magnet") and value:
                if value.startswith("magnet:"):
                    r["magnet"] = value
                else:
                    r["url"] = value = urljoin(url, value)
            elif name in ("details", "comments"):
                value = urljoin(url, value)
            elif name == "infohash":
                infohash = value
            elif name == "category":
                for id in value.split(","):
                    r["groups"] |= self.groups.get(id.strip(), set())
            elif name == "categorydesc":
                for m in (self.d.get("caps") or {}).get("categorymappings") or []:
                    if m.get("desc") in [x.strip() for x in value.split(",")] and m.get("cat"):
                        r["groups"].add(m["cat"].split("/")[0])
            elif name == "size":
                r["size"] = size(value)
                value = str(r["size"])
            elif name in ("seeders", "leechers", "grabs"):
                n = whole(value)
                r[{"seeders": "seeds", "leechers": "leeches"}.get(name, name)] = n if n < 5_000_000 else 0
                value = str(n)
            elif name == "date":
                try:
                    r["date"] = value = moment(value).astimezone(timezone.utc).isoformat()
                except (ValueError, OverflowError):
                    pass
            v[".Result." + name] = value
        if not r["magnet"] and infohash and plain.fullmatch(r"[0-9a-fA-F]{40}|[A-Za-z2-7]{32}", infohash.strip()):
            r["magnet"] = f"magnet:?xt=urn:btih:{infohash.strip()}&dn={quote(r['title'])}{TRACKERS}"
        r["title"] = " ".join(r["title"].split())[:400]
        if r["url"] and not r["url"].startswith(("http://", "https://")):
            r["url"] = None
        return r if r["title"] and (r["magnet"] or r["url"]) else None

    def value(self, f: dict, el, v: dict) -> str | None:
        if "text" in f:
            return filters(fill(f["text"], v), f.get("filters"), v)
        if s := f.get("selector"):
            s = css(fill(s, v))
            if s.startswith(":root"):
                top = [*el.parents][-2] if len([*el.parents]) > 1 else el
                el = soupsieve.select_one(s[5:].strip() or "*", top)
            elif not soupsieve.match(s, el):
                el = soupsieve.select_one(s, el)
            if el is None:
                raise Miss(s)
        if f.get("remove"):
            for x in soupsieve.select(css(f["remove"]), el):
                x.extract()
        if f.get("case"):
            hit = next((x for k, x in f["case"].items() if k == "*" or soupsieve.match(css(k), el) or soupsieve.select_one(css(k), el)), None)
            if hit is None:
                raise Miss("case")
            value = fill(hit, v)
        elif f.get("attribute"):
            value = el.get(f["attribute"])
            if value is None:
                raise Miss(f["attribute"])
            value = " ".join(value) if isinstance(value, list) else value
        else:
            value = el.get_text()
        return filters(value.strip(), f.get("filters"), v)

    @staticmethod
    def json_value(f: dict, obj, v: dict) -> str | None:
        if "text" in f:
            return filters(fill(f["text"], v), f.get("filters"), v)
        value = None
        if s := f.get("selector"):
            s = fill(s.lstrip("."), v)
            path = s.split(":")[0]
            found = token(obj, path)
            if found is None or not json_match(found, s[len(path):]):
                raise Miss(s)
            value = ",".join(map(plainly, found)) if isinstance(found, list) else plainly(found)
        if f.get("case"):
            hit = f["case"].get(value, f["case"].get("*"))
            if hit is None:
                raise Miss("case")
            value = fill(hit, v)
        return filters((value or "").strip(), f.get("filters"), v)

    def download(self, data: bytes, url: str) -> str:
        d, v = self.d["download"], self.base()
        p = urlsplit(url)
        v |= {".DownloadUri.AbsoluteUri": url, ".DownloadUri.AbsolutePath": p.path, ".DownloadUri.Host": p.hostname, ".DownloadUri.Query": "?" + p.query if p.query else "",
              ".DownloadUri.PathAndQuery": p.path + ("?" + p.query if p.query else "")} | {f".DownloadUri.Query.{k}": x[0] for k, x in parse_qs(p.query).items()}
        soup = BeautifulSoup(data.decode(self.encoding, "replace"), "html5lib")
        try:
            if d.get("infohash"):
                hash_, title = (self.value(d["infohash"][k], soup.html, v) for k in ("hash", "title"))
                if plain.fullmatch(r"[0-9a-fA-F]{40}|[A-Za-z2-7]{32}", hash_ or ""):
                    return f"magnet:?xt=urn:btih:{hash_}&dn={quote(title or '')}{TRACKERS}"
        except (Miss, ValueError, IndexError, KeyError, AttributeError):
            pass
        found = []
        for s in d.get("selectors") or []:
            try:
                if href := self.value(s, soup.html, v):
                    found.append(urljoin(url, href))
            except (Miss, ValueError, IndexError, KeyError, AttributeError):
                continue
        if not found:
            raise ConnectorError("The download link isn't on the page of this torrent.")
        return next((x for x in found if x.startswith("magnet:")), found[0])


# ---- selectors
@lru_cache(5000)
def css(s: str) -> str:
    """:contains() takes bare text in the descriptions; here that has to be quoted."""
    out, i = "", 0
    for m in plain.finditer(r":contains\(", s):
        if m.start() < i:
            continue
        depth, j, q = 1, m.end(), None
        while j < len(s) and depth:
            c = s[j]
            if q:
                q = None if c == q and s[j - 1] != "\\" else q
            elif c in "\"'":
                q = c
            else:
                depth += (c == "(") - (c == ")")
            j += 1
        inner = s[m.end():j - 1].strip()
        if inner[:1] not in ("'", '"'):
            inner = json.dumps(inner, ensure_ascii=False)
        out += s[i:m.start()] + f":-soup-contains({inner})"
        i = j
    return out + s[i:]


def token(obj, path: str):
    """The part of an answer that a path like data.movies[0].id points to."""
    for name, n in plain.findall(r"\$|([^.\[\]$]+)|\[(\d+)\]", path.strip()):
        if name:
            name = name.strip("'\"")
            obj = obj.get(name) if isinstance(obj, dict) else None
        elif n:
            obj = obj[int(n)] if isinstance(obj, list) and int(n) < len(obj) else None
        if obj is None:
            return None
    return obj


def json_match(obj, conditions: str) -> bool:
    for what, key in plain.findall(r":(.+?)\((.+?)\)(?=:|\Z)", conditions):
        if what == "contains":
            ok = key in plainly(obj)
        else:
            path = key.split(":")[0]
            part = token(obj, path)
            ok = part is not None and json_match(part, key[len(path):] + (")" if key.count("(") > key.count(")") else ""))
            ok = ok if what == "has" else not ok
        if not ok:
            return False
    return True


def plainly(x) -> str:
    return "" if x is None else str(x) if not isinstance(x, (dict, list)) else json.dumps(x, ensure_ascii=False)


# ---- templates
LOGIC = plain.compile(r'\b(and|or|eq|ne)((?:\s+(?:\(?\.[^)\s]+\)?|"[^"]*")){2,})')


def fill(text: str, v: dict, code=lambda x: x) -> str:
    """The small part of Go's templates that the descriptions use."""
    if not text or "{{" not in text:
        return text or ""
    text = plain.sub(r'{{\s*re_replace\s+(\..+?)\s+"(.*?)"\s+"(.*?)"\s*}}', lambda m: code(swap(m[2], m[3], v.get(m[1]) or "")), text)
    text = plain.sub(r'{{\s*join\s+(\..+?)\s+"(.*?)"\s*}}', lambda m: code(m[2].join(v.get(m[1]) or [])), text)

    def has(name: str) -> bool:
        x = ".True" if name == ".True" else None if name == ".False" else v.get(name)
        return bool(x.strip() if isinstance(x, str) else x)
    for _ in range(200):
        m = LOGIC.search(text)
        if not m:
            break
        words = [w if w.startswith('"') else w.strip("()") for w in plain.findall(r'"[^"]*"|\(?\.[^)\s]+\)?', m[2])]
        end = m.end()
        if m[1] in ("and", "or"):
            names_ = [w for w in words if not w.startswith('"')]
            result = next((n for n in names_ if has(n) == (m[1] == "or")), names_[-1] if names_ else ".False")
        else:
            two = [w[1:-1] if w.startswith('"') else v.get(w) for w in words[:2]]
            result = ".True" if (two[0] == two[1]) == (m[1] == "eq") else ".False"
            if len(words) > 2:          # the rest belongs to the function around it
                parts = [*plain.finditer(r'"[^"]*"|\(?\.[^)\s]+\)?', m[2])]
                end = m.start(2) + parts[2].start()
                result += " "
        # brackets around a function go with it
        head, tail = text[:m.start()], text[end:]
        if head.endswith("(") and tail.lstrip().startswith(")"):
            head, tail = head[:-1], tail.lstrip()[1:]
        text = head + result + tail
    for _ in range(200):
        m = plain.search(r"{{\s*if\s+(\.\S+?)\s*}}((?:(?!{{\s*if\s).)*?){{\s*else\s*}}((?:(?!{{\s*if\s).)*?){{\s*end\s*}}", text, plain.S)
        if not m:
            break
        text = text[:m.start()] + (m[2] if has(m[1]) else m[3]) + text[m.end():]
    text = plain.sub(r"{{\s*range\s+(?:(\$\w+)\s*,\s*\$?\w+\s*:=\s*)?(\..+?)\s*}}(.*?){{\s*\.\s*}}(.*?){{\s*end\s*}}",
                     lambda m: "".join((m[3] + code(x) + m[4]).replace("{{" + (m[1] or "\0") + "}}", str(i)) for i, x in enumerate(v.get(m[2]) or [])), text)
    return plain.sub(r"{{\s*(\..+?)\s*}}", lambda m: code(x if isinstance(x := v.get(m[1]), str) else "" if x is None else str(x)), text)


# ---- filters
@lru_cache(2000)
def pattern(p: str):
    return regex.compile(plain.sub(r"\\p{Is([A-Z]\w+)}", r"\\p{Block=\1}", p).replace("(?<", "(?P<").replace("(?P<=", "(?<=").replace("(?P<!", "(?<!"))


def swap(p: str, by: str, text: str) -> str:
    by = plain.sub(r"\\", r"\\\\", by)
    by = plain.sub(r"\$(?:(\d+)|{(\w+)})", lambda m: rf"\g<{m[1] or m[2]}>", by)
    rx = pattern(p)
    # a group that doesn't exist stays as it is written
    by = plain.sub(r"\\g<(\d+)>", lambda m: m[0] if int(m[1]) <= rx.groups else "$" + m[1], by)
    return rx.sub(by, text, timeout=2)


def filters(x: str | None, rows: list | None, v: dict) -> str:
    x = x or ""
    for f in rows or []:
        name, a = f.get("name"), f.get("args")
        one = a[0] if isinstance(a, list) and a else a or ""
        if name == "re_replace":
            x = swap(a[0], fill(a[1], v), x)
        elif name == "replace":
            x = x.replace(a[0], fill(a[1], v)) if a[0] else x
        elif name == "regexp":
            m = pattern(one).search(x, timeout=2)
            x = (m[1] or "") if m and pattern(one).groups else ""
        elif name == "split":
            x = x.split(a[0][0])[int(a[1])]
        elif name == "trim":
            x = x.strip(one[0]) if one else x.strip()
        elif name == "prepend":
            x = fill(one, v) + x
        elif name == "append":
            x += fill(one, v)
        elif name == "tolower":
            x = x.lower()
        elif name == "toupper":
            x = x.upper()
        elif name == "querystring":
            x = parse_qs(urlsplit(x).query, keep_blank_values=True)[one][0]
        elif name == "urldecode":
            x = unquote_plus(x)
        elif name == "urlencode":
            x = quote_plus(x)
        elif name == "htmldecode":
            x = html.unescape(x)
        elif name == "htmlencode":
            x = html.escape(x)
        elif name == "base64decode":
            x = base64.urlsafe_b64decode(x.replace("+", "-").replace("/", "_") + "=" * (-len(x) % 4)).decode("utf-8", "replace")
        elif name == "base64encode":
            x = base64.urlsafe_b64encode(x.encode()).decode().rstrip("=")
        elif name in ("dateparse", "timeparse"):
            try:
                x = by_layout(x, one).isoformat()
            except ValueError:
                pass
        elif name in ("timeago", "reltime"):
            x = ago(x).isoformat()
        elif name == "fuzzytime":
            x = moment(x).isoformat()
        elif name == "validfilename":
            x = plain.sub(r'[\x00-\x1f<>:"/\\|?*]', "_", x)
        elif name == "diacritics":
            x = unicodedata.normalize("NFC", "".join(c for c in unicodedata.normalize("NFD", x) if unicodedata.category(c) != "Mn"))
        elif name == "validate":
            cut = lambda s: [w for w in plain.split(r'[, /)(.;\[\]"|:]+', s.lower()) if w]
            x = ", ".join(w for w in dict.fromkeys(cut(one)) if w in cut(x))
        elif name == "jsonjoinarray":
            x = a[1].join(map(plainly, token(json.loads(x), a[0]) or []))
    return x


# ---- numbers and dates
def number(x: str) -> float:
    n = "".join(c for c in x if c.isdigit() or c in ".,").replace(",", ".").strip(".")
    if n.count(".") > 1:
        head, _, tail = n.rpartition(".")
        n = head.replace(".", "") + "." + tail
    return float(n or 0)


def whole(x: str) -> int:
    return int("".join(c for c in x if c.isdigit()) or 0)


def size(x: str) -> int:
    unit = "".join(c for c in x if c.isalpha()).lower().replace("i", "")
    step = next((n for n, u in enumerate(("kb", "mb", "gb", "tb"), 1) if u in unit), 0)
    n = number(x)
    # "1,024.5 MB" has a comma for thousands
    if plain.search(r"\d,\d{3}(?:\.\d|\D|$)", x) and step:
        n = number(plain.sub(r",(?=\d{3})", "", x))
    return int(n * 1024 ** step)


def now() -> datetime:
    return datetime.now(timezone.utc)


UNITS = (("sec", "s", 1), ("min", "m", 60), ("hour", "h", 3600), ("hr", "h", 3600), ("day", "d", DAY), ("week", "w", 7 * DAY), ("wk", "w", 7 * DAY), ("month", "mo", 30 * DAY), ("year", "y", 365 * DAY))


def ago(x: str) -> datetime:
    x = x.lower()
    if "now" in x:
        return now()
    total, found = 0.0, False
    for n, unit in plain.findall(r"([\d.]+)\s*([^\d\s.]+)", x.replace(",", "").replace("ago", "").replace("and", "")):
        step = next((s for long, short, s in UNITS if unit == short or long in unit), None)
        if step is None:
            raise ValueError(x)
        total, found = total + number(n) * step, True
    if not found:
        raise ValueError(x)
    return now() - timedelta(seconds=total)


def moment(x: str) -> datetime:
    """Whatever way a site writes a date."""
    x = x.strip()
    if x.isdigit() and len(x) >= 9:
        return datetime.fromtimestamp(int(x[:10]), timezone.utc)
    low = x.lower()
    if "now" in low:
        return now()
    if plain.search(r"\bago\b", low):
        return ago(x)
    for word, days in (("today", 0), ("yesterday", 1), ("tomorrow", -1)):
        if m := plain.search(rf"\b{word}\b[\s,]*(?:at\b)?\s*", low):
            time_ = (low[:m.start()] + low[m.end():]).strip()
            t = dates.parse(time_).time() if time_ else datetime.min.time()
            return datetime.combine(now().date() - timedelta(days=days), t, timezone.utc)
    yearless = not plain.search(r"\b\d{4}\b|\d+[-/. ]\w+[-/. ']\d{2}\b", x)
    if plain.match(r"^\d{1,2}-\d{1,2}(\s|$)", x):
        yearless, x = True, f"{now().year}-{x}"
    d = dates.parse(x, default=now().replace(hour=0, minute=0, second=0, microsecond=0))
    d = d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    return d.replace(year=d.year - 1) if d > now() + timedelta(days=2) and yearless else d


LAYOUT = (("yyyy", "%Y"), ("yy", "%y"), ("MMMM", "%B"), ("MMM", "%b"), ("MM", "%m"), ("M", "%m"), ("dddd", "%A"), ("ddd", "%a"), ("dd", "%d"), ("d", "%d"), ("HH", "%H"), ("H", "%H"),
          ("hh", "%I"), ("h", "%I"), ("mm", "%M"), ("m", "%M"), ("ss", "%S"), ("s", "%S"), ("tt", "%p"), ("zzz", "%z"), ("zz", "%z"), ("'Z'", "Z"))
GO = (("2006", "yyyy"), ("06", "yy"), ("January", "MMMM"), ("Jan", "MMM"), ("01", "MM"), ("Monday", "dddd"), ("Mon", "ddd"), ("02", "dd"), ("2", "d"), ("05", "ss"), ("15", "HH"), ("03", "hh"),
      ("3", "h"), ("04", "mm"), ("4", "m"), ("5", "s"), ("1", "M"), ("PM", "tt"), ("pm", "tt"), ("-07:00", "zzz"), ("-0700", "zzz"), ("-07", "zz"), ("MST", "zz"))


def by_layout(x: str, layout: str) -> datetime:
    if not plain.search("[yhdHM]{1,4}", layout.replace("Monday", "").replace("Mon", "").replace("PM", "").replace("MST", "")) or "2006" in layout:
        for a, b in sorted(GO, key=lambda p: -len(p[0])):
            layout = layout.replace(a, b)
    form = plain.sub("|".join(plain.escape(a) for a, _ in LAYOUT) + "|%", lambda m: dict(LAYOUT).get(m[0], "%%"), layout)
    year = "%Y" in form or "%y" in form
    x = plain.sub(r"\s+", " ", x.strip())
    d = datetime.strptime(x if year else f"{now().year} {x}", plain.sub(r"\s+", " ", form if year else "%Y " + form))
    d = d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    return d.replace(year=d.year - 1) if not year and d > now() + timedelta(days=2) else d

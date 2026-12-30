"""Reading sites without a feed. The site and its descriptions are invented; the format is Prowlarr's."""
import asyncio
import json

import pytest

from server import sites
from server.connectors import ConnectorError
from server.store import Store
from tests.sites import API, DETAIL, HARBOUR, HASH, PRIVATE, page

LINK = "https://harbour.example/"


@pytest.fixture
def w(tmp_path):
    w = type("World", (), {"asked": [], "answer": None})()

    async def fetch(url, vpn, headers):
        w.asked.append((url, vpn, headers))
        if isinstance(w.answer, Exception):
            raise w.answer
        return w.answer
    w.sites = sites.Sites(Store(tmp_path), fetch)
    w.sites.kept = {"at": 9e12, "rows": {"harbour": HARBOUR, "api": API}}
    w.answer = page("").encode()
    return w


def go(w, query="", category=None, id="harbour", link=LINK):
    w.sites.last.clear()
    return asyncio.run(w.sites.search(id, link, True, query, category))


def test_reads_a_page(w):
    rows = go(w)
    assert [r["title"] for r in rows] == ["Night Ferry S01E01 1080p WEB-GRP", "Night Ferry S01E02 1080p WEB-GRP", "Paper Harbour 2025 720p"]
    assert [r["size"] for r in rows] == [int(1.4 * 1024 ** 3), int(1024.5 * 1024 ** 2), 900 * 1024 ** 2]
    assert [(r["seeds"], r["leeches"]) for r in rows] == [(5, 2), (1204, 30), (0, 0)]
    assert rows[0]["date"] == "2026-03-03T08:00:00+00:00" and rows[0]["url"] == LINK + "_harbour/t/0" and rows[0]["magnet"] is None
    assert w.asked == [(LINK + "latest?sort=time", True, {"accept": "text/html"})]             # no cookie, through the VPN


def test_asks_for_words_and_kind(w):
    rows = go(w, "night: ferry!", 5000)
    assert w.asked[0][0] == LINK + "find?q=night+ferry+&sort=time&c%5B%5D=2&c%5B%5D=3"
    assert [r["title"][:18] for r in rows] == ["Night Ferry S01E01", "Night Ferry S01E02"]
    assert [r["title"] for r in go(w, "", 2000)] == ["Paper Harbour 2025 720p"]
    w.asked.clear()
    assert go(w, "x", 7000) == [] and not w.asked          # has no books


def test_link_on_its_own_page(w):
    w.answer = DETAIL.encode()
    got = asyncio.run(w.sites.link("harbour", LINK, True, LINK + "_harbour/t/0"))
    assert got == f"magnet:?xt=urn:btih:{HASH}&dn=Night"
    w.answer = b"<html></html>"
    w.sites.last.clear()
    with pytest.raises(ConnectorError):
        asyncio.run(w.sites.link("harbour", LINK, True, LINK + "_harbour/t/0"))


def test_reads_an_api(w):
    w.answer = json.dumps({"data": {"count": 2, "films": [
        {"name": "Paper Harbour", "files": [{"quality": "720p", "kind": "web", "hash": HASH, "at": 1767225600, "bytes": 5000, "people": {"seeds": 3, "peers": 4}},
                                            {"quality": "1080p", "kind": "bluray", "hash": "d" * 40, "at": 1767225600, "bytes": 7000, "people": {"seeds": 1, "peers": 0}}]},
        {"name": "No files"}, {"name": "Taken down", "removed": True, "files": [{"hash": HASH}]}]}}).encode()
    rows = go(w, "paper harbour", 2000, "api", "https://api.example/")
    assert w.asked[0][0] == "https://data.example/q?q=paper%20harbour&cat=720p"
    assert [(r["title"], r["seeds"], r["size"], r["date"][:10]) for r in rows] == [("Paper Harbour WEB", 3, 5000, "2026-01-01"), ("Paper Harbour Disc", 1, 7000, "2026-01-01")]
    assert rows[0]["magnet"] == f"magnet:?xt=urn:btih:{HASH}&dn=Paper%20Harbour%20WEB{sites.TRACKERS}"
    w.answer = b'{"data": {"count": 0}}'
    assert go(w, "nothing", None, "api") == []
    w.answer = b"<html>down</html>"
    with pytest.raises(ConnectorError, match="can't be read"):
        go(w, "x", None, "api")


def test_a_site_that_keeps_programs_out(w):
    for answer in (b'<html><title>Just a moment...</title><script>window._cf_chl_opt={cType:"managed"};a.src="/cdn-cgi/challenge-platform/h/b/orchestrate/chl_page/v1"</script></html>', ConnectorError("The indexer answered with error 503."), ConnectorError("The indexer rejected the login or API key.")):
        w.answer = answer
        with pytest.raises(ConnectorError, match="only lets people in"):
            go(w)


def test_nothing_found_is_not_keeping_programs_out(w):
    """Cloudflare puts these scripts in normal pages too."""
    for script in ("scripts/jsd/main.js", "h/g/scripts/jsd/0a1b/main.js"):
        w.answer = f'<html><p>No torrents</p><script>window.__CF$cv$params={{r:"1"}};a.src="/cdn-cgi/challenge-platform/{script}"</script></html>'.encode()
        assert go(w) == []


def test_only_public_sites_from_the_list():
    import io
    import zipfile
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        z.writestr("a/definitions/v11/harbour.yml", HARBOUR)
        z.writestr("a/definitions/v12/harbour.yml", HARBOUR.replace("name: Harbour", "name: Newer"))
        z.writestr("a/definitions/v9/harbour.yml", HARBOUR.replace("name: Harbour", "name: Older"))
        z.writestr("a/definitions/v11/secret.yml", PRIVATE)
        z.writestr("a/definitions/v11/broken.yml", "a: [")
        z.writestr("a/README.md", "x")
    rows = sites.unpack(b.getvalue())
    assert list(rows) == ["harbour"] and "name: Newer" in rows["harbour"]


def test_templates():
    v = {".A": "a b", ".B": None, ".C": "x", ".L": ["1", "2"]}
    for text, want in [
        ("{{ if .A }}yes{{ else }}no{{ end }}/{{ if .B }}yes{{ else }}no{{ end }}", "yes/no"), ("{{ if and .A .B }}1{{ else }}2{{ end }}", "2"), ("{{ if or .B .A }}1{{ else }}2{{ end }}", "1"),
        ("{{ or .B .C }}", "x"), ('{{ if eq .C "x" }}1{{ else }}2{{ end }}', "1"), ('{{ if and (.A) (eq .C "y") }}1{{ else }}2{{ end }}', "2"),
        ('{{ if and (.A) (ne .C "y") }}1{{ else }}2{{ end }}', "1"), ('{{ if and (and (eq .C "x") (ne .A "z")) (and (eq .C "x") (.A)) }}1{{ else }}2{{ end }}', "1"),
        ('{{ if and (and (eq .C "x") (ne .A "z")) (and (eq .C "q") (.A)) }}1{{ else }}2{{ end }}', "2"), ('{{ join .L "," }}', "1,2"), ("{{ range .L }}c={{.}}&{{end}}", "c=1&c=2&"),
        ("{{ range $i, $e := .L }}c{{$i}}={{.}};{{end}}", "c0=1;c1=2;"), ('{{ re_replace .A "\\\\s" "-" }}', "a-b"), ("{{ .B }}{{ .Missing }}", ""), ("plain", "plain"),
        ("{{ if .Config.x }}a{{ else }}{{ if .A }}b{{ else }}c{{ end }}{{ end }}", "b")]:
        assert sites.fill(text.replace("\\\\", "\\"), v) == want, text


def test_dates_and_sizes():
    y = sites.now().year
    for x, layout, want in [("Mon, 02 Mar 2026 10:00:00 +0100", "ddd, dd MMM yyyy HH:mm:ss zzz", "2026-03-02T10:00:00+01:00"), ("Mar 2, 2026, 3:05 PM +00:00", "MMM d, yyyy, h:mm tt zzz", "2026-03-02T15:05:00+00:00"),
                            ("2026-03-0210:00:00+08:00", "yyyy-MM-ddHH:mm:sszzz", "2026-03-02T10:00:00+08:00"), ("2 Jan 2006", "2 Jan 2006", "2006-01-02T00:00:00+00:00"), ("02.03.2026", "dd.MM.yyyy", "2026-03-02T00:00:00+00:00")]:
        assert sites.by_layout(x, layout).isoformat() == want, x
    assert sites.by_layout("01/01 10:00", "MM/dd HH:mm").year in (y, y - 1)
    near = lambda x, seconds: abs((sites.now() - sites.moment(x)).total_seconds() - seconds) < 5
    assert near("2 hours, 5 minutes ago", 7500) and near("1.5 days ago", 129600) and near("just now", 0) and near("3 weeks ago", 1814400)
    assert sites.moment("Yesterday at 10:30").strftime("%H:%M") == "10:30" and (sites.now().date() - sites.moment("yesterday 10:30").date()).days == 1
    assert sites.moment("1767225600").year == 2026
    assert sites.moment("12-31 23:59") <= sites.now() + sites.timedelta(days=2)
    for x, want in [("1.5 GiB", 1610612736), ("700MB", 734003200), ("1,5 GB", 1610612736), ("12345", 12345), ("1.234,5 KB", 1264128), ("-", 0)]:
        assert sites.size(x) == want, x


def test_selectors():
    assert sites.css("tr:has(td:contains(Get (it) now)) a") == 'tr:has(td:-soup-contains("Get (it) now")) a'
    assert sites.css("a:contains('x'):not(.b)") == "a:-soup-contains('x'):not(.b)"
    doc = {"a": [{"b": 1, "c": None}, {"b": 2, "tags": ["x"]}]}
    assert sites.token(doc, "a[1].b") == 2 and sites.token(doc, "$.a[0].b") == 1 and sites.token(doc, "$") == doc and sites.token(doc, "a[5].b") is None
    assert sites.json_match(doc["a"][1], ":has(tags):not(c)") and not sites.json_match(doc["a"][0], ":has(tags)") and sites.json_match(doc["a"][1], ":has(b:contains(2))")


def test_newest_of_an_indexer():
    """A feed that can be read on is asked for the next page, with the number that every upload has there."""
    from server.torrent.browse import Browser
    b, asked = Browser.__new__(Browser), []

    async def read(x, url):
        asked.append(url)
        return b"<rss><channel><item><title>One</title><guid>https://x/1</guid><link>https://x/get/1</link></item></channel></rss>"
    b.read = read
    x = {"id": "a", "name": "A", "kind": "newznab", "protocol": "usenet", "url": "https://x/api", "vpn": False, "api_key": "k"}
    rows, more = asyncio.run(b.newest(x, "series", 200))
    assert more and rows[0]["guid"] == "https://x/1" and rows[0]["protocol"] == "usenet" and rows[0]["source"] == "A"
    assert "offset=200" in asked[0] and "limit=100" in asked[0] and "cat=5000" in asked[0]
    asyncio.run(b.search_one(x, "words", 5000))
    assert "offset" not in asked[1]
    assert not asyncio.run(b.newest(x | {"kind": "rss"}, "films"))[1]

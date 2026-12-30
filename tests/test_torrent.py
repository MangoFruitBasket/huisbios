"""The parts around the torrent client that can be tested without a tunnel."""
import asyncio
import base64
import http.server
import json
import shutil
import ssl
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from server.connectors import ConnectorError
from server.torrent import boot, browse, vpn

KEY = base64.b64encode(bytes(range(32))).decode()
GOOD = {"private_key": KEY, "peer_key": KEY, "address": "10.1.2.3", "endpoint": "203.0.113.5", "endpoint_port": 1337, "dns": "10.0.0.243"}
FILE = f"[Interface]\nPrivateKey = {KEY}\nAddress = 10.1.2.3/32, fd00::2/128\nDNS = 10.0.0.1\n\n[Peer]\nPublicKey = {KEY}\nAllowedIPs = 0.0.0.0/0\nEndpoint = vpn.example.com:51820\n"


@pytest.mark.parametrize("change", [{"address": "10.0.0.1; reboot"}, {"endpoint": "vpn.example.com"}, {"endpoint": "::1"}, {"address": "127.0.0.1"}, {"peer_key": "abc"},
                                    {"endpoint_port": 0}, {"dns": None}, {"private_key": KEY + "\n-x"}])
def test_root_part_refuses_strange_values(change):
    assert boot.check(GOOD)["address"] == "10.1.2.3"
    with pytest.raises(boot.Refused):
        boot.check(GOOD | change)


def test_wireguard_file():
    c = vpn.parse_config(FILE)
    assert (c["address"], c["dns"], c["endpoint"], c["endpoint_port"]) == ("10.1.2.3", "10.0.0.1", "vpn.example.com", 51820)
    for broken in ("hello", FILE.replace("DNS", "X"), FILE.replace(KEY, "abc"), FILE + "PresharedKey = x\n"):
        with pytest.raises(ConnectorError):
            vpn.parse_config(broken)


def test_feeds():
    rows = browse.parse_feed(b"""<rss><channel><item><title>Linux image</title><link>https://example.com/a.torrent</link><pubDate>Fri, 25 Dec 2026 10:00:00 +0000</pubDate>
      <enclosure url="magnet:?xt=urn:btih:abc" length="1000"/></item><item><title>No link</title></item></channel></rss>""")
    assert len(rows) == 1 and rows[0]["magnet"].startswith("magnet:") and rows[0]["size"] == 1000 and rows[0]["seeds"] is None
    named = browse.parse_feed(b"""<rss xmlns:newznab="http://www.newznab.com/DTD/2010/feeds/attributes/"><channel><item><title>A series</title><link>https://example.com/a.nzb</link>
      <newznab:attr name="subs" value="English"/><newznab:attr name="subs" value="Dutch / French"/></item></channel></rss>""")
    assert named[0]["subs"] == ["English", "Dutch / French"] and rows[0]["subs"] == []
    for bad in (b"<html>", b'<!DOCTYPE x [<!ENTITY a "b">]><rss/>', b'<error code="100" description="Wrong key"/>'):
        with pytest.raises(ConnectorError):
            browse.parse_feed(bad)


def test_only_your_own_network_is_opened_directly():
    assert all(browse.at_home(u) for u in ("http://192.168.1.5:9117/x", "http://jackett:9117/x", "http://127.0.0.1/"))
    assert not any(browse.at_home(u) for u in ("https://example.com/x", "http://1.1.1.1/", "http://192.168.1.5.example.com/", "http://localhost.evil.com/"))


class Pia(http.server.BaseHTTPRequestHandler):
    seen: list = []

    def do_GET(self):
        q = {k: v[0] for k, v in parse_qs(urlsplit(self.path).query).items()}
        path = urlsplit(self.path).path
        self.seen.append((path, q))
        payload = base64.b64encode(json.dumps({"port": 45678, "expires_at": "2027-02-01"}).encode()).decode()
        body = {"/addKey": {"status": "OK", "server_key": KEY, "server_port": 1337, "server_ip": "127.0.0.1", "server_vip": "127.0.0.1", "peer_ip": "10.5.6.7", "dns_servers": ["10.0.0.243"]},
                "/getSignature": {"status": "OK", "payload": payload, "signature": "sig"}, "/bindPort": {"status": "OK"}}[path]
        body = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


def test_pia(tmp_path, monkeypatch):
    # like the real ones: own authority, and a certificate with only a common name
    run = lambda *a: subprocess.run(a, cwd=tmp_path, check=True, capture_output=True)
    run("openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", "ca.key", "-out", "ca.crt", "-subj", "/CN=Test CA", "-days", "2")
    for name in ("amsterdam401", "other"):
        run("openssl", "req", "-newkey", "rsa:2048", "-nodes", "-keyout", name + ".key", "-out", name + ".csr", "-subj", "/CN=" + name)
        run("openssl", "x509", "-req", "-in", name + ".csr", "-CA", "ca.crt", "-CAkey", "ca.key", "-CAcreateserial", "-out", name + ".crt", "-days", "2")

    def server(port, cert):
        s = http.server.ThreadingHTTPServer(("127.0.0.1", port), Pia)
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(tmp_path / (cert + ".crt"), tmp_path / (cert + ".key"))
        s.socket = ctx.wrap_socket(s.socket, server_side=True)
        threading.Thread(target=s.serve_forever, daemon=True).start()
        return s
    ca = (tmp_path / "ca.crt").read_text()
    monkeypatch.setattr(vpn, "PIA_CA", ca)
    region = {"id": "nl", "name": "Netherlands", "port_forward": True, "servers": {"wg": [{"ip": "127.0.0.1", "cn": "amsterdam401"}]}}

    async def ask(method, url, **kw):
        if url == vpn.PIA_LIST:
            return httpx.Response(200, text=json.dumps({"regions": [region]}) + "\n\nsignature")
        ok = kw["data"] == {"username": "p123", "password": "right"}
        return httpx.Response(200 if ok else 401, json={"token": "tok"} if ok else {})
    monkeypatch.setattr(vpn.Pia, "ask", staticmethod(ask))

    s = server(1337, "amsterdam401")
    tunnel, port = asyncio.run(vpn.Pia("p123", "right").tunnel("nl", 0))
    assert boot.check(tunnel)["address"] == "10.5.6.7" and port["token"] == "tok"
    assert Pia.seen[-1][1]["pt"] == "tok" and len(base64.b64decode(Pia.seen[-1][1]["pubkey"])) == 32
    with pytest.raises(ConnectorError, match="rejected"):
        asyncio.run(vpn.Pia("p123", "wrong").tunnel("nl", 0))
    s.shutdown(), s.server_close()
    s = server(1337, "other")       # a server that isn't who it says it is
    with pytest.raises(ConnectorError, match="did not accept"):
        asyncio.run(vpn.Pia("p123", "right").tunnel("nl", 0))
    s.shutdown(), s.server_close()

    # the port request, as the torrent client makes it
    monkeypatch.setenv("DOWNLOADS", str(tmp_path))
    monkeypatch.setenv("VPN_ADDRESS", "127.0.0.1")
    agent = pytest.importorskip("server.torrent.agent")
    app = agent.build(None)
    s = server(19999, "amsterdam401")

    async def ports():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://agent") as c:
            a = (await c.post("/pia-port", json=port)).json()
            b = await c.post("/pia-port", json=port | {"payload": a["payload"], "signature": a["signature"]})
            return a, b.status_code
    a, code = asyncio.run(ports())
    assert json.loads(base64.b64decode(a["payload"]))["port"] == 45678 and code == 200 and Pia.seen[-1] == ("/bindPort", {"payload": a["payload"], "signature": "sig"})
    s.shutdown(), s.server_close()


def test_one_request_with_an_account(tmp_path, monkeypatch):
    """What a subtitle site is asked through the VPN: the answer comes back as it is, and keys don't go along to where it sends you on."""
    monkeypatch.setenv("DOWNLOADS", str(tmp_path))
    monkeypatch.setenv("VPN_ADDRESS", "127.0.0.1")
    agent = pytest.importorskip("server.torrent.agent")
    seen = []

    class Site(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            seen.append((self.command, self.path, self.headers["api-key"], self.headers["cookie"], self.rfile.read(int(self.headers["content-length"] or 0))))
            code = {"/login": 200, "/limit": 406, "/on": 302}[self.path]
            self.send_response(code)
            self.send_header("location", "/elsewhere") if code == 302 else None
            self.send_header("content-length", "7")
            self.end_headers()
            self.wfile.write(b'{"a":1}')
        do_GET = do_POST

        def log_message(self, *a):
            pass
    s = http.server.HTTPServer(("127.0.0.1", 0), Site)
    threading.Thread(target=s.serve_forever, daemon=True).start()

    async def go():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(agent.build(None)), base_url="http://agent") as c:
            ask = lambda path, **kw: c.post("/ask", json={"url": f"http://127.0.0.1:{s.server_port}{path}", "headers": {"api-key": "k", "cookie": "no", "host": "x"}} | kw)
            a = [(await ask("/login", method="POST", data=base64.b64encode(b'{"u":2}').decode())).json(), (await ask("/limit")).json(), (await ask("/on")).json()]
            return a, (await c.post("/ask", json={"url": "file:///etc/passwd"})).status_code, (await ask("/login", method="DELETE")).status_code, (await c.post("/ask", json={"url": "http://127.0.0.1:1/"})).status_code
    a, *codes = asyncio.run(go())
    s.shutdown(), s.server_close()
    assert [x["status"] for x in a] == [200, 406, 302] and a[2]["headers"]["location"] == "/elsewhere" and base64.b64decode(a[1]["data"]) == b'{"a":1}' and codes == [422, 422, 502]
    assert seen == [("POST", "/login", "k", None, b'{"u":2}'), ("GET", "/limit", "k", None, b""), ("GET", "/on", "k", None, b"")]


def test_where_series_are_kept(tmp_path, monkeypatch):
    monkeypatch.setenv("DOWNLOADS", str(tmp_path))
    monkeypatch.setenv("VPN_ADDRESS", "127.0.0.1")
    lt = pytest.importorskip("libtorrent")
    from server.torrent import agent
    series = tmp_path / "tv"
    monkeypatch.setattr(agent, "ROOT", tmp_path / "Torrent downloads")
    monkeypatch.setattr(agent, "STATE", tmp_path / "Torrent downloads/.huisbios")
    monkeypatch.setattr(agent, "SERIES", series)
    agent.ROOT.mkdir()
    c = agent.Client()

    def add(name, place):
        (tmp_path / name).write_bytes(name.encode() * 5000)
        fs = lt.file_storage()
        lt.add_files(fs, str(tmp_path / name))
        t = lt.create_torrent(fs)
        lt.set_piece_hashes(t, str(tmp_path))
        h = c.add(agent.Add(file=base64.b64encode(lt.bencode(t.generate())).decode(), place=place))
        d = c.describe(c.find(h))
        return c.find(h).status().save_path, d["folder"], d["shared"]
    assert add("one", "series") == (str(agent.ROOT / "TV Downloads"), "TV Downloads", False)      # no series folder
    series.mkdir()
    assert add("two", "series") == (str(series / ".huisbios-torrents"), "TV Downloads", True)
    assert add("three", "manual") == (str(agent.ROOT / "Manual downloads"), "Manual downloads", False)


@pytest.fixture
def manual(tmp_path, monkeypatch):
    """The torrent client with a folder for manual downloads on another disk, and a way to add torrents that are complete."""
    monkeypatch.setenv("DOWNLOADS", str(tmp_path))
    monkeypatch.setenv("VPN_ADDRESS", "127.0.0.1")
    lt = pytest.importorskip("libtorrent")
    from server.torrent import agent
    other = Path(tempfile.mkdtemp(dir="/dev/shm"))
    for name, value in {"ROOT": tmp_path / "T", "STATE": tmp_path / "T/.huisbios", "MANUAL": other, "ARRIVING": other / ".huisbios-torrents"}.items():
        monkeypatch.setattr(agent, name, value)
    agent.ROOT.mkdir()
    old = agent.ROOT / "Manual downloads"

    class World:
        folder, start = other, staticmethod(agent.Client)

        @staticmethod
        def add(c, name="Holiday", place="manual"):
            home = agent.ROOT / agent.PLACES[place] / name
            (home / "sub").mkdir(parents=True)
            (home / "a.bin").write_bytes(name.encode() * 50_000)
            (home / "sub/b.bin").write_bytes(b"b" * 70_000)
            fs = lt.file_storage()
            lt.add_files(fs, str(home))
            t = lt.create_torrent(fs)
            lt.set_piece_hashes(t, str(home.parent))
            return c.add(agent.Add(file=base64.b64encode(lt.bencode(t.generate())).decode(), place=place))

        @staticmethod
        def until(c, true, seconds=15):
            end = time.monotonic() + seconds
            while not true():
                assert time.monotonic() < end, [c.describe(t) for t in c.session.get_torrents()]
                c.tick(False)
                time.sleep(.05)

        @staticmethod
        def whole(folder, name="Holiday"):
            return (folder / name / "a.bin").read_bytes() == name.encode() * 50_000 and (folder / name / "sub/b.bin").stat().st_size == 70_000
    w = World()
    w.old, w.agent, w.lt = old, agent, lt
    yield w
    shutil.rmtree(other)


def test_manual_torrents_move_when_complete(manual):
    c = manual.start()
    film, h = manual.add(c, "Film", "film"), manual.add(c)
    where = lambda h: c.describe(c.find(h))
    assert not where(h)["kept"]
    manual.until(c, lambda: where(h)["kept"] and not c.moving)
    d = where(h)
    assert manual.whole(manual.folder) and not (manual.old / "Holiday").exists()
    assert (d["state"], d["folder"], d["error"]) == ("seeding", "Manual downloads", "")       # goes on sharing
    assert not list(manual.agent.ARRIVING.iterdir()) and manual.whole(manual.agent.ROOT / "Movie Downloads", "Film") and not where(film)["kept"]
    asyncio.run(c.close())
    again = manual.start()
    manual.until(again, lambda: again.describe(again.find(h))["state"] == "seeding")
    assert Path(again.find(h).status().save_path) == manual.folder


def test_moving_replaces_nothing(manual):
    (manual.folder / "Holiday").mkdir()
    (manual.folder / "Holiday/a.bin").write_text("mine")
    c = manual.start()
    h = manual.add(c)
    manual.until(c, lambda: c.describe(c.find(h))["kept"] and not c.moving)
    assert manual.whole(manual.folder / "Holiday (2)") and (manual.folder / "Holiday/a.bin").read_text() == "mine"
    app = manual.agent.build(c)

    async def remove():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://agent") as web:
            await web.delete(f"/torrents/{h}?files=true")
    asyncio.run(remove())
    manual.until(c, lambda: not (manual.folder / "Holiday (2)/Holiday/a.bin").exists())
    assert (manual.folder / "Holiday/a.bin").read_text() == "mine"


@pytest.mark.parametrize("stopped", ("copying", "copied", "renamed"))
def test_stopped_while_moving(manual, monkeypatch, stopped):
    """Killed at a bad moment: nothing is lost or downloaded again."""
    monkeypatch.setattr(manual.agent.Client, "move_next", lambda self: None)
    c = manual.start()
    h = manual.add(c)
    manual.until(c, lambda: c.describe(c.find(h))["state"] == "seeding" and not c.saving)
    c.save(c.find(h))
    manual.until(c, lambda: not c.saving)
    c.session.pause()
    stage = manual.agent.ARRIVING / h
    stage.mkdir(parents=True)
    if stopped == "copying":
        (stage / "Holiday").mkdir()
        (stage / "Holiday/a.bin").write_bytes(b"half")
    elif stopped == "copied":
        shutil.move(manual.old / "Holiday", stage)
    else:
        resume = manual.agent.STATE / f"{h}.resume"
        p = manual.lt.read_resume_data(resume.read_bytes())
        p.save_path = str(stage)
        resume.write_bytes(manual.lt.write_resume_data_buf(p))
        shutil.move(manual.old / "Holiday", manual.folder)
    monkeypatch.undo()
    for name, value in {"ROOT": manual.old.parent, "STATE": manual.old.parent / ".huisbios", "MANUAL": manual.folder, "ARRIVING": stage.parent}.items():
        monkeypatch.setattr(manual.agent, name, value)
    again = manual.start()
    manual.until(again, lambda: Path(again.find(h).status().save_path) == manual.folder and not again.moving and again.describe(again.find(h))["state"] == "seeding")
    assert manual.whole(manual.folder) and not stage.exists() and Path(again.find(h).status().save_path) == manual.folder


def test_left_behind(manual, tmp_path, monkeypatch):
    """Only downloads for series that no torrent knows are cleared, and only after a day."""
    far = tmp_path / "series"
    far.mkdir()
    monkeypatch.setattr(manual.agent, "SERIES", far)
    monkeypatch.setattr(manual.agent, "MANUAL", tmp_path / "none")
    c = manual.start()
    h, mine = manual.add(c, "Show", "series"), manual.add(c, "Holiday", "manual")
    tv, shared = manual.agent.ROOT / "TV Downloads", far / manual.agent.SHARED
    assert Path(c.find(h).status().save_path) == shared
    shutil.rmtree(tv / "Show")
    for folder in (shared / "Show", shared / "Gone", tv / "Gone too", manual.old / "Not in the list"):
        folder.mkdir(parents=True)
        (folder / "x.mkv").write_bytes(b"x" * 1000)
    (shared / f".{h}.parts").write_bytes(b"x")
    assert c.left_behind() == []
    real = time.time
    monkeypatch.setattr(time, "time", lambda: real() + 2 * 86400)
    assert {p.name for p in c.left_behind()} == {"Gone", "Gone too"}
    c.unread = True
    assert c.left_behind() == []
    c.unread = False
    assert {x["name"]: x["size"] for x in manual.agent.clear(c.left_behind())} == {"Gone": 1000, "Gone too": 1000}
    assert (shared / "Show/x.mkv").exists() and (manual.old / "Not in the list/x.mkv").exists() and (shared / f".{h}.parts").exists() and mine
    # a damaged record: nothing is cleared until the start after that
    (manual.agent.STATE / f"{'a' * 40}.resume").write_bytes(b"nonsense")
    assert manual.start().unread and not manual.start().unread


@pytest.mark.parametrize("wait", [0, 2], ids=["just finished", "being saved"])
def test_removed_stays_removed(manual, wait):
    c = manual.start()
    h = manual.add(c, "Episode", "series")
    manual.until(c, lambda: c.describe(c.find(h))["state"] == "seeding" and not c.saving)
    end = time.monotonic() + wait
    while time.monotonic() < end:
        c.alerts()
        time.sleep(.05)
    t = c.find(h)
    c.save(t)           # the ratio was reached, and it is removed before the answer comes
    c.session.remove_torrent(t, manual.lt.options_t.delete_files)
    (manual.agent.STATE / f"{h}.resume").unlink(missing_ok=True)
    for _ in range(20):
        time.sleep(.05)
        c.alerts()
    assert not list(manual.agent.STATE.glob("*.resume"))
    # one that an earlier version left there
    (manual.agent.STATE / f"{'0' * 40}.resume").write_bytes(b"d1:ai1ee")
    c = manual.start()
    assert not c.session.get_torrents() and not c.unread


def test_hours_past_midnight():
    from server.torrent.routine import within
    assert [within("18:00", "23:00", t) for t in ("17:59", "18:00", "22:59", "23:00")] == [False, True, True, False]
    assert [within("22:00", "06:00", t) for t in ("21:59", "22:00", "00:00", "05:59", "06:00")] == [False, True, True, True, False]


class Told:
    """The real torrent client behind what the web app uses to talk to it."""
    state = "on"

    def __init__(self, app):
        self.app = app

    async def ask(self, method, path, **kw):
        from server.connectors.base import ConnectorError
        async with httpx.AsyncClient(transport=httpx.ASGITransport(self.app), base_url="http://agent") as web:
            r = await web.request(method, path, **kw)
        if r.status_code >= 400:
            raise ConnectorError(r.text)
        return r.json()


def test_slower_and_off_the_list(manual, tmp_path, monkeypatch):
    from server.connectors.torrents import BuiltinTorrents
    from server.store import Store
    from server.torrent import routine
    c = manual.start()
    c.apply(manual.agent.Settings(down_kb=1000, up_kb=0, sharing=3))
    engine = type("Engine", (), {"torrents": lambda self: ours})()
    ours, told = set(), Told(manual.agent.build(c))
    r = routine.Routine(Store(tmp_path / "config"), told, lambda: [engine])
    limits = lambda: [c.session.get_settings()[k] // 1024 for k in ("download_rate_limit", "upload_rate_limit")]
    clock = lambda t: monkeypatch.setattr(routine, "datetime", type("Now", (), {"now": staticmethod(lambda: type("T", (), {"strftime": lambda self, f: t})())}))
    r.store.put("torrent_slow", {"on": True, "start": "18:00", "end": "23:00", "down_kb": 5000, "up_kb": 200})
    for now, want in (("17:00", [1000, 0]), ("19:00", [1000, 200]), ("23:00", [1000, 0])):          # never faster than the normal limit
        clock(now)
        asyncio.run(r.pace())
        assert limits() == want
    assert c.session.get_settings()["active_seeds"] == 3 and c.settings.up_kb == 0

    film, mine, chosen = manual.add(c, "Film", "film"), manual.add(c), manual.add(c, "Chosen")
    ours.add(chosen)
    where = lambda h: c.describe(c.find(h))
    assert where(mine)["finished"] == 0                     # still has to move
    manual.until(c, lambda: all(where(h)["kept"] for h in (mine, chosen)) and not c.moving and where(film)["state"] == "seeding")
    assert abs(where(mine)["finished"] - time.time()) < 60 and where(film)["finished"] == 0
    there = lambda: {t["hash"] for t in asyncio.run(told.ask("GET", "/torrents"))}
    later = lambda days: monkeypatch.setattr(routine.time, "time", lambda t=time.time(): t + days * 86400)
    later(40)
    asyncio.run(r.let_go())
    assert there() == {film, mine, chosen}                  # switched off until you choose a number of days
    r.store.put("torrent_own_days", 50)
    asyncio.run(r.let_go())
    assert there() == {film, mine, chosen}
    r.store.put("torrent_own_days", 30)
    asyncio.run(r.let_go())
    assert there() == {film, chosen} and [x["name"] for x in r.gone()] == ["Holiday"]
    assert manual.whole(manual.folder) and manual.whole(manual.folder, "Chosen")
    asyncio.run(c.close())
    assert manual.whole(manual.folder) and not (manual.agent.STATE / f"{mine}.resume").exists()

    # complete, but waiting for its turn to share: that is a finished download, not one that still has to start
    from server.series.engine import BuiltinSeries
    c.session.pause()
    d = where(film) | {"state": "waiting to share"}
    engine = type("E", (), {"root": tmp_path, "downloads": tmp_path})()
    assert BuiltinSeries.landed(engine, "torrent", d).name == "Film"

    class Fixed:
        async def ask(self, *a, **k):
            return [d]
    assert asyncio.run(BuiltinTorrents(Fixed()).downloads()) == []


def test_waiting_to_share(manual):
    """More complete torrents than may share at once, forced with the rule for quiet ones switched off."""
    c = manual.start()
    c.session.apply_settings({"dont_count_slow_torrents": False, "auto_manage_interval": 1})
    c.apply(manual.agent.Settings(sharing=1))
    for name in ("A", "B", "C"):
        manual.add(c, name, "film")
    states = lambda: sorted(c.describe(t)["state"] for t in c.session.get_torrents())
    manual.until(c, lambda: states() == ["seeding", "waiting to share", "waiting to share"], 30)


class Tunnel:
    """boot.py and the torrent client, without a real tunnel. deaf is how many questions get no useful answer."""

    def __init__(self, folder: Path, monkeypatch):
        (folder / "agent").mkdir()
        monkeypatch.setattr(vpn, "RUN", folder)
        monkeypatch.setattr(vpn, "MY_IP", "")
        monkeypatch.setenv("TORRENTS", "on")
        self.folder, self.orders, self.deaf, self.there, self.late = folder, [], 0, False, 0.0
        self.noted = []
        monkeypatch.setattr(vpn, "note", lambda what, **facts: self.noted.append((what, facts.get("state"))))

    async def boot(self, r, w):
        do = json.loads(await r.readline())["do"]
        self.orders.append(do)
        if do == "up":
            await self.sleep(self.late)
        self.there = do == "up" or self.there and do != "down"
        self.deaf -= (deaf := do == "status" and self.deaf > 0)
        w.write(json.dumps({"ok": False, "error": "Not understood."} if deaf else {"ok": True, "up": self.there}).encode() + b"\n")
        w.close()

    async def agent(self, r, w):
        await r.readuntil(b"\r\n\r\n")
        w.write(b"HTTP/1.1 200 OK\r\ncontent-length: 2\r\nconnection: close\r\n\r\n{}")
        w.close()

    async def start(self):
        self.sleep = asyncio.sleep
        await asyncio.start_unix_server(self.boot, str(self.folder / "boot.sock"))
        await asyncio.start_unix_server(self.agent, str(self.folder / "agent/agent.sock"))
        store = type("S", (), {"get": lambda s, k, d=None: {"on": True, "provider": "wireguard", "tunnel": {"endpoint": "127.0.0.1"}} if k == "vpn" else d})()
        v = vpn.Vpn(store)
        return v, asyncio.create_task(v.keep())

    async def until(self, what):
        for _ in range(400):
            if what():
                return
            await self.sleep(.02)
        raise AssertionError((self.orders, self.noted))


def test_a_late_answer_is_not_a_lost_vpn(tmp_path, monkeypatch):
    t = Tunnel(tmp_path, monkeypatch)

    async def go():
        v, keep = await t.start()
        await t.until(lambda: v.state == "on")
        real = asyncio.sleep
        monkeypatch.setattr(asyncio, "sleep", lambda s, *a: real(min(s, .01)))
        t.deaf = vpn.ASKS - 1
        v.wake.set()
        await t.until(lambda: not t.deaf and t.orders[-1] == "status")
        await real(.1)
        assert v.state == "on" and "down" not in t.orders and t.orders.count("up") == 1
        t.deaf = vpn.ASKS               # really no answer any more
        v.wake.set()
        await t.until(lambda: "down" in t.orders)
        await t.until(lambda: ("vpn", "waiting") in t.noted)
        v.wake.set()
        await t.until(lambda: v.state == "on")
        t.there = False                 # and a tunnel that is gone is noticed at once
        v.wake.set()
        await t.until(lambda: t.orders.count("up") == 3 and v.state == "on")
        assert [s for w, s in t.noted if w == "vpn"] == ["connecting", "on", "waiting", "connecting", "on", "waiting", "connecting", "on"]
        keep.cancel()
    asyncio.run(go())


def test_a_search_waits_for_the_vpn(tmp_path, monkeypatch):
    t = Tunnel(tmp_path, monkeypatch)
    t.late = .5

    async def go():
        v, keep = await t.start()
        with pytest.raises(ConnectorError, match="torrent client is off"):          # the page with torrents doesn't wait
            await v.ask("GET", "/status")
        assert await v.ask_outside("POST", "/fetch", json={}) == {} and v.state == "on"
        keep.cancel()
        v.now("waiting", "The VPN server did not answer.")
        v.away -= vpn.PATIENCE          # it has been away for long
        with pytest.raises(ConnectorError, match="this site can't be asked"):
            await asyncio.wait_for(v.ask_outside("POST", "/fetch", json={}), 1)
    asyncio.run(go())

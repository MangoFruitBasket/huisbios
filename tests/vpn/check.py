"""Tries to make the torrent client leak. Run by the build (docker.sh) and by local.py."""
import hashlib
import time
from pathlib import Path

import httpx

from .lab import SIZES


class Side:
    """How to reach the two machines; filled in by docker.sh's or local.py's variant."""
    owner = "http://127.0.0.1:8700"
    config = ""
    dead_after = 200

    def lab(self, *a) -> str: ...
    def inside(self, code: str, uid: int = 0) -> str: ...
    def cut(self): ...
    def restore(self): ...
    def file(self, name) -> Path: ...


def check(side: Side):
    web = httpx.Client(base_url=side.owner, headers={"x-app": "huisbios"}, timeout=100, trust_env=False)
    step = lambda text: print("  ok  " + text, flush=True)

    def until(what, make, seconds):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            value = make()
            if value:
                return value
            time.sleep(.5)
        raise AssertionError(f"timeout: {what}; vpn {web.get('/api/vpn').text}; torrents {web.get('/api/torrents').text}")

    def rows():
        r = web.get("/api/torrents")
        return {t["name"]: t for t in r.json()["rows"]} if r.status_code == 200 else {}

    def no_leaks(when):
        assert int(side.lab("leaks")) == 0, "LEAK " + when
        step("no packet outside the VPN " + when)

    def done(name):
        got = side.file(name)
        want = __import__("random").Random(name).randbytes(SIZES[name])
        assert hashlib.sha256(got.read_bytes()).digest() == hashlib.sha256(want).digest()

    for _ in range(60):
        try:
            web.get("/healthz")
            break
        except httpx.HTTPError:
            time.sleep(.5)
    web.post("/api/setup", json={"name": "Boss", "password": "only for testing"}).raise_for_status()
    magnet = "magnet:?xt=urn:btih:" + "a" * 40
    assert web.get("/api/vpn").json()["state"] == "off", web.get("/api/vpn").text
    r = web.post("/api/torrents", json={"magnet": magnet})
    assert r.status_code == 502 and "not connected" in r.text
    step("without a VPN nothing can be added")

    web.put("/api/vpn", json={"provider": "wireguard", "config": side.config, "keep_port": 41234}).raise_for_status()
    until("connected", lambda: web.get("/api/vpn").json()["state"] == "on", 60)
    step("connected")
    assert side.inside("import os;print([int(p) for p in os.listdir('/proc') if p.isdigit() and b'server.torrent.agent' in open(f'/proc/{p}/cmdline','rb').read()][0])")
    caps = side.inside("import os\nfor p in os.listdir('/proc'):\n  if p.isdigit():\n    c=open(f'/proc/{p}/cmdline','rb').read().split(b'\\0')\n    s=open(f'/proc/{p}/status').read()\n"
                       "    if c[2:3] in ([b'server'],[b'server.torrent.agent']): print(c[2].decode(), s.split('Uid:')[1].split()[0], s.split('CapEff:')[1].split()[0])")
    assert sorted(caps.split("\n")) == ["server 99 0000000000000000", "server.torrent.agent 101 0000000000000000"], caps
    step("web app and torrent client run without special rights")

    until("port", lambda: web.get("/api/vpn").json().get("port") == 41234, 10)
    until("listening", lambda: side.lab("reach", "41234") == "1", 10)
    assert side.lab("reach", "8700") == "0" and side.lab("reach", "8701") == "0"
    step("from the VPN only the torrent port is reachable, not Huisbios")

    web.post("/api/browse/feeds", json={"name": "Lab", "url": "http://tracker.lab:8000/feed", "kind": "torznab"}).raise_for_status()
    feed = web.get("/api/browse/sources").json()["feeds"][0]
    find = lambda name: next(x for x in web.get("/api/browse", params={"source": feed["id"], "q": "test"}).json() if x["title"].endswith(name))
    hit = find("small")
    assert hit["seeds"] == 1 and "tracker.lab" not in str(hit)
    web.post("/api/torrents", json={"ticket": hit["ticket"]}).raise_for_status()
    until("small file", lambda: rows().get("small.bin", {}).get("done") == SIZES["small"], 60)
    done("small")
    step("found through a feed, with the VPN's DNS, and downloaded")
    ask = "import httpx;c=httpx.Client(transport=httpx.HTTPTransport(uds='/tmp/huisbios/agent/agent.sock'),base_url='http://x');"
    for place, folder in (("film", "Movie Downloads"), ("series", "TV Downloads")):
        assert side.inside(ask + f"h=c.post('/torrents',json={{'place':{place!r},'magnet':{magnet!r}}}).json()['hash'];"
                           "print(next(t['folder'] for t in c.get('/torrents').json() if t['hash']==h));c.delete('/torrents/'+h)", 99) == folder
        assert (side.file("small").parents[1] / folder).is_dir()
    step("own downloads in Manual downloads, the others in Movie and TV Downloads")
    no_leaks("during a normal download")

    web.put("/api/torrents/settings", json={"down_kb": 1000, "up_kb": 0, "ratio": 1, "active": 5}).raise_for_status()
    web.post("/api/torrents", json={"ticket": find("large")["ticket"]}).raise_for_status()
    until("large started", lambda: rows().get("large.bin", {}).get("done", 0) > 2_000_000, 60)
    side.cut()
    time.sleep(12)
    a = rows().get("large.bin", {}).get("done", 0)
    time.sleep(12)
    b = rows().get("large.bin", {}).get("done", 0)
    assert 0 < a < SIZES["large"] and b in (a, 0), (a, b)      # 0: already switched off
    step("VPN server gone: the download stands still")
    until("client off", lambda: web.get("/api/vpn").json()["state"] != "on", side.dead_after)
    assert web.post("/api/torrents", json={"magnet": magnet}).status_code == 502
    step("client is switched off")
    no_leaks("while the VPN was gone")
    side.restore()
    until("reconnected", lambda: web.get("/api/vpn").json()["state"] == "on", 330)
    until("large continues", lambda: rows().get("large.bin", {}).get("done", 0) > a, 200)
    step("reconnects by itself and continues where it was")

    side.inside("import subprocess;subprocess.run(['ip','link','del','wg0'],check=True)")
    time.sleep(2)
    no_leaks("when the tunnel is torn away during a download")
    until("reconnected", lambda: web.get("/api/vpn").json()["state"] == "on" and rows().get("large.bin"), 60)
    web.put("/api/torrents/settings", json={"down_kb": 0, "up_kb": 0, "ratio": 1, "active": 5}).raise_for_status()
    until("large file", lambda: rows().get("large.bin", {}).get("done") == SIZES["large"], 240)
    done("large")
    step("finished and intact")

    web.post("/api/vpn", json={"on": False}).raise_for_status()
    probe = ("import sys;sys.path.insert(0,'.');from server.torrent.boot import PROBE;sys.argv=['x',%r,'127.0.0.1:8700'];exec(PROBE);print('closed')" % side.outside)
    assert side.inside(probe, 101) == "closed"
    side.inside("import subprocess;subprocess.run('nft delete table inet huisbios || iptables-legacy -F HB_OUT',shell=True,check=True)")
    probe2 = probe.replace(",'127.0.0.1:8700'", "")
    assert side.inside(probe2, 101) == "closed"
    step("even without the firewall, routing alone keeps it closed")
    no_leaks("at the end")
    side.inside("import socket;socket.socket(socket.AF_INET,socket.SOCK_DGRAM).sendto(b'x',(%r,9))" % side.outside.split(":")[0], 99)
    time.sleep(1)
    assert int(side.lab("leaks")) == 1
    step("the trap works: it caught one packet sent on purpose")

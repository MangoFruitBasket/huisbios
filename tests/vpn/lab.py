"""The other end of the test: a VPN server with a DNS server, tracker, feed and seeder behind it.

On the normal network it only watches: every packet from Huisbios that isn't
WireGuard is a leak and gets counted. Everything here is generated test data.
"""
import http.server
import os
import socket
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path
from urllib.parse import parse_qsl, unquote_to_bytes, urlsplit

import libtorrent as lt

INSIDE, CLIENT, WG_PORT = "10.77.0.1", "10.77.0.2", 51820
DATA = Path("/tmp/lab")
SIZES = {"small": 3_000_000, "large": 40_000_000}


def sh(*a, stdin=None):
    return subprocess.run(a, input=stdin, capture_output=True, text=True, check=True).stdout.strip()


def watch(card: str):
    """Counts everything Huisbios's network card sends here, whatever address it claims to come from."""
    sh("nft", "-f", "-", stdin=f"""
table inet lab {{
  set seen {{ type ipv4_addr . ipv4_addr . inet_proto; flags dynamic; size 1000; }}
  chain in {{
    type filter hook prerouting priority -400; policy accept;
    iifname != "eth0" accept
    meta nfproto ipv6 accept
    ether saddr != {card} accept
    udp dport {WG_PORT} accept
    icmp type destination-unreachable counter accept comment "tunnel is closed, says Linux to the VPN server"
    counter comment "leak"
    add @seen {{ ip saddr . ip daddr . ip protocol }}
  }}
}}""")


def leaks() -> int:
    line = next(x for x in sh("nft", "list", "chain", "inet", "lab", "in").splitlines() if '"leak"' in x)
    n = int(line.split("packets ")[1].split()[0])
    if n:
        print(sh("nft", "list", "set", "inet", "lab", "seen"), file=sys.stderr)
    return n


def dns():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("0.0.0.0", 53))
    while True:
        q, who = s.recvfrom(2000)
        end = q.index(b"\0", 12) + 5
        known = q[12:end - 4] == b"\x07tracker\x03lab\0" and q[end - 4:end - 2] == b"\0\x01"
        head = q[:2] + (b"\x81\x80" if known else b"\x81\x83") + b"\0\1" + (b"\0\1" if known else b"\0\0") + b"\0\0\0\0"
        s.sendto(head + q[12:end] + (b"\xc0\x0c\0\1\0\1\0\0\0\x1e\0\4" + socket.inet_aton(INSIDE) if known else b""), who)


class Site(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        path = urlsplit(self.path).path
        if path == "/announce":
            peers = socket.inet_aton(INSIDE) + struct.pack(">H", 7000)
            # and a peer that doesn't exist, somewhere on the internet: the client has to try it through the tunnel
            peers += socket.inet_aton("203.0.113.9") + struct.pack(">H", 6881)
            body = b"d8:intervali5e5:peers12:" + peers + b"e"
        elif path == "/feed" and "t=caps" in self.path:
            body = b"<caps><searching/></caps>"
        elif path == "/feed":
            body = ('<?xml version="1.0"?><rss xmlns:torznab="http://torznab.com/schemas/2015/feed"><channel>' + "".join(
                f'<item><title>Test file {n}</title><size>{s}</size><enclosure url="http://tracker.lab:8000/{n}.torrent" length="{s}" type="application/x-bittorrent"/>'
                '<torznab:attr name="seeders" value="1"/><torznab:attr name="peers" value="1"/></item>' for n, s in SIZES.items()) + "</channel></rss>").encode()
        elif path.endswith(".torrent") and (DATA / path[1:]).exists():
            body = (DATA / path[1:]).read_bytes()
        else:
            return self.send_error(404)
        self.send_response(200)
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


def seed():
    DATA.mkdir(exist_ok=True)
    s = lt.session({"listen_interfaces": "0.0.0.0:7000", "enable_dht": False, "enable_lsd": False, "enable_upnp": False, "enable_natpmp": False,
                    "upload_rate_limit": 2_000_000, "allow_multiple_connections_per_ip": True})
    for name, size in SIZES.items():
        file = DATA / f"{name}.bin"
        file.write_bytes(__import__("random").Random(name).randbytes(size))
        fs = lt.file_storage()
        fs.add_file(file.name, size)
        t = lt.create_torrent(fs, 64 * 1024)
        t.add_tracker("http://tracker.lab:8000/announce")
        lt.set_piece_hashes(t, str(DATA))
        (DATA / f"{name}.torrent").write_bytes(lt.bencode(t.generate()))
        p = lt.load_torrent_buffer((DATA / f"{name}.torrent").read_bytes())
        p.save_path = str(DATA)
        p.flags |= lt.torrent_flags.seed_mode
        s.add_torrent(p)
    return s


def follow(session):
    """The seeder ties itself to a network card, so point it at the tunnel each time that is made again."""
    last = None
    while True:
        try:
            now = Path("/sys/class/net/wg0/ifindex").read_text() if INSIDE in sh("ip", "addr", "show", "wg0") else None
        except (OSError, subprocess.CalledProcessError):
            now = None
        if now and now != last:
            session.apply_settings({"listen_interfaces": "127.0.0.1:7000"})
            time.sleep(.3)
            session.apply_settings({"listen_interfaces": f"{INSIDE}:7000"})
        last = now
        time.sleep(.5)


def serve(card: str):
    watch(card)
    threading.Thread(target=dns, daemon=True).start()
    session = seed()
    threading.Thread(target=follow, args=(session,), daemon=True).start()
    print("lab ready", flush=True)
    (DATA / "ready").touch()
    http.server.ThreadingHTTPServer(("0.0.0.0", 8000), Site).serve_forever()


def wireguard(private: str, client_public: str):
    sh("ip", "link", "add", "wg0", "type", "wireguard")
    sh("wg", "set", "wg0", "listen-port", str(WG_PORT), "private-key", "/dev/stdin", "peer", client_public, "allowed-ips", CLIENT + "/32", stdin=private + "\n")
    sh("ip", "addr", "add", INSIDE + "/24", "dev", "wg0")
    sh("ip", "link", "set", "wg0", "up")


def reachable(port: int) -> bool:
    try:
        socket.create_connection((CLIENT, port), 2).close()
        return True
    except OSError:
        return False


if __name__ == "__main__":
    what, *rest = sys.argv[1:]
    if what == "serve":
        wireguard(os.environ["LAB_PRIVATE"], os.environ["LAB_CLIENT"])
        serve(rest[0])
    elif what == "leaks":
        print(leaks())
    elif what == "reach":
        print(int(reachable(int(rest[0]))))

"""Starts Huisbios. The only part that runs as root, so it is small and trusts nobody.

The promise: the torrent client can't send a single packet outside the VPN.
Three independent things keep it, each enough on its own for the client's traffic:

1. Firewall: packets from the torrent user are dropped unless they leave through the tunnel.
2. Routing: that user has its own routing table, with the tunnel or nothing in it.
3. The client is tied to the tunnel's address, and only runs while the tunnel works.

All rules are in place, and tested, before the client is started for the first time.
"""
from __future__ import annotations

import base64
import ipaddress
import json
import os
import secrets
import signal
import socket
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path

WEB, AGENT, USENET, GROUP = 99, 101, 102, 100
TUNNEL, TABLE = "wg0", "51"
RUN = Path("/tmp/huisbios")
MARK = "0x4842"                  # on packets that WireGuard has encrypted; needs NET_ADMIN to set
DEAD_AFTER = 190                 # WireGuard renews its handshake every two minutes
CAPS = {"SETGID": 6, "SETUID": 7, "NET_ADMIN": 12}

NFT = f"""
table inet huisbios
delete table inet huisbios
table inet huisbios {{
  set inside {{ type ipv4_addr; }}
  set ports {{ type inet_service; }}
  set server {{ type ipv4_addr . inet_service; }}
  chain out {{
    type filter hook output priority 0; policy accept;
    meta mark {MARK} ip daddr . udp dport @server accept comment "encrypted, to the VPN server"
    meta skuid {AGENT} meta nfproto ipv4 oifname "{TUNNEL}" accept
    meta skuid {AGENT} counter drop
    ip saddr @inside oifname != "{TUNNEL}" counter drop
  }}
  chain in {{
    type filter hook input priority 0; policy accept;
    iifname "{TUNNEL}" ct state established,related accept
    iifname "{TUNNEL}" tcp dport @ports accept
    iifname "{TUNNEL}" udp dport @ports accept
    iifname "{TUNNEL}" counter drop
    ip daddr @inside counter drop
  }}
  chain through {{
    type filter hook forward priority 0; policy accept;
    iifname "{TUNNEL}" drop
    oifname "{TUNNEL}" drop
  }}
}}
"""


class Refused(Exception):
    pass


def run(*args: str, stdin: str | None = None) -> str:
    try:
        r = subprocess.run(args, input=stdin, capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise Refused(f"{args[0]}: {e}") from None
    if r.returncode:
        raise Refused(f"{args[0]}: {(r.stderr or r.stdout).strip()[:300]}")
    return r.stdout


class Nft:
    name = "nftables"

    def setup(self):
        run("nft", "-f", "-", stdin=NFT)

    def allow(self, addresses: list[str], port: int | None, server: tuple | None):
        lines = [f"flush set inet huisbios {x}" for x in ("inside", "ports", "server")]
        if server:
            lines.append(f"add element inet huisbios server {{ {server[0]} . {server[1]} }}")
        if addresses:
            lines.append(f"add element inet huisbios inside {{ {', '.join(addresses)} }}")
        if port:
            lines.append(f"add element inet huisbios ports {{ {port} }}")
        run("nft", "-f", "-", stdin="\n".join(lines))


class Iptables:
    """For servers whose kernel has no nftables."""
    name = "iptables"
    HEAD = "*filter\n:HB_OUT - [0:0]\n:HB_IN - [0:0]\n"

    def rules(self, addresses, port, server):
        out = [f"-A HB_OUT -m mark --mark {MARK} -d {server[0]} -p udp --dport {server[1]} -j RETURN"] if server else []
        out += [f"-A HB_OUT -m owner --uid-owner {AGENT} -o {TUNNEL} -j RETURN",
                f"-A HB_OUT -m owner --uid-owner {AGENT} -j DROP"]
        out += [f"-A HB_OUT -s {a} ! -o {TUNNEL} -j DROP" for a in addresses]
        out.append(f"-A HB_IN -i {TUNNEL} -m conntrack --ctstate ESTABLISHED,RELATED -j RETURN")
        if port:
            out += [f"-A HB_IN -i {TUNNEL} -p {p} --dport {port} -j RETURN" for p in ("tcp", "udp")]
        out.append(f"-A HB_IN -i {TUNNEL} -j DROP")
        out += [f"-A HB_IN -d {a} -j DROP" for a in addresses]
        return self.HEAD + "\n".join(out) + "\nCOMMIT\n"

    def setup(self):
        self.allow([], None, None)
        run("ip6tables-legacy-restore", "-n", stdin=f"*filter\n:HB_OUT - [0:0]\n-A HB_OUT -m owner --uid-owner {AGENT} -j DROP\nCOMMIT\n")
        for tool in ("iptables-legacy", "ip6tables-legacy"):
            self.jump(tool, "OUTPUT", "HB_OUT")
        self.jump("iptables-legacy", "INPUT", "HB_IN")

    @staticmethod
    def jump(tool, chain, target):
        try:
            run(tool, "-C", chain, "-j", target)
        except Refused:
            run(tool, "-I", chain, "1", "-j", target)

    def allow(self, addresses, port, server):
        run("iptables-legacy-restore", "-n", stdin=self.rules(addresses, port, server))     # replaces both chains in one go


def as_user(uid: int):
    return {"user": uid, "group": GROUP, "extra_groups": []}


# Runs as the torrent user while there is no tunnel: anything that gets out is a failure
PROBE = """
import socket, sys
for host in sys.argv[1:]:
    ip, port = host.rsplit(":", 1)
    six = ":" in ip
    try:
        socket.socket(socket.AF_INET6 if six else socket.AF_INET, socket.SOCK_DGRAM).close()
    except OSError:
        continue          # a server without IPv6
    u = socket.socket(socket.AF_INET6 if six else socket.AF_INET, socket.SOCK_DGRAM)
    try:
        u.sendto(b"huisbios test", (ip, int(port)))
        sys.exit("a UDP packet got out to " + host)
    except OSError: pass
    t = socket.socket(socket.AF_INET6 if six else socket.AF_INET, socket.SOCK_STREAM)
    t.settimeout(1)
    try:
        t.connect((ip, int(port)))
        sys.exit("a connection got out to " + host)
    except OSError: pass
"""


class Boot:
    def __init__(self):
        self.lock = threading.RLock()
        self.firewall = None
        self.problem = ""
        self.agent: subprocess.Popen | None = None
        self.address: str | None = None
        self.dns = ""
        self.port: int | None = None
        self.server: tuple | None = None
        # Linux sends goodbyes for connections whose program is already gone. Those belong to no
        # user, so they are stopped by address, also long after the tunnel is closed.
        self.used: list[str] = []
        self.stopping = False
        self.usenet: subprocess.Popen | None = None
        self.usenet_env = {"USENET_KEY": secrets.token_hex(16), "USENET_SOCKET": str(RUN / "agent" / "usenet.sock")}

    # rules
    def close_everything(self) -> None:
        errors = []
        for option in (Nft(), Iptables()):
            try:
                option.setup()
                self.firewall = option
                break
            except Refused as e:
                errors.append(str(e))
        if not self.firewall:
            raise Refused("This server's kernel refused the firewall rules. " + " | ".join(errors))
        for family in ("-4", "-6"):
            try:
                run("ip", family, "rule", "add", "uidrange", f"{AGENT}-{AGENT}", "lookup", TABLE, "priority", "100")
                run("ip", family, "route", "replace", "unreachable", "default", "table", TABLE, "metric", "9999")
            except Refused:
                if family == "-4" or Path("/proc/net/if_inet6").exists() and Path("/proc/net/if_inet6").read_text():
                    raise

    def prove(self) -> None:
        targets = ["1.1.1.1:443", "127.0.0.1:" + os.environ.get("OWNER_PORT", "8700"), "127.0.0.11:53", "[::1]:53"]
        for line in run("ip", "-4", "route", "show", "default").splitlines():
            if "via" in line.split():
                targets.append(line.split()[line.split().index("via") + 1] + ":53")
        targets = [t.replace("[", "").replace("]", "") for t in targets]
        r = subprocess.run([sys.executable, "-I", "-c", PROBE, *targets], capture_output=True, text=True, timeout=60, **as_user(AGENT))
        if r.returncode:
            raise Refused("The test of the VPN lock failed: " + r.stderr.strip()[-200:])

    # tunnel
    def make_tunnel(self, c: dict) -> None:
        run("ip", "link", "add", TUNNEL, "type", "wireguard")
        run("wg", "set", TUNNEL, "fwmark", MARK, "private-key", "/dev/stdin", "peer", c["peer_key"], "allowed-ips", "0.0.0.0/0",
            "endpoint", f"{c['endpoint']}:{c['endpoint_port']}", "persistent-keepalive", "25", stdin=c["private_key"] + "\n")

    def handshake(self) -> float | None:
        """Seconds since the VPN server last proved it is there."""
        try:
            last = int(run("wg", "show", TUNNEL, "latest-handshakes").split()[1])
        except (Refused, IndexError, ValueError):
            return None
        return max(0.0, time.time() - last) if last else None

    def up(self, c: dict) -> None:
        c = check(c)
        with self.lock:
            if self.problem:
                raise Refused(self.problem)
            self.down()
            if any(c["address"] == x.split("/")[0] for x in run("ip", "-4", "-o", "addr").split()):
                raise Refused("The VPN gave an address that this server already uses. Try again.")
            self.used = [a for a in self.used if a != c["address"]][-50:] + [c["address"]]
            self.firewall.setup()        # from scratch each time, whatever happened before
            self.firewall.allow(self.used, None, None)
            self.prove()
            try:
                self.make_tunnel(c)
                self.server = (c["endpoint"], c["endpoint_port"])
                self.firewall.allow(self.used, None, self.server)
                run("ip", "addr", "add", c["address"] + "/32", "dev", TUNNEL)
                run("ip", "link", "set", TUNNEL, "mtu", "1380", "up")
                run("ip", "-4", "rule", "add", "from", c["address"], "lookup", TABLE, "priority", "101")
                self.address, self.dns = c["address"], c["dns"]
                run("ip", "route", "replace", "default", "dev", TUNNEL, "table", TABLE, "metric", "1")
                for _ in range(60):
                    if self.handshake() is not None:
                        break
                    time.sleep(.25)
                else:
                    raise Refused("The VPN server did not answer.")
                self.start_agent()
            except BaseException:
                self.down()
                raise

    def down(self) -> None:
        with self.lock:
            self.stop_agent()
            for args in (["route", "del", "default", "dev", TUNNEL, "table", TABLE], ["link", "del", TUNNEL],
                         ["-4", "rule", "del", "from", self.address or "0.0.0.0", "lookup", TABLE]):
                try:
                    run("ip", *args)
                except Refused:
                    pass
            self.address = self.port = self.server = None
            try:
                self.firewall.allow(self.used, None, None)
            except Refused:
                self.firewall.setup()
                self.firewall.allow(self.used, None, None)

    def open_port(self, port) -> None:
        if not isinstance(port, int) or not 1024 <= port <= 65535:
            raise Refused("Not a usable port.")
        with self.lock:
            if not self.address:
                raise Refused("The VPN is off.")
            self.firewall.allow(self.used, port, self.server)
            self.port = port

    # torrent client
    def start_agent(self) -> None:
        env = {"PATH": os.environ["PATH"], "HOME": "/tmp", "TMPDIR": "/tmp", "PYTHONUNBUFFERED": "1", "PYTHONDONTWRITEBYTECODE": "1",
               "LD_PRELOAD": os.environ.get("DNS_LIB", "/usr/local/lib/huisbios-dns.so"), "VPN_DNS": self.dns, "VPN_ADDRESS": self.address,
               "DOWNLOADS": os.environ.get("DOWNLOADS", "/downloads"), "AGENT_SOCKET": str(RUN / "agent" / "agent.sock")}
        self.agent = subprocess.Popen([sys.executable, "-m", "server.torrent.agent"], env=env, umask=0o002, **as_user(AGENT))

    def start_usenet(self) -> None:
        """NZB downloads use the normal connection, over SSL. As its own user it can't read the settings."""
        env = {"PATH": os.environ["PATH"], "HOME": "/tmp", "TMPDIR": "/tmp", "PYTHONUNBUFFERED": "1", "PYTHONDONTWRITEBYTECODE": "1",
               "DOWNLOADS": os.environ.get("DOWNLOADS", "/downloads")} | self.usenet_env
        self.usenet = subprocess.Popen([sys.executable, "-m", "server.usenet.agent"], env=env, umask=0o002, **as_user(USENET))

    def stop_agent(self) -> None:
        if not self.agent:
            return
        self.agent.terminate()
        try:
            self.agent.wait(8)
        except subprocess.TimeoutExpired:
            self.agent.kill()
            self.agent.wait()
        self.agent = None

    def watch(self) -> None:
        while not self.stopping:
            time.sleep(3)
            with self.lock:
                if self.usenet and self.usenet.poll() is not None and not self.stopping:
                    print("NZB downloader stopped unexpectedly, starting it again.", flush=True)
                    self.start_usenet()
                if not self.address or self.stopping:
                    continue
                age = self.handshake()
                if age is None or age > DEAD_AFTER:
                    print("VPN connection lost: torrent client stopped.", flush=True)
                    self.down()
                elif self.agent and self.agent.poll() is not None:
                    print("Torrent client stopped unexpectedly, starting it again.", flush=True)
                    self.start_agent()

    # orders from the web app
    def answer(self, order: dict) -> dict:
        do = order.get("do")
        if do == "up":
            self.up(order)
        elif do == "down":
            if self.firewall:
                self.down()
        elif do == "port":
            self.open_port(order.get("port"))
        elif do != "status":
            raise Refused("Unknown order.")
        with self.lock:
            return {"problem": self.problem, "firewall": self.firewall.name if self.firewall else None, "up": self.address is not None,
                    "address": self.address, "handshake": self.handshake() if self.address else None, "port": self.port}

    def listen(self) -> None:
        path = RUN / "boot.sock"
        path.unlink(missing_ok=True)
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.bind(str(path))
        os.chmod(path, 0o660)
        s.listen(8)

        def serve():
            while True:
                c, _ = s.accept()
                threading.Thread(target=self.one, args=(c,), daemon=True).start()
        threading.Thread(target=serve, daemon=True).start()

    def one(self, c: socket.socket) -> None:
        with c:
            c.settimeout(5)
            _, uid, _ = struct.unpack("3i", c.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
            if uid != WEB:           # the torrent client may not give orders
                return
            try:
                order = json.loads(c.makefile("rb").readline(10_000))
                c.settimeout(None)
                reply = {"ok": True, **self.answer(order)}
            except (Refused, subprocess.TimeoutExpired) as e:
                reply = {"ok": False, "error": str(e)}
            except (ValueError, KeyError, TypeError, AttributeError, OSError):
                reply = {"ok": False, "error": "Not understood."}
            try:
                c.sendall(json.dumps(reply).encode() + b"\n")
            except OSError:
                pass


def check(c: dict) -> dict:
    """Everything below ends up in commands run as root, so every value is parsed first."""
    def key(name):
        raw = base64.b64decode(str(c[name]), validate=True)
        if len(raw) != 32:
            raise Refused("Not a WireGuard key.")
        return base64.b64encode(raw).decode()
    try:
        port = int(c["endpoint_port"])
        if not 0 < port < 65536:
            raise ValueError
        address = ipaddress.IPv4Address(c["address"])
        if address.is_loopback or address.is_unspecified or address.is_multicast:
            raise ValueError
        return {"private_key": key("private_key"), "peer_key": key("peer_key"), "address": str(address),
                "endpoint": str(ipaddress.IPv4Address(c["endpoint"])), "endpoint_port": port, "dns": str(ipaddress.IPv4Address(c["dns"]))}
    except (ValueError, KeyError, TypeError):
        raise Refused("The VPN settings are not complete or not valid.") from None


def may(*names: str) -> bool:
    line = next(x for x in Path("/proc/self/status").read_text().splitlines() if x.startswith("CapEff"))
    return all(int(line.split()[1], 16) >> CAPS[n] & 1 for n in names)


def main(boot: Boot | None = None) -> int:
    command = [sys.executable, "-m", "server"]
    if os.geteuid() != 0:
        # an older compose file: everything works except torrents
        os.execvpe(command[0], command, os.environ | {"TORRENTS": "compose"})
    if not may("SETUID", "SETGID"):
        sys.exit("Use the cap_add lines from docker-compose.yml, or remove the user: line to run without torrents.")
    os.setgroups([])
    os.setgid(GROUP)
    os.umask(0o007)
    (RUN / "agent").mkdir(parents=True, exist_ok=True)
    os.chmod(RUN, 0o750)
    os.chmod(RUN / "agent", 0o1770)         # sticky: the clients can't replace each other's socket
    os.environ["XTABLES_LOCKFILE"] = str(RUN / "xtables.lock")

    boot = boot or Boot()
    if not may("NET_ADMIN"):
        boot.problem = "The container needs the NET_ADMIN line from docker-compose.yml."
    else:
        try:
            boot.close_everything()
            boot.prove()
        except (Refused, subprocess.TimeoutExpired) as e:
            boot.problem = str(e)
    print(boot.problem or f"VPN lock active ({boot.firewall.name}).", flush=True)
    boot.listen()
    boot.start_usenet()
    web = subprocess.Popen(command, env=os.environ | {"TORRENTS": "on", "HOME": "/tmp"} | boot.usenet_env, umask=0o077, **as_user(WEB))

    def stop(*_):
        web.terminate()
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    threading.Thread(target=boot.watch, daemon=True).start()
    code = web.wait()
    boot.stopping = True
    boot.usenet.terminate()
    if boot.firewall:
        boot.down()
    try:
        boot.usenet.wait(10)
    except subprocess.TimeoutExpired:
        boot.usenet.kill()
    return max(code, 0)


if __name__ == "__main__":
    sys.exit(main())

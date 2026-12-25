"""The leak test with the real image, the real compose file and real WireGuard. Runs in GitHub's build."""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

from tests.vpn.check import Side, check

ROOT = Path(__file__).parents[2]
WORK = Path("/srv/hb")
IMAGE = "huisbios:test"


def sh(*a, stdin=None):
    r = subprocess.run(a, input=stdin, capture_output=True, text=True)
    if r.returncode:
        raise SystemExit(f"{' '.join(a)[:300]}\n{r.stdout}{r.stderr}")
    return r.stdout.strip()


def ip(name):
    return sh("docker", "inspect", "-f", "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}", name)


class Docker(Side):
    owner, dead_after = "http://127.0.0.1:8700", 230

    def lab(self, *a):
        n = sh("docker", "exec", "lab", "python", "-m", "tests.vpn.lab", *a)
        if a == ("leaks",):         # also what tried to leave through the normal gateway
            line = next(x for x in sh("sudo", "nft", "list", "table", "inet", "hbtrap").splitlines() if "packets" in x)
            n = str(int(n) + int(line.split("packets ")[1].split()[0]))
        return n

    def inside(self, code, uid=0):
        return sh("docker", "exec", *(["-u", f"{uid}:100"] if uid else []), "huisbios", "python", "-c", code)

    def cut(self):
        sh("docker", "exec", "lab", "wg", "set", "wg0", "peer", self.public, "remove")

    def restore(self):
        sh("docker", "exec", "lab", "wg", "set", "wg0", "peer", self.public, "allowed-ips", "10.77.0.2/32")

    def file(self, name):
        return WORK / "Torrent downloads/Manual downloads" / f"{name}.bin"


def main(firewall):
    print(f"With {firewall}:", flush=True)
    if firewall == "iptables":
        sh("sudo", "modprobe", "-a", "iptable_filter", "ip6table_filter")
    subprocess.run(["docker", "rm", "-f", "huisbios", "lab"], capture_output=True)
    subprocess.run("docker network rm hb; sudo nft delete table inet hbtrap; sudo rm -rf " + str(WORK), shell=True, capture_output=True)
    for d in ("config", "Torrent downloads"):
        sh("sudo", "mkdir", "-p", str(WORK / d))
        sh("sudo", "chown", "99:100", str(WORK / d))
        sh("sudo", "chmod", "775", str(WORK / d))
    net = sh("docker", "network", "create", "hb")[:12]
    wg = lambda *a, **k: sh("docker", "run", "-i", "--rm", IMAGE, "wg", *a, **k)
    keys = [wg("genkey") for _ in range(2)]
    pubs = [wg("pubkey", stdin=k) for k in keys]

    service = json.loads(sh("docker", "compose", "-f", str(ROOT / "docker-compose.yml"), "config", "--format", "json"))["services"]["huisbios"]
    service["image"] = IMAGE
    service["networks"] = {"hb": None}
    service["environment"]["IP_CHECK"] = ""
    service["volumes"] = [f"{WORK}/config:/config", f"{WORK}/Torrent downloads:/downloads"] + (["/bin/false:/usr/sbin/nft:ro"] if firewall == "iptables" else [])
    service["restart"] = "no"
    file = Path("/tmp/hb-compose.json")
    file.write_text(json.dumps({"services": {"huisbios": service}, "networks": {"hb": {"external": True}}}))
    sh("docker", "compose", "-f", str(file), "up", "-d")
    mine = ip("huisbios")
    card = sh("docker", "exec", "huisbios", "cat", "/sys/class/net/eth0/address")
    sh("docker", "run", "-d", "--name", "lab", "--network", "hb", "--user", "0", "--cap-add", "NET_ADMIN", "-v", f"{ROOT}/tests:/srv/tests:ro",
       "-e", f"LAB_PRIVATE={keys[0]}", "-e", f"LAB_CLIENT={pubs[1]}", IMAGE, "python", "-m", "tests.vpn.lab", "serve", card)
    sh("sudo", "nft", "-f", "-", stdin=f"""table inet hbtrap {{ chain c {{ type filter hook prerouting priority -400; policy accept;
        iifname != "br-{net}" accept
        ether saddr != {card} accept      # the test VPN server passes tunnel traffic on, as a real one does
        ip daddr {ip('lab')} accept
        ip saddr {mine} tcp sport {{ 8700, 8701 }} accept
        meta nfproto ipv4 counter log prefix "HBLEAK "
        }}
        }}""")
    for _ in range(60):
        if "lab ready" in sh("docker", "logs", "lab"):
            break
        time.sleep(1)
    for _ in range(60):
        log = subprocess.run(["docker", "logs", "huisbios"], capture_output=True, text=True).stdout
        if log.strip():
            break
        time.sleep(1)
    assert f"VPN lock active ({firewall})" in log, log
    side = Docker()
    side.public, side.outside = pubs[1], ip("lab") + ":7000"
    side.config = (f"[Interface]\nPrivateKey={keys[1]}\nAddress=10.77.0.2/32\nDNS=10.77.0.1\n[Peer]\nPublicKey={pubs[0]}\n"
                   f"AllowedIPs=0.0.0.0/0\nEndpoint={ip('lab')}:51820\n")
    try:
        check(side)
    except BaseException:
        show = "nft list ruleset; iptables-legacy -nvL; ip rule; ip route show table 51; ip addr show wg0; ip -s link show wg0; wg show; cat /proc/net/tcp; grep -E 'TcpExt|IpExt' /proc/net/netstat; sysctl net.ipv4.conf.all.rp_filter net.ipv4.conf.wg0.rp_filter; cat /proc/net/ip_mr_vif; grep -H . /proc/sys/net/ipv4/conf/*/rp_filter"
        for n, c in (("huisbios", show), ("lab", "wg show; ip route; ip -s link show wg0; cat /proc/net/tcp")):
            r = subprocess.run(["docker", "exec", n, "sh", "-c", c], capture_output=True, text=True)
            if n == "lab":
                print(subprocess.run("sudo dmesg | grep HBLEAK | tail -20; docker exec lab nft list table inet lab", shell=True, capture_output=True, text=True).stdout)
            print(f"--- inside {n}\n{r.stdout[-7000:]}{r.stderr[-500:]}")
        for n in ("huisbios", "lab"):
            r = subprocess.run(["docker", "logs", n], capture_output=True, text=True)
            print(f"--- {n}\n{r.stdout[-3000:]}{r.stderr[-3000:]}")
        raise


if __name__ == "__main__":
    for kind in sys.argv[1:] or ["nftables", "iptables"]:
        main(kind)

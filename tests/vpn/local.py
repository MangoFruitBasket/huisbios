"""The leak test without Docker or WireGuard: a plain cable plays the tunnel. Needs root."""
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

from server.torrent import boot
from tests.vpn import lab
from tests.vpn.check import Side, check

ROOT = Path(__file__).parents[2]
UP = Path("/tmp/lab-up")
KEY = "A" * 42 + "E="


class CableBoot(boot.Boot):
    def make_tunnel(self, c):
        lab.sh("ip", "link", "add", "name", "wg0", "type", "veth", "peer", "name", "wg0", "netns", "hblab")
        lab.sh("ip", "-n", "hblab", "addr", "add", lab.INSIDE + "/24", "dev", "wg0")
        lab.sh("ip", "-n", "hblab", "link", "set", "wg0", "mtu", "1380", "up")

    def handshake(self):
        if not Path("/sys/class/net/wg0").exists():
            return None
        return max(0, time.time() - UP.stat().st_mtime) if not UP.read_text() else 0


class Local(Side):
    owner, outside, dead_after = "http://198.51.100.2:8700", "198.51.100.1:7000", 60
    config = f"[Interface]\nPrivateKey={KEY}\nAddress={lab.CLIENT}/32\nDNS={lab.INSIDE}\n[Peer]\nPublicKey={KEY}\nEndpoint=198.51.100.1:51820\n"

    def lab(self, *a):
        return lab.sh("ip", "netns", "exec", "hblab", sys.executable, "-m", "tests.vpn.lab", *a)

    def inside(self, code, uid=0):
        who = ["setpriv", f"--reuid={uid}", "--regid=100", "--clear-groups"] if uid else []
        return lab.sh("ip", "netns", "exec", "hbhome", *who, sys.executable, "-c", code)

    def cut(self):
        lab.sh("ip", "-n", "hblab", "link", "set", "wg0", "down")
        UP.write_text("")
        os.utime(UP, (time.time() - 170,) * 2)

    def restore(self):
        UP.write_text("up")

    def file(self, name):
        return Path("/tmp/hb-down/Torrent downloads/Manual downloads") / f"{name}.bin"


def main():
    if "boot" in sys.argv:
        return boot.main(CableBoot())
    for n in ("hbhome", "hblab"):
        subprocess.run(["ip", "netns", "del", n], capture_output=True)
        lab.sh("ip", "netns", "add", n)
    lab.sh("ip", "-n", "hbhome", "link", "add", "name", "eth0", "type", "veth", "peer", "name", "eth0", "netns", "hblab")
    for n, a in (("hbhome", "198.51.100.2"), ("hblab", "198.51.100.1")):
        for c in (["link", "set", "lo", "up"], ["addr", "add", a + "/24", "dev", "eth0"], ["link", "set", "eth0", "up"]):
            lab.sh("ip", "-n", n, *c)
    lab.sh("ip", "-n", "hbhome", "route", "add", "default", "via", "198.51.100.1")
    for d, owner in (("/tmp/hb-config", (99, 100)), ("/tmp/hb-down", (99, 100)), ("/tmp/huisbios", None), ("/tmp/lab", None)):
        shutil.rmtree(d, ignore_errors=True)
        if owner:
            os.mkdir(d)
            os.chown(d, *owner)
            os.chmod(d, 0o775)
    UP.write_text("up")
    env = {k: v for k, v in os.environ.items() if "PROXY" not in k.upper() and k != "SSL_CERT_FILE"} | {"CONFIG_DIR": "/tmp/hb-config", "DOWNLOADS": "/tmp/hb-down", "IP_CHECK": "", "DNS_LIB": "/tmp/hbdns.so", "PYTHONDONTWRITEBYTECODE": "1"}
    card = lab.sh("ip", "netns", "exec", "hbhome", "cat", "/sys/class/net/eth0/address")
    ns = lambda n, *a: subprocess.Popen(["ip", "netns", "exec", n, sys.executable, *a], cwd=ROOT, env=env)
    procs = [ns("hblab", "-c", f"from tests.vpn import lab; lab.serve('{card}')")]
    while not Path("/tmp/lab/ready").exists():
        time.sleep(.2)
    procs.append(ns("hbhome", "-m", "tests.vpn.local", "boot"))
    time.sleep(4)
    # the test itself talks to Huisbios over its own loopback, so that isn't counted as a leak
    try:
        code = "from tests.vpn.local import Local; from tests.vpn.check import check; Local.owner='http://127.0.0.1:8700'; check(Local())"
        return ns("hbhome", "-c", code).wait(570)
    finally:
        for p in reversed(procs):
            p.terminate()
            p.wait(20)


if __name__ == "__main__":
    sys.exit(main())

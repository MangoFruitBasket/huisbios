"""Keeps the VPN connected and passes orders to the torrent client.

Runs in the web app, without special rights. It can ask boot.py for a tunnel, but
can't change or skip the rules that lock the torrent client in.
"""
from __future__ import annotations

import asyncio
import base64
import configparser
import ipaddress
import json
import os
import socket
import ssl
import time
from pathlib import Path

import httpx

from ..connectors import ConnectorError
from ..diary import note
from ..store import Store

RUN = Path(os.environ.get("BOOT_DIR", "/tmp/huisbios"))
PIA_CA = (Path(__file__).parent / "pia-ca.crt").read_text()
PIA_LIST = "https://serverlist.piaservers.net/vpninfo/servers/v6"
PIA_TOKEN = "https://www.privateinternetaccess.com/api/client/v2/token"
MY_IP = os.environ.get("IP_CHECK", "https://api.ipify.org")      # empty: don't compare addresses
RETRY = (5, 15, 30, 60, 120, 300)
ASKS = 5                # times that boot.py is asked whether the tunnel is up, before no answer counts as no tunnel
PATIENCE = 45           # seconds that a search waits for the VPN after a start or a drop


async def wg(command: str, stdin: str = "") -> str:
    p = await asyncio.create_subprocess_exec("wg", command, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE)
    out, _ = await p.communicate(stdin.encode())
    if p.returncode:
        raise ConnectorError("Could not make a WireGuard key.")
    return out.decode().strip()


def parse_config(text: str) -> dict:
    """Reads the WireGuard file that a VPN provider lets you download."""
    ini = configparser.ConfigParser(strict=False, interpolation=None)
    try:
        ini.read_string(text)
        own, peer = ini["Interface"], ini["Peer"]
        v4 = lambda s: next(x.strip().split("/")[0] for x in s.split(",") if ":" not in x)
        host, port = peer["Endpoint"].rsplit(":", 1)
        out = {"private_key": own["PrivateKey"].strip(), "address": v4(own["Address"]), "dns": v4(own["DNS"]),
               "peer_key": peer["PublicKey"].strip(), "endpoint": host.strip(), "endpoint_port": int(port)}
        ipaddress.IPv4Address(out["address"])
        ipaddress.IPv4Address(out["dns"])
        for k in ("private_key", "peer_key"):
            if len(base64.b64decode(out[k], validate=True)) != 32:
                raise ValueError
    except (configparser.Error, KeyError, ValueError, StopIteration):
        raise ConnectorError("This is not a complete WireGuard file. It needs PrivateKey, Address, DNS, PublicKey and Endpoint.") from None
    if peer.get("PresharedKey"):
        raise ConnectorError("Files with a PresharedKey are not supported yet.")
    return out


class Pia:
    def __init__(self, username: str = "", password: str = ""):
        self.username, self.password = username, password

    @staticmethod
    async def ask(method: str, url: str, **kw):
        try:
            async with httpx.AsyncClient(timeout=20, follow_redirects=True) as web:
                return await web.request(method, url, **kw)
        except httpx.HTTPError:
            raise ConnectorError("Private Internet Access can't be reached.") from None

    async def regions(self) -> list[dict]:
        r = await self.ask("GET", PIA_LIST)
        try:
            data = json.loads(r.text.split("\n", 1)[0])
            return sorted(({"id": x["id"], "name": x["name"], "ports": bool(x.get("port_forward")), "servers": x["servers"]["wg"]}
                           for x in data["regions"] if not x.get("offline") and x["servers"].get("wg")), key=lambda x: x["name"])
        except (ValueError, KeyError, TypeError):
            raise ConnectorError("Private Internet Access sent an unexpected server list.") from None

    async def token(self) -> str:
        r = await self.ask("POST", PIA_TOKEN, data={"username": self.username, "password": self.password})
        if r.status_code in (401, 403):
            raise ConnectorError("Private Internet Access rejected this username or password.")
        try:
            return r.json()["token"]
        except (ValueError, KeyError, TypeError):
            raise ConnectorError(f"Private Internet Access did not accept the login (error {r.status_code}).") from None

    async def tunnel(self, region: str, attempt: int) -> tuple[dict, dict]:
        """Returns the tunnel settings, and what is needed to ask for a port."""
        found = next((x for x in await self.regions() if x["id"] == region), None)
        if not found:
            raise ConnectorError("This VPN location is not available now. Choose another one.")
        server = found["servers"][attempt % len(found["servers"])]
        token = await self.token()
        private = await wg("genkey")
        # PIA's servers use its own certificate authority and are reached by address
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.load_verify_locations(cadata=PIA_CA)
        try:
            async with httpx.AsyncClient(verify=ctx, timeout=15, trust_env=False) as web:
                r = await web.get(f"https://{server['ip']}:1337/addKey", params={"pt": token, "pubkey": await wg("pubkey", private)},
                                  headers={"host": f"{server['cn']}:1337"}, extensions={"sni_hostname": server["cn"]})
            a = r.json()
            if a.get("status") != "OK":
                raise ValueError
            return ({"private_key": private, "address": a["peer_ip"].split("/")[0], "dns": a["dns_servers"][0], "peer_key": a["server_key"],
                     "endpoint": server["ip"], "endpoint_port": a["server_port"]},
                    {"gateway": a["server_vip"], "host": server["cn"], "ca": PIA_CA, "token": token} if found["ports"] else {})
        except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError, AttributeError):
            raise ConnectorError("The VPN server did not accept the connection. Trying another one.") from None


class Vpn:
    def __init__(self, store: Store):
        self.store = store
        self.mode = os.environ.get("TORRENTS", "compose")        # "on" when boot.py is in charge
        self.state, self.message = "off", ""
        self.since = self.away = time.monotonic()               # when the state last changed, and since when there is no VPN
        self.seen: dict = {}
        self.wake = asyncio.Event()
        self.turn = asyncio.Lock()
        self.agent = httpx.AsyncClient(transport=httpx.AsyncHTTPTransport(uds=str(RUN / "agent" / "agent.sock")), base_url="http://agent", timeout=60)
        self.port_order: dict = {}
        self.port_due = 0.0

    # settings
    def config(self) -> dict:
        return self.store.get("vpn", {})

    def public(self) -> dict:
        c = self.config()
        return {"provider": c.get("provider"), "username": c.get("username", ""), "region": c.get("region", ""), "on": bool(c.get("on")),
                "saved": bool(c.get("password") or c.get("tunnel")), "keep_port": c.get("keep_port")}

    async def save(self, c: dict) -> None:
        self.store.put("vpn", c)
        async with self.turn:
            await self.disconnect()
        self.wake.set()

    async def switch(self, on: bool) -> None:
        c = self.config()
        if on and not c.get("provider"):
            raise ConnectorError("Set up the VPN first.")
        await self.save(c | {"on": on})

    def now(self, state: str, message: str | None = None) -> None:
        """Every change goes in the log, so that a short drop can be found afterwards."""
        self.message = self.message if message is None else message
        if state == self.state:
            return
        at = time.monotonic()
        note("vpn", state=state, before=self.state, seconds=round(at - self.since, 1), **({"why": message} if message else {}))
        if self.state == "on":
            self.away = at
        self.state, self.since = state, at

    # talking to boot.py and to the client
    async def boot(self, **order) -> dict:
        try:
            r, w = await asyncio.wait_for(asyncio.open_unix_connection(str(RUN / "boot.sock")), 5)
            try:
                w.write(json.dumps(order).encode() + b"\n")
                await w.drain()
                answer = json.loads(await asyncio.wait_for(r.readline(), 90))
            finally:
                w.close()
        except (OSError, ValueError, TimeoutError):
            raise ConnectorError("The VPN part of Thuisbios doesn't answer. Restart the container.") from None
        if not answer["ok"]:
            raise ConnectorError(answer["error"])
        return answer

    async def up(self) -> bool:
        """No answer in time says that this app was too busy to hear it, not that the tunnel is gone. Asking again is safe:
        boot.py watches the tunnel by itself, and its rules let nothing out without it."""
        end = time.monotonic() + 60
        for left in range(ASKS - 1, -1, -1):
            try:
                return (await self.boot(do="status"))["up"]
            except ConnectorError as e:
                note("vpn: no answer from boot", error=str(e), asks_left=left)
                if not left or time.monotonic() > end:
                    raise
            await asyncio.sleep(1)

    async def ask_outside(self, method: str, path: str, **kw):
        """For what goes to a site through the VPN. After a start or a short drop the VPN is there again within seconds,
        so this waits for it. Not when it has been away for longer: then waiting doesn't help."""
        while self.mode == "on" and self.state != "on" and self.config().get("on") and time.monotonic() - self.away < PATIENCE:
            await asyncio.sleep(.2)
        if self.state != "on":
            raise ConnectorError("The VPN is not connected, so this site can't be asked.")
        return await self.ask(method, path, **kw)

    async def ask(self, method: str, path: str, **kw):
        if self.state != "on":
            raise ConnectorError("The VPN is not connected, so the torrent client is off.")
        try:
            r = await self.agent.request(method, path, **kw)
        except httpx.HTTPError:
            raise ConnectorError("The torrent client doesn't answer. It may still be starting.") from None
        body = r.json() if r.content else None
        if r.status_code >= 400:
            detail = body.get("detail") if isinstance(body, dict) else None
            raise ConnectorError(detail if isinstance(detail, str) else "The torrent client refused this.")
        return body

    # connection
    async def connect(self, attempt: int) -> None:
        c = self.config()
        self.now("connecting")
        self.seen, self.port_order = {}, {}
        if c["provider"] == "pia":
            tunnel, port = await Pia(c["username"], c["password"]).tunnel(c["region"], attempt)
        else:
            tunnel, port = dict(c["tunnel"]), {}
            try:
                found = await asyncio.get_running_loop().getaddrinfo(tunnel["endpoint"], None, family=socket.AF_INET)
                tunnel["endpoint"] = found[0][4][0]
            except OSError:
                raise ConnectorError("The address of the VPN server can't be found.") from None
        await self.boot(do="up", **tunnel)
        for _ in range(100):
            try:
                await self.agent.get("/status")
                break
            except httpx.HTTPError:
                await asyncio.sleep(.1)
        else:
            raise ConnectorError("The torrent client did not start. See the container's log.")
        self.now("on", "")
        self.seen = {"since": time.time(), "address": None, "own": None, "port": None, "port_error": ""}
        self.port_order, self.port_due = port, 0
        if c["provider"] == "wireguard" and c.get("keep_port"):
            await self.use_port(c["keep_port"])
        asyncio.create_task(self.compare())

    async def disconnect(self) -> None:
        self.now("off")
        self.seen, self.port_order = {}, {}
        if self.mode == "on":
            try:
                await self.boot(do="down")
            except ConnectorError:
                pass

    async def compare(self) -> None:
        """What the outside world sees: your own address, and that of the torrent client."""
        if not MY_IP:
            return
        async def own():
            async with httpx.AsyncClient(timeout=10) as web:
                return (await web.get(MY_IP)).text.strip()

        async def client():
            return base64.b64decode((await self.ask("POST", "/fetch", json={"url": MY_IP}))["data"]).decode().strip()
        for key, make in (("own", own), ("address", client)):
            try:
                self.seen[key] = str(ipaddress.ip_address(await make()))
            except (httpx.HTTPError, ConnectorError, KeyError, ValueError):
                pass

    async def use_port(self, port: int) -> None:
        await self.ask("PUT", f"/port/{port}")
        await self.boot(do="port", port=port)
        self.seen["port"] = port

    async def renew_port(self) -> None:
        o = self.port_order
        try:
            if not o.get("payload"):
                a = await self.ask("POST", "/pia-port", json=o)
                port = json.loads(base64.b64decode(a["payload"]))["port"]
                o |= {"payload": a["payload"], "signature": a["signature"], "port": port}
            await self.ask("POST", "/pia-port", json={k: v for k, v in o.items() if k != "port"})
            if self.seen.get("port") != o["port"]:
                await self.use_port(o["port"])
            self.seen["port_error"] = ""
            self.port_due = time.monotonic() + 15 * 60
        except (ConnectorError, KeyError, ValueError, TypeError) as e:
            self.seen["port_error"] = str(e) if isinstance(e, ConnectorError) else "The port could not be opened."
            o.pop("payload", None)
            self.port_due = time.monotonic() + 60

    async def keep(self) -> None:
        """Connects, watches and reconnects for as long as the app runs."""
        if self.mode != "on":
            return
        fails = 0
        while True:
            wait = 5.0
            async with self.turn:
                try:
                    if not self.config().get("on"):
                        self.now("off")
                        fails = 0
                    elif self.state != "on":
                        await self.connect(fails)
                        fails = 0
                    elif not await self.up():
                        self.now("waiting", "The connection was lost.")
                        wait = .1
                    elif self.port_order and time.monotonic() > self.port_due:
                        await self.renew_port()
                except ConnectorError as e:
                    self.now("waiting", str(e))
                    wait = RETRY[min(fails, len(RETRY) - 1)]
                    fails += 1
                    try:
                        await self.boot(do="down")
                    except ConnectorError:
                        pass
                except Exception as e:      # this loop must never end
                    print("VPN manager:", repr(e), flush=True)
                    self.now("waiting", "Something unexpected went wrong. See the container's log.")
                    note.failed("vpn, unexpected", e)
                    wait = 30
            try:
                await asyncio.wait_for(self.wake.wait(), wait)
                fails = 0
            except TimeoutError:
                pass
            self.wake.clear()

    async def status(self) -> dict:
        out = {"state": self.state, "message": self.message, "setup": self.public(), **self.seen}
        if self.mode != "on":
            return out | {"state": "unavailable", "message": "Your compose file doesn't have the torrent lines yet. See the README, under Torrents."}
        try:
            boot = await self.boot(do="status") if self.state != "connecting" else {}
        except ConnectorError as e:
            return out | {"state": "unavailable", "message": str(e)}
        if boot.get("problem"):
            return out | {"state": "unavailable", "message": boot["problem"]}
        return out

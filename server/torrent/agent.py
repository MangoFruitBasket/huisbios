"""The torrent client. Runs as a user that can only reach the VPN tunnel (see boot.py).

Huisbios talks to it through a socket file, so it needs no network for that either.
"""
from __future__ import annotations

import asyncio
import base64
import json
import os
import re
import shutil
import signal
import ssl
import sys
import time
from pathlib import Path
from typing import Literal
from urllib.parse import urljoin

import httpx
import libtorrent as lt
import uvicorn
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

MAPPED = Path(os.environ["DOWNLOADS"])
ROOT = MAPPED / "Torrent downloads"
STATE = ROOT / ".huisbios"
ADDRESS = os.environ["VPN_ADDRESS"]
# Everything lands in one of these, inside the mapped Downloads folder
PLACES = {"film": "Movie Downloads", "series": "TV Downloads", "manual": "Manual downloads"}
# Series are kept on the disk of the series folder when that's possible: then the library can use the very same file
SERIES = Path(os.environ.get("SERIES_DIR", "/series"))
SHARED = ".huisbios-torrents"
HASH = r"^[0-9a-f]{40}$"
MAX_FETCH = 20 * 1024 * 1024


class Add(BaseModel):
    magnet: str | None = Field(None, max_length=20_000)
    file: str | None = Field(None, max_length=30_000_000)       # base64
    place: Literal["film", "series", "manual"] = "manual"


class Files(BaseModel):
    wanted: list[int]


class Settings(BaseModel):
    down_kb: int = Field(0, ge=0)
    up_kb: int = Field(0, ge=0)
    ratio: float = Field(1.0, ge=0)
    active: int = Field(5, ge=1, le=100)


class Fetch(BaseModel):
    url: str = Field(max_length=4000)
    headers: dict[str, str] = {}


class Pia(BaseModel):
    gateway: str
    host: str
    ca: str
    token: str = ""
    payload: str = ""
    signature: str = ""


class Client:
    def __init__(self):
        self.settings = Settings()
        self.session = lt.session({
            "listen_interfaces": f"{ADDRESS}:6881", "outgoing_interfaces": ADDRESS,
            "enable_dht": True, "enable_lsd": False, "enable_upnp": False, "enable_natpmp": False,
            "dht_bootstrap_nodes": "dht.libtorrent.org:25401,router.bittorrent.com:6881,dht.transmissionbt.com:6881",
            "alert_mask": lt.alert.category_t.error_notification | lt.alert.category_t.storage_notification | lt.alert.category_t.status_notification,
            "user_agent": f"libtorrent/{lt.__version__}", "auto_manage_interval": 5})
        everyone = lt.ip_filter()       # speed limits count for every address, also private ones
        everyone.add_rule("0.0.0.0", "255.255.255.255", 1 << int(lt.session.global_peer_class_id))
        self.session.set_peer_class_filter(everyone)
        STATE.mkdir(mode=0o770, exist_ok=True)
        for name in PLACES:
            self.place(name)
        self.saving = 0
        for f in STATE.glob("*.resume"):
            try:
                p = lt.read_resume_data(f.read_bytes())
                self.session.add_torrent(p)
            except (RuntimeError, OSError) as e:
                print(f"Can't reopen {f.name}: {e}", flush=True)
        try:
            self.apply(Settings(**json.loads((STATE / "settings.json").read_text())))
        except (OSError, ValueError):
            self.apply(self.settings)

    def apply(self, s: Settings):
        self.settings = s
        self.session.apply_settings({"download_rate_limit": s.down_kb * 1024, "upload_rate_limit": s.up_kb * 1024,
                                     "active_downloads": s.active, "active_seeds": 50, "active_limit": 200})
        self.write(STATE / "settings.json", s.model_dump_json().encode())

    @staticmethod
    def write(path: Path, data: bytes):
        temp = path.with_suffix(".new")
        temp.write_bytes(data)
        temp.replace(path)

    @staticmethod
    def place(name: str) -> Path:
        folder = ROOT / PLACES[name]
        folder.mkdir(mode=0o775, exist_ok=True)
        return folder

    def home(self, name: str, size: int) -> Path:
        if name == "series" and SERIES.is_dir():
            folder = SERIES / SHARED
            try:
                folder.mkdir(mode=0o775, exist_ok=True)
                if not folder.is_symlink() and os.access(folder, os.W_OK | os.X_OK) and shutil.disk_usage(folder).free > size + 2 * 1024**3:
                    return folder
            except OSError:
                pass
        return self.place(name)

    def port(self, port: int):
        self.session.apply_settings({"listen_interfaces": f"{ADDRESS}:{port}"})

    def find(self, h: str):
        if not re.match(HASH, h):
            raise HTTPException(404, "Unknown torrent.")
        t = self.session.find_torrent(lt.sha1_hash(bytes.fromhex(h)))
        if not t.is_valid():
            raise HTTPException(404, "This torrent is no longer in the list.")
        return t

    def add(self, a: Add) -> str:
        try:
            if a.file:
                p = lt.load_torrent_buffer(base64.b64decode(a.file, validate=True))
            elif a.magnet and a.magnet.startswith("magnet:"):
                p = lt.parse_magnet_uri(a.magnet)
            else:
                raise ValueError
        except (RuntimeError, ValueError):
            raise HTTPException(422, "This is not a valid torrent file or magnet link.") from None
        p.save_path = str(self.home(a.place, p.ti.total_size() if p.ti else 0))
        p.flags |= lt.torrent_flags.auto_managed | lt.torrent_flags.duplicate_is_error
        p.flags &= ~lt.torrent_flags.paused
        try:
            t = self.session.add_torrent(p)
        except RuntimeError as e:
            raise HTTPException(409, "This torrent is already in the list." if "exists" in str(e) else str(e)) from None
        self.save(t)
        return str(t.info_hash())

    def save(self, t):
        t.save_resume_data(lt.save_resume_flags_t.save_info_dict)
        self.saving += 1

    def alerts(self):
        for a in self.session.pop_alerts():
            if isinstance(a, lt.save_resume_data_alert):
                self.saving -= 1
                self.write(STATE / f"{a.handle.info_hash()}.resume", lt.write_resume_data_buf(a.params))
            elif isinstance(a, lt.save_resume_data_failed_alert):
                self.saving -= 1
            elif isinstance(a, (lt.torrent_finished_alert, lt.metadata_received_alert)):
                self.save(a.handle)
            elif isinstance(a, lt.listen_failed_alert):
                print("Listening failed:", a.message(), flush=True)

    def tick(self, everything: bool):
        self.alerts()
        for t in self.session.get_torrents():
            s = t.status()
            if self.settings.ratio and s.is_seeding and s.auto_managed and s.total_wanted and s.all_time_upload >= self.settings.ratio * s.total_wanted:
                t.unset_flags(lt.torrent_flags.auto_managed)
                t.pause()
                self.save(t)
            elif everything and t.need_save_resume_data():
                self.save(t)

    async def close(self):
        self.session.pause()
        for t in self.session.get_torrents():
            if t.need_save_resume_data():
                self.save(t)
        end = time.monotonic() + 5
        while self.saving > 0 and time.monotonic() < end:
            self.alerts()
            await asyncio.sleep(.05)

    @staticmethod
    def describe(t) -> dict:
        s = t.status()
        held = bool(s.flags & lt.torrent_flags.paused)
        state = {"downloading_metadata": "finding details", "checking_files": "checking", "checking_resume_data": "checking",
                 "downloading": "downloading", "finished": "seeding", "seeding": "seeding", "allocating": "checking"}.get(str(s.state), str(s.state))
        if s.errc.value():
            state = "error"
        elif held:
            state = "queued" if s.auto_managed else ("done" if s.is_finished else "paused")
        return {"hash": str(t.info_hash()), "name": s.name or "Waiting for the name", "state": state, "error": s.errc.message() if s.errc.value() else "",
                "size": s.total_wanted, "done": s.total_wanted_done, "down": s.download_payload_rate, "up": s.upload_payload_rate,
                "seeds": s.num_seeds, "peers": s.num_peers, "ratio": round(s.all_time_upload / s.total_wanted, 2) if s.total_wanted else 0,
                "added": s.added_time, "folder": PLACES["series"] if (shared := Path(s.save_path).name == SHARED) else Path(s.save_path).name, "shared": shared, "details": s.has_metadata}


def build(c: Client) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    @app.get("/torrents")
    async def torrents():
        return sorted((c.describe(t) for t in c.session.get_torrents()), key=lambda t: -t["added"])

    @app.get("/status")
    async def status():
        rows = [t.status() for t in c.session.get_torrents()]
        return {"settings": c.settings, "port": c.session.listen_port(), "down": sum(s.download_payload_rate for s in rows),
                "up": sum(s.upload_payload_rate for s in rows)}

    @app.post("/torrents")
    async def add(body: Add):
        return {"hash": c.add(body)}

    @app.post("/torrents/{h}/{action}")
    async def act(h: str, action: str):
        t = c.find(h)
        if action == "pause":
            t.unset_flags(lt.torrent_flags.auto_managed)
            t.pause()
        elif action == "resume":
            t.clear_error()
            t.set_flags(lt.torrent_flags.auto_managed)
            t.resume()
        elif action == "top":
            t.queue_position_top()
        elif action == "check":
            t.force_recheck()
        else:
            raise HTTPException(404, "Unknown action.")
        c.save(t)

    @app.delete("/torrents/{h}")
    async def remove(h: str, files: bool = False):
        c.session.remove_torrent(c.find(h), lt.options_t.delete_files if files else 0)
        await asyncio.sleep(.2)
        c.alerts()
        (STATE / f"{h}.resume").unlink(missing_ok=True)

    @app.get("/torrents/{h}/files")
    async def files(h: str):
        t = c.find(h)
        info = t.torrent_file()
        if not info:
            return []
        done, wanted = t.file_progress(), t.get_file_priorities()
        fs = info.files()
        return [{"index": i, "path": fs.file_path(i), "size": fs.file_size(i), "done": done[i], "wanted": wanted[i] > 0}
                for i in range(fs.num_files())]

    @app.put("/torrents/{h}/files")
    async def choose(h: str, body: Files):
        t = c.find(h)
        info = t.torrent_file()
        if not info:
            raise HTTPException(409, "The list of files isn't known yet.")
        t.prioritize_files([4 if i in set(body.wanted) else 0 for i in range(info.num_files())])
        c.save(t)

    @app.put("/settings")
    async def settings(body: Settings):
        c.apply(body)

    @app.put("/port/{port}")
    async def port(port: int):
        c.port(port)

    @app.post("/fetch")
    async def fetch(body: Fetch):
        """Opens a web address through the VPN. Used for feeds and torrent files."""
        url = body.url
        extra = {k: v for k, v in body.headers.items() if k.lower() not in ("host", "cookie") and "\n" not in k + v}
        async with httpx.AsyncClient(timeout=30, trust_env=False, headers={"user-agent": "Mozilla/5.0 Huisbios"} | extra) as web:
            for _ in range(6):
                if url.startswith("magnet:"):
                    return {"magnet": url}
                if not url.startswith(("http://", "https://")):
                    raise HTTPException(422, "Only web addresses can be opened.")
                try:
                    async with web.stream("GET", url) as r:
                        if r.is_redirect:
                            url = urljoin(url, r.headers["location"])
                            continue
                        if r.status_code >= 400:
                            raise HTTPException(502, f"The site answered with error {r.status_code}.")
                        data = bytearray()
                        async for part in r.aiter_bytes():
                            data += part
                            if len(data) > MAX_FETCH:
                                raise HTTPException(502, "The answer is too large.")
                        return {"data": base64.b64encode(data).decode()}
                except (httpx.HTTPError, httpx.InvalidURL):
                    raise HTTPException(502, "The site can't be reached through the VPN.") from None
        raise HTTPException(502, "The site keeps redirecting.")

    @app.post("/pia-port")
    async def pia_port(body: Pia):
        """Private Internet Access hands out ports on an address inside the tunnel."""
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.load_verify_locations(cadata=body.ca)
        path, params = ("bindPort", {"payload": body.payload, "signature": body.signature}) if body.payload else ("getSignature", {"token": body.token})
        try:
            async with httpx.AsyncClient(verify=ctx, timeout=10, trust_env=False) as web:
                r = await web.get(f"https://{body.gateway}:19999/{path}", params=params, headers={"host": f"{body.host}:19999"},
                                  extensions={"sni_hostname": body.host})
            answer = r.json()
        except (httpx.HTTPError, ValueError):
            raise HTTPException(502, "The port request got no answer.") from None
        if not isinstance(answer, dict) or answer.get("status") != "OK":
            raise HTTPException(502, "The VPN server refused the port request.")
        return answer

    return app


async def main():
    try:
        ROOT.mkdir(mode=0o775, exist_ok=True)
        usable = os.access(ROOT, os.W_OK | os.X_OK)
    except OSError:
        usable = False
    if not usable:
        # keep answering, so Huisbios can say what is wrong
        app = FastAPI()

        @app.api_route("/{path:path}", methods=["GET", "POST", "PUT", "DELETE"])
        async def closed(path: str):
            raise HTTPException(503, "The Downloads folder is missing or can't be written to. See Install in the README for the folder line and the commands.")
        client = None
    else:
        client = Client()
        app = build(client)
    path = os.environ["AGENT_SOCKET"]
    Path(path).unlink(missing_ok=True)
    os.umask(0o007)
    server = uvicorn.Server(uvicorn.Config(app, uds=path, access_log=False, log_level="warning"))
    task = asyncio.create_task(server._serve())
    while not server.started and not task.done():
        await asyncio.sleep(.05)
    os.chmod(path, 0o660)
    os.umask(0o002)
    loop = asyncio.get_running_loop()
    for s in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(s, lambda: setattr(server, "should_exit", True))
    n = 0
    while not task.done():
        await asyncio.sleep(1)
        n += 1
        if client:
            client.tick(n % 60 == 0)
    if client:
        await client.close()


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))

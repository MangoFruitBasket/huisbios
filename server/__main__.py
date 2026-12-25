import asyncio
import os
import signal
import sqlite3
import sys

import uvicorn

from . import friends, owner
from .hub import Hub
from .requests import Requests
from .connectors.torrents import BuiltinTorrents
from .store import Store
from .torrent.browse import Browser
from .torrent.vpn import Vpn


class Server(uvicorn.Server):
    def install_signal_handlers(self):      # handled below, for both servers together
        pass


async def main():
    folder = os.environ.get("CONFIG_DIR", "/config")
    try:
        store = Store(folder)
    except (OSError, sqlite3.OperationalError) as e:
        sys.exit(f"Can't write to the settings folder {folder} ({e}). On Unraid, run: "
                 "chown -R 99:100 /mnt/user/appdata/huisbios/config")
    hub = Hub(store)
    requests = Requests(store, hub)
    vpn = Vpn(store)
    browser = Browser(hub, vpn)
    hub.live["torrents"] = BuiltinTorrents(vpn)      # ready for the Sonarr and Radarr replacement
    # the friends app is not given the torrent part at all
    servers = [Server(uvicorn.Config(app, host="0.0.0.0", port=port, access_log=False, server_header=False, log_level="info"))
               for app, port in ((owner.build(store, hub, requests, vpn, browser), int(os.environ.get("OWNER_PORT", 8700))),
                                 (friends.build(store, hub, requests), int(os.environ.get("FRIENDS_PORT", 8701))))]

    def stop():
        for s in servers:
            s.should_exit = True
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop)
    keeper = asyncio.create_task(vpn.keep())
    await asyncio.gather(*(s._serve() for s in servers))
    keeper.cancel()
    await hub.close()


asyncio.run(main())

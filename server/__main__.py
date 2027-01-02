import asyncio
import os
import signal
import sqlite3
import sys
import time
from pathlib import Path

import uvicorn

from . import friends, owner
from .address import HomeAddress
from .diary import Machine, note
from .hub import Hub
from .inbox import Inbox
from .push import Push
from .scores import Scores
from .requests import Requests
from .connectors.torrents import BuiltinTorrents
from .connectors.usenet import BuiltinUsenet
from .films.engine import BuiltinFilms
from .players import Players
from .viewing import Viewing
from .popular import Popular
from .series.engine import BuiltinSeries
from .stats import Stats
from .store import Store
from .subtitles import Subtitles
from .torrent.browse import Browser
from .torrent.routine import Routine
from .torrent.vpn import Vpn
from .usenet.client import Usenet
from .week import WeekLink


class Server(uvicorn.Server):
    def install_signal_handlers(self):      # handled below, for both servers together
        pass


async def watch(engines: list):
    """In the log: what the whole computer is doing. Often while something is going on, otherwise now and then."""
    machine, quiet = Machine(), 0
    while True:
        start = time.monotonic()
        await asyncio.sleep(15)
        late = time.monotonic() - start - 15
        try:
            seen = machine.look()
        except Exception as e:
            note.failed("log", e)
            continue
        quiet += 1
        if seen and (seen.get("disks") != "[]" or any(e.copied for e in engines) or late > 1 or quiet >= 40):
            quiet = 0
            note("computer", **seen, load=os.getloadavg()[0], web_app_late=f"{late:.1f}s")


async def main():
    folder = os.environ.get("CONFIG_DIR", "/config")
    try:
        store = Store(folder)
    except (OSError, sqlite3.OperationalError) as e:
        sys.exit(f"Can't write to the settings folder {folder} ({e}). On Unraid, run: "
                 "chown -R 99:100 /mnt/user/appdata/huisbios/config")
    try:
        (logs := Path(folder) / "log").mkdir(exist_ok=True)
        note.open(logs)
    except OSError:
        pass
    note("started", version=os.environ.get("HUISBIOS_VERSION", "unknown"), commit=os.environ.get("HUISBIOS_COMMIT", "unknown"))
    hub = Hub(store)
    requests = Requests(store, hub)
    push = Push(store, requests)
    vpn = Vpn(store)
    usenet = Usenet(store)
    browser = Browser(hub, vpn, usenet)
    players = Players(store)
    viewing = Viewing(store, players)
    subtitles = Subtitles(store, ready=players.ready)
    subtitles.sites.behind(vpn.ask_outside)
    hub.live["torrents"], hub.live["usenet"] = BuiltinTorrents(vpn), BuiltinUsenet(usenet)
    hub.own_series = series = BuiltinSeries(store, browser, vpn, usenet, lambda: hub.connected("series") if hub.config("series") else None, ready=players.ready, filed=subtitles.filed)
    hub.own_films = films = BuiltinFilms(store, browser, vpn, usenet, lambda: hub.connected("film") if hub.config("film") else None, ready=players.ready, filed=subtitles.filed)
    subtitles.series, subtitles.films = series, films
    series.mover.changed, films.mover.changed = lambda: hub.forget("series"), lambda: hub.forget("film")
    series.borrowed = films.borrowed = subtitles.borrow.has
    home = HomeAddress(store)
    week = WeekLink(store, hub)
    stats = Stats(store, lambda: [hub.connected(k) for k in ("series", "film") if hub.config(k)])
    popular = Popular(store, hub, films.info, series.guide, Scores(store))
    routine = Routine(store, vpn, hub.engines)
    inbox = Inbox(store, hub, vpn, usenet, push)
    # the friends app is not given the torrent part at all
    servers = [Server(uvicorn.Config(app, host="0.0.0.0", port=port, access_log=False, server_header=False, log_level="info"))
               for app, port in ((owner.build(store, hub, requests, vpn, browser, usenet, home, push, players, subtitles, routine, week, stats, popular, viewing, inbox), int(os.environ.get("OWNER_PORT", 8700))),
                                 (friends.build(store, hub, requests, push, week), int(os.environ.get("FRIENDS_PORT", 8701))))]

    def stop():
        for s in servers:
            s.should_exit = True
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop)
    keepers = [asyncio.create_task(x.keep()) for x in (vpn, usenet, series, films, home, push, subtitles, routine, stats, popular, viewing, inbox)] + [asyncio.create_task(watch([series, films])), asyncio.create_task(requests.fill_airing())]
    await asyncio.gather(*(s._serve() for s in servers))
    for k in keepers:
        k.cancel()
    await asyncio.gather(*keepers, return_exceptions=True)
    await hub.close()
    note("stopped")


asyncio.run(main())

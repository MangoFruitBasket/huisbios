"""End to end: the real app, on real ports, against the stand-ins."""
import asyncio
import base64
import hmac
import http.server
import json
import os
import sqlite3
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from base64 import urlsafe_b64encode
from contextlib import closing
from datetime import datetime
from pathlib import Path

import httpx
import pytest

from server.connectors import ConnectorError, Title
from server.hub import Hub
from server.phoneapp import lock
from server.series.align import invented
from server.store import Store, digest
from server.week import WeekLink
from tests.fakes import KEY, PORTS, TMDB_KEY
from tests.news import News, certificate, post
from tests.test_subtitles import srt

OWNER, FRIENDS = "http://127.0.0.1:28700", "http://127.0.0.1:28701"
H = {"x-app": "huisbios"}
PW = "correct horse battery"


def client(base):
    return httpx.Client(base_url=base, headers=H, timeout=30, trust_env=False)


def log(name):
    return httpx.get(f"http://127.0.0.1:{PORTS[name]}/_log", trust_env=False).json()


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    news, downloads, series, films = (tmp_path_factory.mktemp(n) for n in ("news", "downloads", "series", "films"))
    guide = f"http://127.0.0.1:{PORTS['guide']}"
    env = os.environ | {"CONFIG_DIR": str(tmp_path_factory.mktemp("config")), "OWNER_PORT": "28700", "FRIENDS_PORT": "28701", "APP_FILE": str(tmp_path_factory.mktemp("app") / "app.bin"), "DOWNLOADS": str(downloads),
                        "SSL_CERT_FILE": str(certificate(news)), "NEWS": str(news),
                        "SERIES_DIR": str(series), "FILMS_DIR": str(films), "TMDB_URL": guide + "/tmdb", "TMDB_IMAGES": guide + "/images", "TVMAZE_URL": guide, "OPENSUBTITLES_URL": guide + "/open", "SUBDL_URL": guide + "/subdl", "SUBDL_FILES": guide, "XEM_URL": guide + "/map", "IP_CHECK": f"http://127.0.0.1:{PORTS['prowlarr']}/_ip", "DUCKDNS_URL": f"http://127.0.0.1:{PORTS['prowlarr']}/_duck",
                        "SITE_LISTS": f"http://127.0.0.1:1/x http://127.0.0.1:{PORTS['prowlarr']}/_sites.zip"}
    root = Path(__file__).parent.parent
    procs = [subprocess.Popen([sys.executable, "-m", m], cwd=root, env=env) for m in ("tests.fakes", "server")]
    for url in (OWNER + "/healthz", FRIENDS + "/healthz", *(f"http://127.0.0.1:{p}/_calls" for p in PORTS.values())):
        for _ in range(100):
            try:
                httpx.get(url, trust_env=False)
                break
            except httpx.HTTPError:
                time.sleep(.1)
    yield env
    for p in procs:
        p.terminate()
    assert procs[1].wait(10) in (0, -15)


@pytest.fixture(scope="module")
def owner(world):
    c = client(OWNER)
    assert c.get("/api/state").json()["setup"] is True
    assert c.get("/api/overview").status_code == 401
    assert c.post("/api/setup", json={"name": "Boss", "password": "short"}).status_code == 422
    assert c.post("/api/setup", json={"name": "Boss", "password": PW}).status_code == 200
    assert client(OWNER).post("/api/setup", json={"name": "Thief", "password": PW}).status_code == 409
    at = lambda n: f"http://127.0.0.1:{PORTS[n]}"
    for role, engine in (("series", "sonarr"), ("film", "radarr"), ("indexers", "prowlarr"), ("subtitles", "bazarr")):
        r = c.put(f"/api/connections/{role}", json={"engine": engine, "url": at(engine) + "/", "api_key": KEY})
        assert r.status_code == 200, r.text
    r = c.put("/api/connections/downloader", json={"engine": "nzbget", "url": at("nzbget"), "username": "nzbget", "password": "secret"})
    assert r.json() == {"version": "25.0-test"}
    for _ in range(150):            # the NZB downloader is a process of its own, that starts a little later
        if c.get("/api/nzb").status_code == 200:
            break
        time.sleep(.1)
    return c


def friend(owner, name, **kw):
    code = owner.post("/api/friends/invite", json=kw).json()["code"]
    c = client(FRIENDS)
    r = c.post("/api/join", json={"code": code, "name": name, "password": PW})
    assert r.status_code == 200, r.text
    c.code = code
    return c


def test_statistics(owner):
    assert client(OWNER).get("/api/statistics").status_code == 401
    x = owner.get("/api/statistics").json()
    assert not x["problems"] and {s["app"] for s in x["since"]} >= {"Sonarr", "Radarr"}
    sonarr = next(i for i in x["indexers"] if i["name"] == "Example Indexer")
    assert x["total"]["series"] == 2 and sonarr["grab"] == 1 and x["failed"][0]["title"] and x["failed"][0]["why"] == "Unpacking failed"
    assert owner.get("/api/statistics", params={"first": "2020-01-01", "last": "2020-02-01"}).json()["total"]["grab"] == 0
    assert owner.get("/api/statistics", params={"first": "nonsense"}).status_code == 422


def test_connection_mistakes(owner):
    url = f"http://127.0.0.1:{PORTS['sonarr']}"
    put = lambda **b: owner.put("/api/connections/series", json={"engine": "sonarr"} | b)
    assert "rejected" in put(url=url + "/x", api_key="wrong").json()["detail"]
    assert "belongs to Radarr" in put(url=f"http://127.0.0.1:{PORTS['radarr']}", api_key=KEY).json()["detail"]
    assert "Can't reach" in put(url="http://127.0.0.1:1", api_key=KEY).json()["detail"]
    assert put(url="ftp://x").status_code == 422
    # a saved key is reused for the same address only
    assert put(url=url).status_code == 200
    assert "rejected" in put(url=url.replace("127.0.0.1", "localhost")).json()["detail"]
    text = owner.get("/api/connections").text
    assert KEY not in text and '"secret"' not in text
    # no warnings about an app that is off: only for Sonarr and Radarr, and it can be turned on again
    quiet = lambda: next(c["quiet"] for c in owner.get("/api/connections").json() if c["role"] == "series")
    assert owner.put("/api/connections/series/quiet", json={"on": True}).status_code == 200 and quiet()
    assert owner.put("/api/connections/series/quiet", json={"on": False}).status_code == 200 and not quiet()
    assert owner.put("/api/connections/indexers/quiet", json={"on": True}).status_code == 404


def test_overview_and_downloads(owner):
    o = owner.get("/api/overview").json()
    assert all(h["ok"] for h in o["health"]) and len(o["health"]) == 5
    assert [i["title"] for i in o["calendar"]["items"]] == ["Lighthouse North", "The Tide Tables", "Winter Timetable", "Night Ferry"]
    rows = owner.get("/api/downloads").json()["rows"]
    assert len(rows) == 3
    assert rows[0]["labels"] == ["The Tide Tables S02E07", "The Tide Tables S02E08"] and rows[0]["id"] == 5
    assert rows[1]["labels"] == [] and rows[2]["id"] is None and rows[2]["problems"]
    assert rows[0]["client"] == "NZBGet" and owner.get("/api/nzb").json()["elsewhere"]["client"].count("NZBGet") == 1       # the NZB page says where they are
    assert owner.get("/api/activity").json() == {"downloads": True, "subtitles": False} and client(OWNER).get("/api/activity").status_code == 401
    assert owner.post("/api/downloads/pause").status_code == 200
    assert owner.get("/api/downloads").json()["status"]["paused"] is True
    owner.post("/api/downloads/resume")
    owner.post("/api/downloads/limit", json={"kb": 10240})
    assert owner.get("/api/downloads").json()["status"]["limit"] == 10240
    assert "refused" in owner.post("/api/downloads/item/999/pause").json()["detail"]
    owner.post("/api/queue/series/73/drop", json={"retry": True})
    assert ["DROP", 73, {"removeFromClient": "true", "blocklist": "true", "skipRedownload": "false"}] in log("sonarr")


def test_library(owner, world):
    states = {t["title"]: t["state"] for t in owner.get("/api/library/series").json()}
    assert states == {"Lighthouse North": "available", "The Tide Tables": "partial", "Polder": "partial",
                      "Night Ferry": "unreleased", "103 Doors": "wanted"}
    assert [t["state"] for t in owner.get("/api/library/film").json()] == ["available", "wanted", "unreleased", "available"]
    assert owner.get("/api/library/series/2").json()["episodes"]
    assert owner.get("/api/library/series/99").status_code == 404
    rel = owner.get("/api/library/series/2/releases", params={"episode": 12}).json()["rows"]
    assert all(r["subs"]["points"] == 0 for r in rel)
    assert [r["ok"] for r in rel] == [True, False]
    owner.post("/api/library/series/grab", json={"guid": "g1", "indexer_id": 3})
    owner.put("/api/library/series/3/season/2", json={"on": True})
    assert log("sonarr")[-1] == ["COMMAND", {"name": "SeasonSearch", "seriesId": 3, "seasonNumber": 2}]
    owner.put("/api/library/series/3/season/2", json={"on": False})
    r = owner.post("/api/library/film", json={"ref": "tmdb:602", "profile": 7})
    assert log("radarr")[-1][1:] == ["Tidal Post", {"monitor": "movieOnly", "searchForMovie": True}, 7, "/data/movie"]
    with closing(sqlite3.connect(Path(world["CONFIG_DIR"]) / "huisbios.db")) as db:         # for the notification
        assert db.execute("SELECT user_id, kind FROM added WHERE ref='tmdb:602'").fetchall() == [(1, "film")]
    assert owner.delete(f"/api/library/film/{r.json()['id']}").status_code == 200
    assert log("radarr")[-1][2] is False        # files stay unless asked otherwise
    # several at once
    assert owner.post("/api/library/film/search", json={"wanted": {"1": None, "2": None}}).status_code == 200
    assert [x[1]["movieIds"] for x in log("radarr") if x[0] == "COMMAND"][-2:] == [[1], [2]]
    assert owner.post("/api/library/series/search", json={"wanted": {"2": [12, 13], "3": None}}).status_code == 200
    assert [x[1] for x in log("sonarr") if x[0] == "COMMAND"][-2:] == [{"name": "SeriesSearch", "seriesId": 3}, {"name": "EpisodeSearch", "episodeIds": [12, 13]}]
    assert owner.post("/api/library/series/unfollow", json={"episodes": [12, 13]}).status_code == 200
    assert log("sonarr")[-1] == ["MONITOR", {"episodeIds": [12, 13], "monitored": False}]
    # following as a whole
    follow = lambda kind, id, **b: owner.put(f"/api/library/{kind}/{id}/follow", json=b).status_code
    known = lambda kind, id: owner.get(f"/api/library/{kind}/{id}").json()["monitored"]
    assert client(OWNER).put("/api/library/series/2/follow", json={"on": False}).status_code == 401
    assert follow("series", 2, on=False) == follow("film", 2, on=False) == 200 and not known("series", 2) and not known("film", 2)
    assert follow("series", 2, on=True) == 200 and known("series", 2) and log("sonarr")[-2:] == [["MONITOR", {"episodeIds": [12, 13], "monitored": False}], ["PUT", 2]]       # only what is still to come
    assert follow("series", 2, on=False) == follow("series", 2, on=True, missing=True) == follow("film", 2, on=True) == 200 and known("film", 2)
    assert log("sonarr")[-1] == ["COMMAND", {"name": "SeriesSearch", "seriesId": 2}] and log("radarr")[-1] == ["PUT", 2]
    gone = owner.post("/api/library/film", json={"ref": "tmdb:602", "profile": 7}).json()["id"]
    r = owner.post("/api/library/film/remove", json={"ids": [987, gone]}).json()
    assert r["done"] == [gone] and [x["id"] for x in r["left"]] == [987] and log("radarr")[-1] == ["DELETE", gone, False]
    assert owner.post("/api/library/film/remove", json={"ids": []}).status_code == 422 and client(OWNER).post("/api/library/film/remove", json={"ids": [1]}).status_code == 401
    assert not any(t["bin"] for t in owner.get("/api/library/film").json())         # Radarr deletes for good
    m = owner.get("/api/missing").json()
    sub = m["subtitles"]["data"]["items"][0]
    lang = sub["languages"][0]
    assert owner.post("/api/subtitles", json={"kind": "series", "id": sub["id"], "series_id": sub["series_id"], "code": lang["code"]}).status_code == 200


def test_friend_request_flow(owner):
    anna = friend(owner, "Anna", weekly_limit=2)
    ben = friend(owner, "Ben")
    assert client(FRIENDS).post("/api/join", json={"code": anna.code, "name": "Again", "password": PW}).json()["code"] == "invite"
    found = anna.get("/api/search", params={"q": "tid"}).json()["items"]
    assert {f["title"] for f in found} >= {"Tidewater Kitchen", "Tide and Tin", "The Tide Tables"}
    assert "id" not in found[0] and "size" not in found[0]
    both = owner.get("/api/search", params={"q": "tid"}).json()
    assert [f["ref"] for f in found] == [t["ref"] for t in sorted(both["series"]["data"] + both["film"]["data"], key=lambda t: -t["known"])]        # one list, best known first
    ask = lambda c, kind, ref, **k: c.post("/api/requests", json={"kind": kind, "ref": ref} | k)
    assert ask(anna, "film", "tmdb:501").json()["code"] == "already_there"
    assert ask(anna, "film", "tvdb:2001").status_code == 422
    assert ask(anna, "series", "tvdb:2001", scope="first").status_code == 200
    assert ask(anna, "series", "tvdb:2001").json()["code"] == "already_asked"
    assert ask(ben, "series", "tvdb:2001", scope="first").status_code == 200
    r = [x for x in owner.get("/api/requests").json() if x["ref"] == "tvdb:2001"]
    assert len(r) == 1 and r[0]["people"] == ["Anna", "Ben"] and r[0]["scope"] == "first"
    # a friend can't withdraw someone else's, and withdrawing leaves the other person in line
    assert anna.delete(f"/api/requests/{r[0]['id']}").json()["quota"]["used"] == 0
    assert anna.delete(f"/api/requests/{r[0]['id']}").status_code == 409
    # approving twice at the same moment adds it once
    with ThreadPoolExecutor(2) as pool:
        codes = sorted(x.status_code for x in pool.map(lambda _: owner.post(f"/api/requests/{r[0]['id']}/approve", json={}), range(2)))
    assert codes == [200, 409]
    adds = [x for x in log("sonarr") if x[:2] == ["ADD", "Tidewater Kitchen"]]
    assert len(adds) == 1 and adds[0][2] == {"monitor": "firstSeason", "searchForMissingEpisodes": True}
    assert ben.get("/api/requests").json()[0]["progress"] == "wanted"
    # asking for the rest of something that is partly there
    assert ask(anna, "series", "tvdb:1003").status_code == 200
    rid = owner.get("/api/requests").json()[0]["id"]
    assert owner.post(f"/api/requests/{rid}/approve", json={}).status_code == 200
    assert log("sonarr")[-1] == ["COMMAND", {"name": "SeriesSearch", "seriesId": 3}]
    # declining gives the request back
    assert ask(anna, "series", "tvdb:2002").status_code == 200
    assert ask(anna, "film", "tmdb:601").json()["code"] == "limit"
    rid = owner.get("/api/requests").json()[0]["id"]
    owner.post(f"/api/requests/{rid}/decline", json={"reason": "Not tonight"})
    mine = anna.get("/api/requests").json()[0]
    assert mine["progress"] == "declined" and mine["reason"] == "Not tonight"
    # when Sonarr refuses, the request stays in line and the reason is shown
    assert ask(anna, "series", "tvdb:2003").status_code == 200
    rid = owner.get("/api/requests").json()[0]["id"]
    bad = owner.post(f"/api/requests/{rid}/approve", json={})
    assert bad.status_code == 502 and "already configured" in bad.json()["detail"]
    assert owner.get("/api/requests").json()[0]["status"] == "pending"


def test_finished_watching(owner):
    uma = friend(owner, "Uma", auto_approve=True)
    assert uma.post("/api/requests", json={"kind": "series", "ref": "tvdb:1002"}).status_code == 200
    row = uma.get("/api/requests").json()[0]
    assert row["done"] is None
    put = lambda c, done: c.put(f"/api/requests/{row['id']}/watched", json={"done": done}).status_code
    assert put(client(FRIENDS), True) == 401 and put(uma, "maybe") == 422 and put(uma, True) == 200
    assert uma.get("/api/requests").json()[0]["done"]
    seen = next(r for r in owner.get("/api/requests").json() if r["id"] == row["id"])
    assert [f["name"] for f in seen["finished"]] == ["Uma"] and seen["watching"] == []
    assert put(uma, False) == 200 and uma.get("/api/requests").json()[0]["done"] is None
    # your side: a number on Requests, and keep or remove
    number = lambda: owner.get("/api/pending").json()["n"]
    before = number()
    assert client(OWNER).get("/api/finished").status_code == 401 and owner.get("/api/finished").json() == []
    assert uma.post("/api/requests", json={"kind": "film", "ref": "tmdb:602"}).status_code == 200
    film = uma.get("/api/requests").json()[0]
    assert uma.put(f"/api/requests/{film['id']}/watched", json={"done": True}).status_code == 200 and put(uma, True) == 200
    rows = {x["ref"]: x for x in owner.get("/api/finished").json()}
    assert set(rows) == {"tmdb:602", "tvdb:1002"} and number() == before + 2 and rows["tmdb:602"]["library_id"]
    answer = lambda ref, remove: owner.post(f"/api/finished/{ref}", json={"remove": remove}).status_code
    assert client(OWNER).post("/api/finished/tmdb:602", json={"remove": True}).status_code == 401
    assert answer("tvdb:1002", False) == 200 and answer("tvdb:1002", True) == 409 and number() == before + 1
    assert answer("tmdb:602", True) == 200 and log("radarr")[-1] == ["DELETE", rows["tmdb:602"]["library_id"], True]
    assert owner.get("/api/finished").json() == [] and number() == before


def test_title_popups(owner):
    """What opens when you tap a request, for you and for the friend who asked."""
    eve = friend(owner, "Popup", weekly_limit=0)
    assert eve.post("/api/requests", json={"kind": "series", "ref": "tvdb:1002"}).status_code == 200
    row = next(r for r in owner.get("/api/requests").json() if r["ref"] == "tvdb:1002")
    # in the library already: the id opens the popup of the library
    assert owner.get(f"/api/requests/{row['id']}/title").json()["id"] == 2
    assert owner.get("/api/requests/9999/title").status_code == 404
    assert "overview" in eve.get("/api/requests").json()[0]
    t = eve.get("/api/title/tvdb:1002").json()
    assert not {"id", "size", "monitored"} & t.keys() and "id" not in t["episodes"][0]
    assert {(e["season"], e["number"]): (e["have"], e["wanted"]) for e in t["episodes"]}[(1, 1)] == (True, True)
    assert t["per_season"] == [{"number": 1, "have": 10, "total": 10}, {"number": 2, "have": 6, "total": 10}]
    assert set(eve.get("/api/title/tmdb:503").json()["dates"]) == {"digital"}
    # not in the library
    new = eve.get("/api/title/tmdb:602").json()
    assert new["state"] is None and new["episodes"] == []
    assert eve.get("/api/title/tvdb:9999").json()["code"] == "not_found"
    assert eve.get("/api/title/nonsense").status_code == 422 and client(FRIENDS).get("/api/title/tvdb:1002").status_code == 401


def test_asking_again_lifts_blocks(owner):
    """A friend may ask again for something that is still missing, and then old refusals don't count."""
    cas = friend(owner, "Cas", auto_approve=True)
    assert cas.post("/api/requests", json={"kind": "film", "ref": "tmdb:502", "scope": "all"}).status_code == 200
    assert ["LIFT", [1, 3]] in log("radarr")
    assert cas.post("/api/requests", json={"kind": "film", "ref": "tmdb:501", "scope": "all"}).json()["code"] == "already_there"
    owner.post("/api/library/series/1/search", json={})
    assert ["LIFT", [2, 4]] in log("sonarr")


def test_auto_approve(owner):
    c = friend(owner, "Chris", auto_approve=True)
    assert c.post("/api/requests", json={"kind": "film", "ref": "tmdb:601"}).status_code == 200
    assert log("radarr")[-1][1] == "Tide and Tin"
    assert c.get("/api/requests").json()[0]["progress"] == "wanted"


def test_separation(owner):
    dave = friend(owner, "Dave")
    for path in ("/api/overview", "/api/connections", "/api/friends", "/api/downloads", "/api/library/film"):
        assert dave.get(path).status_code == 404
    token = dave.cookies["huisbios_friend"]
    for name in ("huisbios_owner", "huisbios_friend"):
        assert client(OWNER).get("/api/overview", headers=H | {"cookie": f"{name}={token}"}).status_code == 401
    boss = owner.cookies["huisbios_owner"]
    assert client(FRIENDS).get("/api/new", headers=H | {"cookie": f"huisbios_friend={boss}"}).status_code == 401
    assert client(FRIENDS).post("/api/login", json={"name": "Boss", "password": PW}).status_code == 401
    assert client(OWNER).post("/api/login", json={"name": "Dave", "password": PW}).status_code == 401
    # another website can't act for you
    assert httpx.post(OWNER + "/api/downloads/pause", cookies={"huisbios_owner": boss}, trust_env=False).status_code == 403
    for path in ("/app/../server/store.py", "/shared/%2e%2e/%2e%2e/server/store.py", "/app/%2e%2e/owner/app.js"):
        assert client(FRIENDS).get(path).status_code == 404
    # blocking ends the session at once
    pid = next(p["id"] for p in owner.get("/api/friends").json()["people"] if p["name"] == "Dave")
    owner.put(f"/api/friends/{pid}", json={"active": False})
    assert dave.get("/api/new").status_code == 401
    assert client(FRIENDS).post("/api/login", json={"name": "Dave", "password": PW}).status_code == 401


def test_phone(owner):
    """The Android app: notifications, and the admin part for an account of the owner only."""
    eve = friend(owner, "Eve")
    assert client(FRIENDS).get("/api/phone").status_code == 401
    assert client(FRIENDS).get("/.well-known/assetlinks.json").json()[0]["target"]["package_name"] == "nl.thuisbios.app"
    got = eve.get("/api/phone").json()
    assert got["admin"] is None
    good = {"endpoint": "https://fcm.googleapis.com/fcm/send/abc:123", "p256dh": got["key"], "auth": "BTBZMqHH6r4Tts7J_aSIgg"}
    assert eve.post("/api/phone", json=good).status_code == 200
    for bad in ({"endpoint": "http://192.168.1.1/"}, {"endpoint": "https://fcm.googleapis.com@example.com/x"}, {"p256dh": "AAAA"}, {"auth": "AA"}):
        assert eve.post("/api/phone", json=good | bad).status_code == 422
    assert owner.put("/api/friends/admin", json={"urls": ["https://example.com"]}).status_code == 422
    assert owner.put("/api/friends/admin", json={"urls": ["192.168.1.10/#home", " "]}).status_code == 200
    assert eve.get("/api/phone").json()["admin"] is None
    pid = next(p["id"] for p in owner.get("/api/friends").json()["people"] if p["name"] == "Eve")
    assert owner.put(f"/api/friends/{pid}", json={"admin": True}).status_code == 200
    admin = eve.get("/api/phone").json()["admin"]
    assert admin["addresses"] == ["http://192.168.1.10:8700"]
    nonce = "0123456789abcdef" * 2
    proof = hmac.new(bytes.fromhex(admin["key"]), nonce.encode(), "sha256").hexdigest()
    assert client(OWNER).get("/api/here/" + nonce).json() == {"proof": proof}
    assert client(FRIENDS).get("/api/here/" + nonce).status_code == 404
    assert [p["name"] for p in owner.get("/api/friends").json()["people"] if p["admin"]] == ["Eve"]
    owner.put(f"/api/friends/{pid}", json={"admin": False})
    assert eve.get("/api/phone").json()["admin"] is None


def test_friend_as_admin(owner):
    fay = friend(owner, "Fay")
    pid = next(p["id"] for p in owner.get("/api/friends").json()["people"] if p["name"] == "Fay")
    login = lambda c: c.post("/api/login", json={"name": "Fay", "password": PW}).status_code
    c = client(OWNER)
    assert login(c) == 401
    owner.put(f"/api/friends/{pid}", json={"admin": True})
    assert login(c) == 200 and c.get("/api/overview").status_code == 200 and c.get("/api/state").json()["user"] == "Fay"
    assert fay.get("/api/requests").status_code == 200              # and still a friend
    # each login works on its own side only
    there, here = c.cookies["huisbios_owner"], fay.cookies["huisbios_friend"]
    assert client(OWNER).get("/api/overview", headers=H | {"cookie": f"huisbios_owner={here}"}).status_code == 401
    assert client(FRIENDS).get("/api/requests", headers=H | {"cookie": f"huisbios_friend={there}"}).status_code == 401
    # the same rights, but the owner's own account can't be touched
    boss = 1
    assert c.put(f"/api/friends/{boss}", json={"active": False, "password": "another password"}).status_code == 200
    assert c.delete(f"/api/friends/{boss}").status_code == 200
    assert client(OWNER).post("/api/login", json={"name": "Boss", "password": PW}).status_code == 200
    owner.put(f"/api/friends/{pid}", json={"admin": False})         # out at once
    assert c.get("/api/overview").status_code == 401 and login(client(OWNER)) == 401
    assert fay.get("/api/requests").status_code == 200


def test_language(owner):
    gus = friend(owner, "Gus")
    assert gus.get("/api/state").json()["lang"] == "" == owner.get("/api/state").json()["lang"] == client(OWNER).get("/api/state").json()["lang"]
    assert gus.put("/api/language", json={"lang": "nl"}).status_code == 200
    assert gus.put("/api/language", json={"lang": "xx"}).status_code == 422
    assert client(FRIENDS).put("/api/language", json={"lang": "nl"}).status_code == 401
    assert gus.get("/api/state").json()["lang"] == "nl" and owner.get("/api/state").json()["lang"] == ""       # only your own
    assert owner.put("/api/language", json={"lang": "en"}).status_code == 200 and owner.get("/api/state").json()["lang"] == "en"
    owner.put("/api/language", json={"lang": ""})


def test_app_update(owner, world):
    file, code, other = Path(world["APP_FILE"]), *(urlsafe_b64encode(bytes([n]) * 32).decode().rstrip("=") for n in (1, 2))
    gil = friend(owner, "Gil")
    state = lambda: owner.get("/api/friends").json()["app"]
    put = lambda c: owner.put("/api/friends/app", json={"code": c}).status_code
    assert state() == {"there": False, "version": None} and put(code) == 422
    file.write_bytes(lock({"code": 6, "name": "1.5"}, b"PK\n\x00app", code))
    assert b"1.5" not in file.read_bytes()
    assert [put(c) for c in (other, "x", "\u00e9" * 43, "")] == [422] * 4 and gil.get("/api/phone").json()["app"] is None
    assert gil.get("/api/app").status_code == 404
    assert put(f" {code}\n") == 200 and state() == {"there": True, "version": "1.5"}
    assert gil.get("/api/phone").json()["app"] == {"code": 6, "name": "1.5"} and gil.get("/api/app").content == b"PK\n\x00app"
    assert client(FRIENDS).get("/api/app").status_code == 401
    file.write_bytes(lock({"code": 7, "name": "1.6"}, b"PK", code))      # a server update, with the same code
    assert gil.get("/api/phone").json()["app"]["code"] == 7
    assert code not in owner.get("/api/log").text
    file.unlink()
    assert gil.get("/api/phone").json()["app"] is None


def test_logins_from_before_admins(tmp_path):
    """An older settings file: everyone stays logged in, on their own side."""
    store = Store(tmp_path)
    for name, role in (("Boss", "owner"), ("Anna", "friend")):
        store.run("INSERT INTO sessions (token,user_id,expires) VALUES (?,?,?)", digest(name), store.add_user(name, PW, role), time.time() + 99)
    store.run("ALTER TABLE sessions DROP COLUMN door")
    store.db.close()
    store = Store(tmp_path)
    store.run("INSERT INTO admins SELECT id FROM users WHERE name='Anna'")
    assert [bool(store.session_user(n, r)) for n, r in (("Boss", "owner"), ("Boss", "friend"), ("Anna", "friend"), ("Anna", "owner"))] == [True, False, True, False]


def test_guessing_is_slowed(owner):
    c = client(FRIENDS)
    codes = [c.post("/api/login", json={"name": "Anna", "password": "nope"}).status_code for _ in range(9)]
    assert codes[:8] == [401] * 8 and codes[8] == 429
    assert client(OWNER).post("/api/login", json={"name": "Boss", "password": PW}).status_code == 200


def test_torrents_without_the_vpn_part(owner):
    assert owner.get("/api/vpn").json()["state"] == "unavailable"
    for r in (owner.get("/api/torrents"), owner.post("/api/torrents", json={"magnet": "magnet:?xt=urn:btih:" + "a" * 40}), owner.post("/api/vpn", json={"on": True})):
        assert r.status_code == 502
    rows = owner.get("/api/indexers").json()["rows"]       # brought in by itself the first time
    assert [(r["name"], r["protocol"], r["direct"], bool(r["suggest"])) for r in rows] == [("Example Indexer", "usenet", False, True), ("Second Indexer", "torrent", False, False)]
    nzb, second = rows
    found = owner.get("/api/browse", params={"q": "open", "category": "software"})
    items = found.json()["items"]
    assert [r["title"] for r in items] == ["Open Island 1.4 amd64", "Harbour Sounds field recordings"]
    assert "secret-key" not in found.text and "prowlarr.local" not in found.text
    r = owner.post("/api/torrents", json={"ticket": items[1]["ticket"]})
    assert r.status_code == 502 and "VPN is not connected" in r.text
    assert owner.post("/api/torrents", json={}).status_code == 422
    # an indexer of your own: tested before it is saved
    mine = lambda **b: {"name": "Mine", "kind": "torznab", "url": f"http://127.0.0.1:{PORTS['bazarr']}/_nzb", "api_key": "own-key"} | b
    assert "Incorrect user" in owner.post("/api/indexers", json=mine(api_key="wrong")).text
    assert "VPN is not connected" in owner.post("/api/indexers", json=mine(url="https://indexer.example.com")).text       # chosen VPN is off: no fallback
    assert owner.post("/api/indexers", json=mine()).status_code == 200
    # taking one over from Prowlarr
    assert owner.put(f"/api/indexers/{nzb['id']}", json=mine(name="Example", kind="newznab", url=nzb["suggest"])).status_code == 200
    r = owner.get("/api/indexers")
    assert [(x["name"], x["direct"], x["protocol"]) for x in r.json()["rows"]] == [("Example", True, "usenet"), ("Mine", True, "torrent"), ("Second Indexer", False, "torrent")] and "own-key" not in r.text
    assert owner.post("/api/indexers/prowlarr").json() == {"added": 0}
    assert [x["source"] for x in owner.get("/api/browse", params={"q": "a"}).json()["items"]] == ["Mine", "Second Indexer", "Second Indexer"]
    assert "Prowlarr connects" in owner.patch(f"/api/indexers/{second['id']}", json={"vpn": True}).text
    owner.patch(f"/api/indexers/{second['id']}", json={"on": False})
    assert [x["name"] for x in owner.get("/api/browse/sources").json()["torrent"]] == ["Mine"]
    # works without Prowlarr
    old = next(c for c in owner.get("/api/connections").json() if c["role"] == "indexers")["config"]
    owner.delete("/api/connections/indexers")
    assert len(owner.get("/api/browse").json()["items"]) == 1
    owner.put("/api/connections/indexers", json={"engine": "prowlarr", "url": old["url"], "api_key": KEY})
    assert client(FRIENDS).get("/api/torrents").status_code == 404 and client(FRIENDS).get("/api/indexers").status_code == 404


def test_home_address(owner, world):
    get = lambda: owner.get("/api/home").json()
    assert get()["setup"] is None and get()["providers"][0]["id"] == "duckdns"
    put = lambda **v: owner.put("/api/home", json={"provider": "duckdns", "values": v})
    assert "part before" in put(name="sieb.nl", token="1234abcd-token").json()["detail"]
    r = put(name="sieb-test", token="wrong-token-0")
    assert r.status_code == 502 and "both" in r.json()["detail"] and get()["setup"] is None          # what doesn't work isn't kept
    assert put(name="https://Sieb-Test.duckdns.org/", token=" 1234abcd-token ").status_code == 200
    s = get()
    assert (s["host"], s["ip"], s["problem"]) == ("sieb-test.duckdns.org", "203.0.113.7", "") and "1234abcd" not in str(s)
    assert put(name="sieb-test", token="").status_code == 200                                         # an empty token keeps the saved one
    assert owner.put("/api/home", json={"provider": "other", "values": {}}).status_code == 502
    assert client(OWNER).get("/api/home").status_code == 401 and client(FRIENDS).get("/api/home").status_code == 404
    assert owner.delete("/api/home").status_code == 200 and get()["setup"] is None


def test_site_without_a_feed(owner):
    sites = owner.get("/api/sites").json()
    assert [(s["id"], s["name"], s["guarded"]) for s in sites] == [("harbour", "Harbour", True)]          # the one with a login isn't offered
    link = sites[0]["links"][0]
    assert owner.post("/api/sites", json={"site": "harbour", "url": "http://elsewhere.example/", "vpn": False}).status_code == 502
    r = owner.post("/api/sites", json={"site": "harbour", "url": link, "vpn": False})
    assert r.status_code == 200, r.text
    row = next(x for x in owner.get("/api/indexers").json()["rows"] if x["kind"] == "site")
    found = owner.get("/api/browse", params={"source": row["id"], "q": "night ferry"}).json()
    assert [i["title"] for i in found["items"]] == ["Night Ferry S01E02 1080p WEB-GRP", "Night Ferry S01E01 1080p WEB-GRP"] and not found["errors"]
    owner.delete(f"/api/indexers/{row['id']}")


def test_nzb(owner, world, tmp_path):
    content = b"The tide goes out. " * 40_000
    (tmp_path / "story.txt").write_bytes(content)
    server = News(Path(world["NEWS"]), 25663)
    nzb = post([server], [tmp_path / "story.txt"])
    assert "Add your Usenet provider" in owner.post("/api/nzb", json={"file": base64.b64encode(nzb).decode(), "name": "x"}).text
    at = {"host": "localhost", "port": 25663, "username": "reader", "password": "secret", "connections": 3}
    assert "rejected" in owner.post("/api/nzb/servers", json=at | {"password": "wrong"}).text
    assert owner.post("/api/nzb/servers", json=at).status_code == 200
    assert owner.put("/api/nzb/servers/0", json=at | {"password": "", "connections": 4}).status_code == 200      # keeps the saved password
    assert "rejected" in owner.put("/api/nzb/servers/0", json=at | {"password": "", "username": "other"}).text
    assert owner.get("/api/nzb/servers").json() == [{"host": "localhost", "port": 25663, "username": "reader", "connections": 4}]

    class Site(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            body = b"<caps/>" if "t=caps" in self.path else nzb if "/get" in self.path else (
                b'<rss xmlns:newznab="http://www.newznab.com/DTD/2010/feeds/attributes/"><channel><item><title>A Tide Story</title><pubDate>Fri, 25 Dec 2026 10:00:00 +0000</pubDate>'
                b'<enclosure url="http://127.0.0.1:25664/get?key=hidden" length="760000" type="application/x-nzb"/><newznab:attr name="grabs" value="12"/><newznab:attr name="password" value="0"/></item></channel></rss>')
            self.send_response(200)
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass
    site = http.server.ThreadingHTTPServer(("127.0.0.1", 25664), Site)
    threading.Thread(target=site.serve_forever, daemon=True).start()
    assert owner.post("/api/indexers", json={"name": "Shelf", "kind": "newznab", "url": "http://127.0.0.1:25664/api", "api_key": "k", "vpn": False}).status_code == 200
    r = owner.get("/api/browse", params={"q": "tide", "protocol": "usenet"})
    hit = next(x for x in r.json()["items"] if x["source"] == "Shelf")
    assert hit["grabs"] == 12 and not hit["locked"] and hit["size"] == 760000 and "hidden" not in r.text
    assert "too old" in owner.post("/api/torrents", json={"ticket": hit["ticket"]}).text       # an NZB can't end up in the torrent client
    assert owner.post("/api/nzb/check", json={"ticket": hit["ticket"]}).json()["state"] == "complete"
    id = owner.post("/api/nzb", json={"ticket": hit["ticket"]}).json()["id"]
    for _ in range(100):
        job = next(j for j in owner.get("/api/nzb").json()["rows"] if j["id"] == id)
        if job["state"] in ("done", "failed"):
            break
        time.sleep(.1)
    assert job["state"] == "done", job
    # Downloads counts this downloader too, next to NZBGet, and its buttons work for both
    line = lambda: owner.get("/api/downloads").json()
    before = line()
    other = owner.get("/api/nzb").json()["status"]
    assert before["status"]["downloaders"] == 2 and before["status"]["left"] > other["left"] == 0 and before["status"]["limit"] is None
    assert owner.post("/api/downloads/pause").status_code == 200 and owner.get("/api/nzb").json()["status"]["paused"]
    waiting = owner.post("/api/nzb", json={"file": base64.b64encode(nzb).decode(), "name": "Waiting Story"}).json()["id"]
    now, mine = line(), next(j for j in owner.get("/api/nzb").json()["rows"] if j["id"] == waiting)
    assert now["status"]["paused"] and now["status"]["left"] == before["status"]["left"] + mine["size"] > before["status"]["left"]
    assert [(r["release"], r["own"], r["client"]) for r in now["rows"] if r.get("own")] == [("Waiting Story", True, "NZB")]
    assert owner.delete(f"/api/nzb/{waiting}").status_code == 200
    assert owner.post("/api/downloads/limit", json={"kb": 5120}).status_code == 200 and line()["status"]["limit"] == 5120 == owner.get("/api/nzb").json()["status"]["limit_kb"]
    assert owner.post("/api/downloads/limit", json={"kb": 0}).status_code == 200 and owner.post("/api/downloads/resume").status_code == 200
    assert not line()["status"]["paused"] and not owner.get("/api/nzb").json()["status"]["paused"]
    assert (Path(world["DOWNLOADS"]) / "NzbDownloads/Manual downloads/A Tide Story/story.txt").read_bytes() == content
    assert owner.delete(f"/api/nzb/{id}").status_code == 200 and owner.get("/api/nzb").json()["rows"] == []
    assert owner.put("/api/nzb/settings", json={"paused": True}).status_code == 200 and owner.get("/api/nzb").json()["status"]["paused"]
    assert client(FRIENDS).get("/api/nzb").status_code == 404
    site.shutdown()


def test_log(owner):
    assert client(OWNER).get("/api/log").status_code == 401 and client(FRIENDS).get("/api/log").status_code == 404
    owner.get("/api/browse", params={"q": "tide", "protocol": "usenet"})
    r = owner.get("/api/log", params={"test": True})
    assert r.status_code == 200 and "attachment" in r.headers["content-disposition"], r.text
    for part in ("== This computer", "== Disk test", "== NZB downloads", "== What happened", "[web] started", "[nzb] started", "[nzb] added", "[nzb] downloaded", "[nzb] unpacking"):
        assert part in r.text, (part, r.text[-3000:])
    assert not any(x in r.text for x in ("test-key", "reader", "127.0.0.1", "hidden\"")), r.text


def test_change_password(owner):
    other = client(OWNER)
    assert other.post("/api/login", json={"name": "Boss", "password": PW}).status_code == 200
    change = lambda c, current, new: c.put("/api/password", json={"current": current, "new": new}).status_code
    assert change(client(OWNER), PW, "something else 1") == 401
    assert change(owner, "wrong", "something else 1") == 403
    assert change(owner, PW, "short") == 422
    assert owner.get("/api/pending").status_code == 200
    assert change(owner, PW, "something else 1") == 200
    assert owner.get("/api/pending").status_code == 200 and other.get("/api/pending").status_code == 401
    assert other.post("/api/login", json={"name": "Boss", "password": PW}).status_code == 401
    assert change(owner, "something else 1", PW) == 200


def test_one_app_down(owner):
    owner.delete("/api/connections/film")
    r = owner.get("/api/search", params={"q": "tide"}).json()
    assert r["series"]["ok"] and not r["film"]["ok"]
    assert owner.get("/api/overview").status_code == 200
    assert owner.get("/api/missing").json()["series"]["ok"]
    owner.put("/api/connections/film", json={"engine": "radarr", "url": f"127.0.0.1:{PORTS['radarr']}", "api_key": KEY})


def test_series_without_sonarr(owner, world):
    root, count = Path(world["SERIES_DIR"]), len(owner.get("/api/library/series").json())
    state = lambda: owner.get("/api/series").json()
    s = state()
    assert (s["mode"], s["folder"], s["sonarr"], s["series"]) == ("off", True, True, 0)
    assert "another folder" in owner.post("/api/series/copy").json()["detail"]
    folder = root / "Polder/Season 1"
    folder.mkdir(parents=True)
    (folder / "Polder - S01E02 - Chapter 2 WEBDL-1080p.mkv").write_bytes(b"x" * 1000)
    assert owner.post("/api/series/copy").status_code == 200
    for _ in range(150):
        if (s := state())["copying"]["ended"]:
            break
        time.sleep(.2)
    assert s["copying"]["copied"] == count and not s["copying"]["skipped"], s
    before = owner.get("/api/library/series").json()
    assert owner.put("/api/series", json={"mode": "trial"}).status_code == 200
    assert owner.get("/api/library/series").json() == before          # Sonarr still does the work
    assert owner.put("/api/series", json={"mode": "on"}).status_code == 200
    mine = {t["title"]: t for t in owner.get("/api/library/series").json()}
    assert len(mine) == count and mine["Polder"]["have"] == 1 and mine["Polder"]["state"] == "partial"
    t = owner.get(f"/api/library/series/{mine['Polder']['id']}").json()
    assert t["own"]["profile"] == 5 and [e["have"] for e in t["episodes"] if e["season"] == 1][:3] == [False, True, False]
    (folder / "Polder - S01E02 - Chapter 2 WEBDL-1080p.nl.srt").write_text("hoi")
    subs = owner.get(f"/api/library/series/{t['id']}/season/1/subtitles").json()
    assert list(subs) == [str(t["episodes"][1]["id"])] and [(*x.values(),)[0] for x in subs[list(subs)[0]]["separate"]] == ["nl"] and subs[list(subs)[0]]["built_in"] is None
    assert client(OWNER).get(f"/api/library/series/{t['id']}/season/1/subtitles").status_code == 401
    test = f"/api/library/series/{t['id']}/episode/{t['episodes'][1]['id']}/align-test"
    assert "needs a full Dutch" in owner.post(test).json()["detail"] and client(OWNER).post(test).status_code == 401
    for code, found in zip(("en", "nl"), invented(1)):
        srt(folder / f"Polder - S01E02 - Chapter 2 WEBDL-1080p.{code}.srt", found)
    choice = f"/api/library/series/{t['id']}/season/1/preview"
    assert client(OWNER).post(choice).status_code == 401 and owner.post(choice).status_code == 200
    kept = {p: p.read_bytes() for p in folder.iterdir()}
    r = owner.post(test).json()
    other = owner.post(test, json={"text": (folder / "Polder - S01E02 - Chapter 2 WEBDL-1080p.nl.srt").read_text()}).json()
    assert other["other"]["sure"] and other["theirs"] == other["lines"][0] and "isn't a full" in owner.post(test, json={"text": "hoi"}).json()["detail"]
    assert [x["sure"] for x in r["rows"]] == [True] * 7 + [False] and r["dutch"].endswith(".nl.srt") and kept == {p: p.read_bytes() for p in folder.iterdir()}
    assert owner.put(f"/api/series/{t['id']}", json={"profile": 3}).status_code == 200
    assert (t["own"]["language"], t["own"]["wanted_language"]) == ("English", "")
    assert owner.put(f"/api/series/{t['id']}", json={"language": "Dutch"}).status_code == 200 and owner.put(f"/api/series/{t['id']}", json={"language": "Klingon"}).status_code == 422
    own = owner.get(f"/api/library/series/{t['id']}").json()["own"]
    assert (own["profile"], own["wanted_language"]) == (3, "Dutch")
    cleaning = lambda **k: owner.put("/api/torrents/cleaning", json={"stalled": 12, "share_days": 14} | k).status_code
    assert client(OWNER).get("/api/torrents/settings").status_code == client(OWNER).put("/api/torrents/cleaning", json={"stalled": 9, "share_days": 9}).status_code == 401
    known = lambda: {k: v for k, v in owner.get("/api/torrents/settings").json().items() if k in ("limits", "stalled", "share_days")}
    assert known() == {"limits": None, "stalled": 12, "share_days": 14}         # no VPN here, so no torrent client
    have = next(p for p in root.rglob("*.mkv") if p.is_relative_to(root / "Polder") or "Polder" in str(p))
    extra = have.with_name("Polder.S01E02.480p.DVDRip-OLD.avi")
    extra.write_bytes(b"x" * 1000)
    assert owner.post("/api/series/doubles", json={"paths": [str(have.relative_to(root))]}).json() == {"moved": 0} and have.exists() and owner.get("/api/series").json()["doubles"] == []
    old = root / ".huisbios-recycle/2026-01-01/Polder/Old.mkv"
    old.parent.mkdir(parents=True)
    extra.rename(old)
    assert client(OWNER).get("/api/bin").status_code == client(OWNER).post("/api/bin/delete", json={"paths": ["x"]}).status_code == 401
    got = owner.get("/api/bin").json()
    assert all(x["clears"] for x in got["rows"]) and [(x["path"], x["size"]) for x in got["rows"]] == [("2026-01-01/Polder/Old.mkv", 1000)]
    assert owner.post("/api/bin/delete", json={"paths": [str(have.relative_to(root))]}).json() == {"deleted": 0} and have.exists()
    assert owner.post("/api/bin/delete", json={"paths": [got["rows"][0]["path"]]}).json() == {"deleted": 1} and not old.exists()
    assert owner.get("/api/bin").json()["rows"] == [] and "deleted from the bin" in owner.get("/api/log?test=false").text
    assert cleaning(stalled=0) == cleaning(share_days=0) == 422 and cleaning(stalled=36, share_days=7) == 200
    assert known() == {"limits": None, "stalled": 36, "share_days": 7}
    hours = {"on": True, "start": "18:00", "end": "23:30", "down_kb": 1024, "up_kb": 0}
    slow = lambda **k: owner.put("/api/torrents/slow", json=hours | k).status_code
    assert slow() == slow(on=False, end="18:00", down_kb=0) == slow(start="22:00", end="06:00") == 200
    assert [slow(**k) for k in ({"end": "18:00"}, {"down_kb": 0}, {"start": "24:00"}, {"start": "9:00"})] == [422] * 4
    assert [owner.put("/api/torrents/own", json={"days": d}).status_code for d in (-1, 30)] == [422, 200]
    got = owner.get("/api/torrents/settings").json()
    assert got["slow"] == hours | {"start": "22:00", "end": "06:00"} and got["own_days"] == 30 and got["let_go"] == []
    assert {client(OWNER).put(f"/api/torrents/{x}", json=b).status_code for x, b in (("slow", hours), ("own", {"days": 1}))} == {401}
    order = owner.get("/api/series").json()["order"]
    assert order == owner.get("/api/series").json()["standard_order"] and order[0] == "quality"
    assert owner.put("/api/series", json={"order": order[::-1]}).status_code == 200 and owner.get("/api/series").json()["order"] == order[::-1]
    assert {owner.put("/api/series", json={"order": x}).status_code for x in (order[1:], order[1:] + ["size"], order[1:] + order[1:2])} == {422}
    assert owner.get("/api/series").json()["bluray_first"] is False
    assert owner.put("/api/series", json={"bluray_first": True}).status_code == 200 and owner.get("/api/series").json()["bluray_first"] is True
    new = friend(owner, "Preview").get("/api/title/tvdb:2003").json()           # not in the library, and still with its episodes
    assert new["state"] is None and len(new["episodes"]) == 6 and new["episodes"][0]["date"] and not new["episodes"][0]["wanted"]
    # a friend's request goes to the new engine, with no change for the friend
    bea = friend(owner, "Bea", auto_approve=True)
    assert bea.post("/api/requests", json={"kind": "series", "ref": "tvdb:2003", "scope": "all"}).status_code == 200
    assert "Broken Upstream" in {t["title"] for t in owner.get("/api/library/series").json()}
    assert {x["name"] for x in owner.get("/api/overview").json()["health"]} >= {"Series", "Radarr"}
    assert owner.get("/api/missing").json()["series"]["ok"]
    assert bea.get("/api/series").status_code == 404
    # and back again
    assert owner.put("/api/series", json={"mode": "off"}).status_code == 200
    assert owner.get("/api/library/series").json() == before
    assert client(OWNER).get("/api/series").status_code == 401


def test_what_sonarr_has_is_not_downloaded_again(owner):
    """Thuisbios does the new series while Sonarr still does its own."""
    dora = friend(owner, "Dora", auto_approve=True)
    assert owner.get("/api/series").json()["both"] == []              # Thuisbios does nothing yet, so nothing comes twice
    ask = {"kind": "series", "ref": "tvdb:1002", "scope": "all"}
    assert owner.put("/api/series", json={"mode": "on"}).status_code == 200
    both = owner.get("/api/series").json()["both"]
    assert "Polder" in both and "Broken Upstream" not in both           # the last one is only in Thuisbios
    assert "The Tide Tables" not in both            # copied, but its folder wasn't found, so Thuisbios leaves it alone
    ours = {t["ref"]: t["id"] for t in owner.get("/api/library/series").json()}
    # asked for while Thuisbios had it, and from then on only in Sonarr
    assert friend(owner, "Fleur").post("/api/requests", json=ask).status_code == 200
    rid = next(r["id"] for r in owner.get("/api/requests").json() if r["ref"] == "tvdb:1002" and r["status"] == "pending")
    assert owner.delete(f"/api/library/series/{ours['tvdb:1002']}").status_code == 200
    before = log("sonarr")
    found = next(t for t in owner.get("/api/search?q=Tide").json()["series"]["data"] if t["ref"] == "tvdb:1002")
    assert (found["app"], found["id"], found["state"]) == ("Sonarr", None, "partial")
    said = "This title is already in Sonarr, so Thuisbios doesn't download it again."
    r = owner.post("/api/library/series", json={"ref": "tvdb:1002"})
    assert r.status_code == 502 and r.json()["detail"] == said
    r = owner.post(f"/api/requests/{rid}/approve", json={})
    assert r.status_code == 502 and r.json()["detail"] == said
    assert next(x for x in owner.get("/api/requests").json() if x["id"] == rid)["status"] == "pending"
    t = owner.get(f"/api/requests/{rid}/title").json()
    assert (t["app"], t["id"], t["state"]) == ("Sonarr", None, "partial")
    # a friend sees how far it is, and nothing about where
    seen = next(t for t in dora.get("/api/search?q=Tide").json()["items"] if t["ref"] == "tvdb:1002")
    assert seen["fixed"] and seen["state"] == "partial" and "Sonarr" not in json.dumps(seen)
    assert dora.get("/api/title/tvdb:1002").json()["fixed"]
    assert dora.post("/api/requests", json=ask).json()["code"] == "already_there"
    assert dora.get("/api/requests").json() == [] and log("sonarr") == before
    assert "tvdb:1002" not in {t["ref"] for t in owner.get("/api/library/series").json()}
    # moved over by itself, from the list of what only Sonarr has
    assert owner.delete(f"/api/library/series/{ours['tvdb:1003']}").status_code == 200

    def move(ref, action="over"):
        assert owner.post("/api/move/series", json={"refs": [ref], "action": action}).status_code == 200
        for _ in range(100):
            if (job := owner.get("/api/move/series/job").json())["ended"]:
                return job
            time.sleep(.1)
    assert {"tvdb:1002", "tvdb:1003"} <= {x["ref"] for x in owner.get("/api/move/series").json()["rows"]["data"]["rows"]}
    assert "still busy" in move("tvdb:1002")["left"][0]["why"]
    polder = lambda: next(s for s in httpx.get(f"http://127.0.0.1:{PORTS['sonarr']}/api/v3/series", headers={"x-api-key": KEY}, trust_env=False).json() if s["tvdbId"] == 1003)
    kept = polder()
    assert move("tvdb:1003")["done"][0]["title"] == "Polder" and polder() == kept | {"monitored": False}
    assert "Polder" not in owner.get("/api/series").json()["both"] and "tvdb:1003" in {t["ref"] for t in owner.get("/api/library/series").json()}
    assert "First move back" in owner.put("/api/series", json={"mode": "off"}).json()["detail"]
    assert move("tvdb:1003", "back")["done"] and polder() == kept and "tvdb:1003" not in {t["ref"] for t in owner.get("/api/library/series").json()}
    assert dora.get("/api/move/series").status_code == 404
    assert owner.post("/api/move/series", json={"refs": []}).status_code == 422
    assert owner.put("/api/series", json={"mode": "off"}).status_code == 200


def test_sonarr_that_does_not_answer(tmp_path):
    """The list from the last time counts, also after a restart of Thuisbios."""
    store = Store(tmp_path)

    class App:
        label = "Sonarr"

        def __init__(self, refs):
            self.refs = refs

        async def titles(self):
            return [Title("series", r, r, id=1, monitored=True) for r in self.refs]

        async def add(self, *_):
            return 9

    def hub():
        h = Hub(store)
        h.own_series, h.live["series"] = App(["tvdb:1"]), App(["tvdb:1", "tvdb:2"])
        h.own_series.mode = "on"
        return h
    store.put("connection.series", {"engine": "sonarr"})
    assert asyncio.run(hub().in_both("series")) == ["tvdb:1"]
    assert list(asyncio.run(hub().outside("series"))) == ["tvdb:2"]
    down = hub()

    async def nothing():
        raise ConnectorError("Sonarr can't be reached.")
    down.live["series"].titles = nothing

    async def look():
        assert await down.in_both("series") == []           # it isn't running, so nothing comes twice
        with pytest.raises(ConnectorError, match="already in Sonarr"):
            await down.add("series", "tvdb:2", "all", None, None)
        assert await down.add("series", "tvdb:3", "all", None, None) == 9
        store.run("DELETE FROM settings WHERE key='connection.series'")
        assert await down.add("series", "tvdb:2", "all", None, None) == 9       # Sonarr was disconnected
    asyncio.run(look())


def test_films_without_radarr(owner, world):
    root = Path(world["FILMS_DIR"])
    state = lambda: owner.get("/api/films").json()
    put = lambda **kw: owner.put("/api/films", json=kw)
    if not owner.get("/api/library/film").is_success:
        owner.put("/api/connections/film", json={"engine": "radarr", "url": f"127.0.0.1:{PORTS['radarr']}", "api_key": KEY})
    s = state()
    assert (s["mode"], s["folder"], s["key"], s["radarr"], s["own"], s["copied"]) == ("off", True, False, True, 0, 0)
    # nothing starts without a key, and only a key that works is kept
    assert "TMDB key" in put(mode="trial").json()["detail"] and "TMDB key" in owner.post("/api/films/copy").json()["detail"]
    assert "doesn't accept this key" in put(tmdb_key="wrong" * 6).json()["detail"] and not state()["key"]
    assert state()["wait"] == 90 and put(wait=0).status_code == 422 and put(wait=120).status_code == 200 and state()["wait"] == 120
    assert put(tmdb_key=TMDB_KEY).status_code == 200 and state()["key"] and TMDB_KEY not in owner.get("/api/films").text
    before = owner.get("/api/library/film").json()
    assert "another folder" in owner.post("/api/films/copy").json()["detail"]
    for name in ("The Long Low Tide (2018)", "Copper Sky (2011)"):
        (root / name).mkdir()
        (root / name / f"{name} Bluray-1080p.mkv").write_bytes(b"x" * 1000)
    calls = len(log("radarr"))
    assert owner.post("/api/films/copy").status_code == 200
    for _ in range(150):
        if (s := state())["copying"]["ended"]:
            break
        time.sleep(.2)
    assert s["copying"]["copied"] == s["copied"] == len(before) and not s["copying"]["skipped"], s
    assert owner.get("/api/library/film").json() == before
    # the trial: Radarr keeps its films, and what is new is ours
    assert put(mode="trial").status_code == 200
    assert {t["title"] for t in owner.get("/api/library/film").json()} == {t["title"] for t in before}
    found = owner.get("/api/search?q=tid").json()["film"]["data"]
    ours = next(t for t in found if t["id"] is None)
    id = owner.post("/api/library/film", json={"ref": ours["ref"], "start": "cinema", "edition": "extended"}).json()["id"]
    assert id >= 1_000_000_000 and "already" in owner.post("/api/library/film", json={"ref": ours["ref"]}).json()["detail"]
    theirs = before[0]
    assert "already" in owner.post("/api/library/film", json={"ref": theirs["ref"]}).json()["detail"]
    t = owner.get(f"/api/library/film/{id}").json()
    assert (t["own"]["start"], t["own"]["edition"], t["own"]["profile"]) == ("cinema", "extended", 4) and set(t["dates"]) == {"cinema", "digital"}
    assert t["poster"].startswith("/posters/") and owner.get(t["poster"]).content.startswith(b"\x89PNG") and client(OWNER).get(t["poster"]).status_code == 401
    assert "own" not in owner.get(f"/api/library/film/{theirs['id']}").json()
    assert owner.put(f"/api/films/{id}", json={"profile": 6, "start": "now", "edition": ""}).status_code == 200 and owner.put(f"/api/films/{id}", json={"profile": 5}).status_code == 422
    assert owner.get(f"/api/library/film/{id}").json()["own"]["profile"] == 6
    c = owner.get(f"/api/films/collections/{t['own']['collection']['id']}").json()
    assert t["own"]["collection"]["title"] == "Tidal Collection" and len(c["parts"]) == 2 and id in {p["id"] for p in c["parts"]} and not c["follow"]
    assert owner.put("/api/films/collections/9", json={"on": True}).status_code == 200 and owner.get("/api/films/collections/9").json()["follow"]
    assert [x for x in log("radarr")[calls:] if x[0] != "COMMAND"] == []             # nothing was changed there
    # preferences and sizes
    assert put(order=s["order"][::-1], sizes={"2160": 14}).status_code == 200
    s = state()
    assert s["bluray_first"] is False and put(bluray_first=True).status_code == 200 and state()["bluray_first"] is True and put(bluray_first=False).status_code == 200
    assert s["order"] == s["standard_order"][::-1] and s["sizes"]["2160"] == 14 and s["sizes"]["1080"] == 5 and put(sizes={"2160": 0}).status_code == 422
    # a friend's request, the bin and the players
    eva = friend(owner, "Eva", auto_approve=True)
    assert eva.get("/api/films").status_code == 404
    assert owner.put("/api/players/plex", json={"url": f"127.0.0.1:{PORTS['guide']}/plex", "api_key": "wrong"}).status_code >= 400 and not any(p["on"] for p in owner.get("/api/players").json())
    assert owner.put("/api/players/plex", json={"url": f"127.0.0.1:{PORTS['guide']}/plex", "api_key": "plex-token"}).json() == {"libraries": 2}
    assert "plex-token" not in owner.get("/api/players").text and owner.delete("/api/players/plex").status_code == 200
    old = root / ".huisbios-recycle/2026-01-01/Old (2001)/Old.mkv"
    old.parent.mkdir(parents=True)
    old.write_bytes(b"x" * 1000)
    row = next(x for x in owner.get("/api/bin").json()["rows"] if x["kind"] == "film")
    assert row["clears"] and owner.post("/api/bin/delete", json={"kind": "film", "paths": [row["path"]]}).json() == {"deleted": 1} and not old.exists()
    # everything to Thuisbios, and back
    assert put(mode="on").status_code == 200
    mine = {t["title"]: t for t in owner.get("/api/library/film").json()}
    assert set(mine) >= {t["title"] for t in before} and all(t["id"] >= 1_000_000_000 for t in mine.values()) and mine["Copper Sky"]["state"] == "available"
    assert state()["both"] == sorted(t["title"] for t in before)
    assert put(mode="off").status_code == 200 and owner.get("/api/library/film").json() == before and state()["both"] == []
    # switched on without a copy: only what was added here shows, and Radarr's films can't be added again
    with closing(sqlite3.connect(Path(world["CONFIG_DIR"]) / "huisbios.db")) as db, db:
        db.execute("DELETE FROM films WHERE keeper='radarr'")
    assert put(mode="on").status_code == 200 and state()["both"] == [] and state()["copied"] == 0
    assert {t["ref"] for t in owner.get("/api/library/film").json()}.isdisjoint({t["ref"] for t in before})
    assert "already in Radarr" in owner.post("/api/library/film", json={"ref": theirs["ref"]}).json()["detail"]
    assert next(t for t in owner.get("/api/search", params={"q": theirs["title"]}).json()["film"]["data"] if t["ref"] == theirs["ref"])["app"] == "Radarr"
    assert {p["ref"]: p["app"] for p in owner.get("/api/films/collections/9").json()["parts"]} == {f"tmdb:{n}": "Radarr" if f"tmdb:{n}" in {t["ref"] for t in before} else None for n in (601, 602)}
    assert put(mode="off").status_code == 200
    assert client(OWNER).get("/api/films").status_code == client(OWNER).get("/api/players").status_code == 401


def test_subtitles(owner, world):
    state = lambda: owner.get("/api/subtitles").json()
    site = lambda id, **kw: owner.put(f"/api/subtitles/sites/{id}", json=kw)
    assert [x["on"] for x in state()["sites"]] == [False, False, True] and state()["automatic"] == {"series": False, "film": False}
    assert "API key" in site("opensubtitles", api_key="no", username="sam", password="secret").json()["detail"] and "username" in site("opensubtitles", api_key="open-key", username="sam", password="wrong").json()["detail"]
    assert site("opensubtitles", api_key="open-key", username="sam", password="secret").status_code == site("subdl", api_key="subdl-key").status_code == 200
    text = owner.get("/api/subtitles").text
    assert "open-key" not in text and "secret" not in text and state()["sites"][0]["allowed"] == 20
    assert owner.put("/api/subtitles/order", json={"order": ["subdl", "subdl"]}).status_code == 422
    assert owner.put("/api/subtitles/order", json={"order": ["subdl", "opensubtitles", "release"]}).status_code == 200 and state()["sites"][0]["id"] == "subdl"
    assert owner.put("/api/subtitles/automatic/film", json={"on": True}).status_code == 200 and state()["automatic"]["film"]
    assert owner.put("/api/subtitles/release", json={"most": 4}).status_code == 200 and state()["most"] == 4 and owner.put("/api/subtitles/release", json={"most": 0}).status_code == 422
    # a film of our own, by hand
    assert owner.put("/api/films", json={"mode": "trial", "tmdb_key": TMDB_KEY}).status_code == 200
    root = Path(world["FILMS_DIR"])
    video = root / "Copper Sky (2011)/Copper Sky (2011) Bluray-1080p.mkv"
    video.parent.mkdir(exist_ok=True)
    video.write_bytes(b"x" * 200_000)
    with closing(sqlite3.connect(Path(world["CONFIG_DIR"]) / "huisbios.db")) as db, db:
        db.execute("INSERT INTO films (id,tmdb,title,year,path,profile,added,file) VALUES (1999999999,99999,'Copper Sky',2011,'Copper Sky (2011)',4,1,?)", (json.dumps({"path": str(video.relative_to(root)), "release": "", "quality": "Bluray1080p"}),))
    at = "/api/library/film/1999999999/subtitles"
    assert owner.get(at + "?files=true").json()["files"] == {"built_in": None, "separate": []}
    assert owner.post(at, json={}).status_code == 200
    for _ in range(100):
        job = owner.get(at).json()["jobs"][0]
        if not job["running"]:
            break
        time.sleep(.1)
    assert job["rows"][0]["result"] == "English subtitles added. Dutch subtitles added." and len(owner.get(at + "?files=true").json()["files"]["separate"]) == 2
    assert {x["id"]: (x["today"], x["total"]) for x in state()["sites"]} == {"subdl": (1, 1), "opensubtitles": (1, 1), "release": (0, 0)}
    number = owner.get(at).json()["jobs"][0]["number"]
    assert owner.get(f"/api/subtitles/history?before={number + 1}").json()[0]["number"] == number and owner.get("/api/subtitles/posters/film").json()["busy"] == {} and client(OWNER).get("/api/subtitles/history?before=9").status_code == 401
    bad = dict(reason="timing", file=video.with_suffix(".nl.srt").name)
    assert client(OWNER).post(at + "/bad", json=bad).status_code == 401 and owner.post(at + "/bad", json=bad | {"reason": "x"}).status_code == 422
    assert owner.post(at + "/bad", json=bad).json() == {"searching": True}
    for _ in range(100):
        if not owner.get(at).json()["jobs"][0]["running"]:
            break
        time.sleep(.1)
    report = state()["bad"][0]
    assert report["reason"] == "timing" and not video.with_suffix(".nl.srt").exists() and owner.delete(f"/api/subtitles/bad/{report['id']}").status_code == 200 and state()["bad"] == []
    assert video.with_suffix(".nl.srt").exists() and owner.get("/api/log").text.count("open-key") == 0
    # aligning it again by hand, and the report about it
    assert owner.post(at, json={"timing": True}).is_success
    for _ in range(200):
        job = owner.get(at).json()["jobs"][0]
        if not job["running"]:
            break
        time.sleep(.1)
    assert job["rows"][0]["result"] == "Aligned again, with the same result. Nothing has changed.", job
    rows = [json.loads(x) for x in owner.get("/api/subtitles/reports?kind=film&id=1999999999").text.splitlines()]
    assert rows[0]["used"] and rows[0]["found"].startswith("file:") and len(owner.get("/api/subtitles/reports").text.splitlines()) == len(rows)
    assert owner.get("/api/subtitles/reports?kind=film").status_code == 404 and client(OWNER).get("/api/subtitles/reports").status_code == 401
    with closing(sqlite3.connect(Path(world["CONFIG_DIR"]) / "huisbios.db")) as db, db:
        db.execute("DELETE FROM films WHERE id=1999999999")
    assert owner.put("/api/films", json={"mode": "off"}).status_code == 200
    for id, name in (("subdl", "SubDL"), ("opensubtitles", "OpenSubtitles")):          # there is no VPN here, so it stays off
        r = owner.put(f"/api/subtitles/sites/{id}/vpn", json={"on": True})
        assert r.status_code >= 400 and f"VPN is not connected, so {name}" in r.text
    assert not any(x["vpn"] for x in owner.get("/api/subtitles").json()["sites"])
    assert owner.delete("/api/subtitles/sites/subdl").status_code == 200 and client(OWNER).get("/api/subtitles").status_code == client(OWNER).post(at, json={}).status_code == 401


def test_calls_exist_in_official_api(owner):
    """Needs the openapi.json files; set API_SPECS to their folder to run it."""
    folder = os.environ.get("API_SPECS")
    if not folder:
        pytest.skip("API_SPECS not set")
    checked = 0
    calls = httpx.get(f"http://127.0.0.1:{PORTS['sonarr']}/_calls", trust_env=False).json()
    for app, method, path, params in calls:
        file = Path(folder) / app
        if not file.exists() or path.startswith("/x/"):
            continue
        spec = json.loads(file.read_text())["paths"]
        parts = path.split("/")
        match = [p for p in spec if method in spec[p] and len(p.split("/")) == len(parts)
                 and all(a == b or a.startswith("{") for a, b in zip(p.split("/"), parts))]
        assert match, (app, method, path)
        known = {x["name"] for m in match for x in spec[m][method].get("parameters", [])}
        assert set(params) <= known, (app, method, path, set(params) - known)
        checked += 1
    assert checked > 40


def test_open_pages_can_tell_there_is_a_newer_one(owner):
    from server.web import WEB, build_of
    for base, folder in ((OWNER, "owner"), (FRIENDS, "friends")):
        c, build = client(base), build_of(folder)
        assert c.get("/api/build").json() == {"build": build}               # also without being logged in
        page = c.get("/")
        assert f'<html data-build="{build}" lang="en">' in page.text and page.headers["cache-control"] == "no-cache"
        assert c.get("/api/state").headers["x-build"] == c.get("/app/app.js").headers["x-build"] == build
    assert build_of("owner") != build_of("friends") and (WEB / "shared/ui.js").is_file()


def test_calendar_link(owner, world):
    about = lambda: owner.get("/api/week").json()
    address = lambda url: owner.put("/api/friends/address", json={"url": url})
    before, out, https = owner.get("/api/friends").json()["url"], client(FRIENDS), {"x-forwarded-proto": "https"}
    try:
        for url, problem in (("", "address"), ("http://films.example.com", "https"), ("https://192.168.1.10", "home")):
            address(url)
            assert about() | {"used": None} == {"on": True, "problem": problem, "link": None, "used": None}
        address("https://films.example.com")
        link = about()["link"]
        code = link.removeprefix("https://films.example.com/week/")
        assert len(code) == 40 and code.isalnum() and about()["used"] is None

        assert out.get("/week/" + code).status_code == 403                                     # only over HTTPS
        r = out.get("/week/" + code, headers=https)
        got = r.json()
        assert r.status_code == 200 and r.headers["cache-control"] == "no-store" and r.headers["x-robots-tag"] == "noindex, nofollow, noarchive" and r.headers["referrer-policy"] == "no-referrer" and got["complete"] is True and about()["used"]
        items = [i for d in got["days"] for i in d["items"]]
        assert "Lighthouse North" in {i["title"] for i in items} and {i["kind"] for i in items} == {"series", "film"}
        assert all(set(i) == ({"kind", "title", "release"} if i["kind"] == "film" else {"kind", "title", "episode", "time"}) for i in items)
        assert set(got) == {"today", "until", "complete", "days"} and got["days"] == sorted(got["days"], key=lambda d: d["date"])

        # nowhere else, and not without the right code
        assert client(OWNER).get("/week/" + code, headers=https).status_code == 404
        assert client(OWNER).get("/api/week").status_code == 401 and out.get("/api/week").status_code == 404
        wrong = out.get("/week/" + code[:-1] + "é", headers=https)
        assert (wrong.status_code, wrong.json()) == (404, out.get("/nothing").json())

        owner.put("/api/week", json={"on": False})
        assert about()["on"] is False and out.get("/week/" + code, headers=https).status_code == 404
        owner.put("/api/week", json={"on": True})
        assert about()["link"] == link and out.get("/week/" + code, headers=https).status_code == 200
        owner.post("/api/week/new")
        new = about()["link"].rsplit("/", 1)[1]
        assert new != code and about()["used"] is None and out.get("/week/" + code, headers=https).status_code == 404

        assert [out.get(f"/week/{n}", headers=https).status_code for n in range(40)][-1] == 429
        assert out.get("/week/" + new, headers=https).status_code == 200                       # guessing doesn't shut out your own link
        text = owner.get("/api/log").text
        assert code not in text and new not in text and "calendar link: read" in text and "calendar link: new code" in text
    finally:
        address(before)


def test_calendar_link_counts_whole_days_of_your_own(tmp_path, monkeypatch):
    asked = []

    class Shelf:
        def __init__(self, kind):
            self.kind = kind

        async def calendar(self, start, end):
            asked.append((start.isoformat(), end.isoformat()))
            if self.kind == "film":
                raise ConnectorError("Can't reach http://192.168.1.10")
            return [{"kind": "series", "title_id": 1, "title": "Night", "detail": "S01E01 One", "date": "2026-12-27T23:30:00Z", "have": False}]

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.fromtimestamp(1798414200, tz)      # 28 December 00:30 in Amsterdam, still the 27th in UTC
    monkeypatch.setenv("TZ", "Europe/Amsterdam")
    time.tzset()
    try:
        monkeypatch.setattr("server.hub.datetime", Clock)
        hub = Hub(Store(tmp_path))
        monkeypatch.setattr(hub, "library", Shelf)
        got = asyncio.run(WeekLink(hub.store, hub).read())
    finally:
        monkeypatch.undo()
        time.tzset()
    assert set(asked) == {("2026-12-28T00:00:00+01:00", "2027-01-04T23:59:59+01:00")}
    assert got == {"today": "2026-12-28", "until": "2027-01-04", "complete": False, "days": [
        {"date": "2026-12-28", "weekday": "Monday", "items": [{"kind": "series", "title": "Night", "episode": "S01E01 One", "time": "00:30"}]}]}


def test_history(owner):
    assert client(OWNER).get("/api/history").status_code == 401
    assert set(owner.get("/api/history").json()) == {"rows", "more", "problems", "reading"}

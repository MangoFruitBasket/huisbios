"""Notifications: encrypted the way phones expect, to the right people, once."""
import asyncio
import json
import time

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
from cryptography.hazmat.primitives import hashes

from server import push
from server.connectors import ConnectorError, Title
from server.inbox import Inbox
from server.push import Push, b64, encrypt, point, private, unb64
from server.requests import Requests
from server.store import Store, digest


def test_example_from_the_standard():
    """RFC 8291, appendix A."""
    own = ec.derive_private_key(int.from_bytes(unb64("yfWPiYE-n46HLnH0KqZOF1fJJU3MYrct3AELtAQ-oRw")), push.CURVE)
    out = encrypt(b"When I grow up, I want to be a watermelon",
                  "BCVxsr7N_eNgVRqvHtD0zTZsEc6-VV-JvLexhqUzORcxaOzi6-AYWXvTBHm4bjyPjs7Vd8pZGH6SRpkNtoIAiw4", "BTBZMqHH6r4Tts7J_aSIgg",
                  own, unb64("DGv6ra1nlYgDCS1FRnbzlw"))
    assert b64(out) == ("DGv6ra1nlYgDCS1FRnbzlwAAEABBBP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27mlmlMoZIIgDll6e3vCYLocInmYWAmS6Tlz"
                        "AC8wEqKK6PBru3jl7A_yl95bQpu6cVPTpK4Mqgkf1CXztLVBSt2Ks3oZwbuwXPXLWyouBWLVWGNWQexSgSxsj_Qulcy4a-fN")


@pytest.mark.parametrize("url,ok", [
    ("http://192.168.1.10:8700", True), ("http://100.101.102.103:8700", True), ("http://tower:8700", True), ("https://nas.tail1234.ts.net", True),
    ("http://172.32.0.1", False), ("http://8.8.8.8", False), ("https://example.com", False), ("http://100.128.0.1", False), ("ftp://10.0.0.1", False),
    ("http://10.0.0.1:99999", False), ("http://[::1]", False), ("http://evil.ts.net.example.com", False), ("http://192.168.1.10@example.com", False)])
def test_only_private_addresses(url, ok):
    assert private(url) is ok


@pytest.fixture
def w(tmp_path, monkeypatch):
    w = type("World", (), {"sent": [], "answers": [], "progress": {}})()

    def answer(r):
        w.sent.append(r)
        return httpx.Response(w.answers.pop(0) if w.answers else 201)
    real = httpx.AsyncClient
    monkeypatch.setattr(push.httpx, "AsyncClient", lambda **k: real(transport=httpx.MockTransport(answer)))
    monkeypatch.setattr(push, "WAIT", (0, 0, 0))
    w.store = Store(tmp_path)
    w.requests = Requests(w.store, None)

    async def listing():
        return [r | {"progress": w.progress.get(r["id"], r["status"])} for r in w.store.all("SELECT * FROM requests")]
    w.requests.listing = listing
    w.push = Push(w.store, w.requests)
    key = ec.generate_private_key(push.CURVE)

    def person(name):
        uid = w.store.add_user(name, "x" * 10, "friend")
        token = w.store.open_session(uid, 1, "friend")
        w.push.add(digest(token), push.SERVICE + name, b64(point(key.public_key())), b64(b"a" * 16))
        return uid, token

    def request(title, *people):
        rid = w.store.run("INSERT INTO requests (kind,ref,title,status,created) VALUES ('film',?,?,'approved',?)", title, title, time.time()).lastrowid
        for p in people:
            w.store.run("INSERT INTO request_people VALUES (?,?,?)", rid, p, time.time())
        return rid

    def go(work=None):
        async def run():
            r = work() if work else w.push.look()
            if asyncio.iscoroutine(r):
                await r
            await asyncio.gather(*w.push.busy)
        asyncio.run(run())
        out = [str(r.url).removeprefix(push.SERVICE) for r in w.sent]
        w.last = w.sent[-1] if w.sent else None
        w.sent.clear()
        return sorted(out)
    w.person, w.request, w.go = person, request, go
    return w


def test_right_people_once(w):
    (anna, _), (ben, _), (cas, _) = map(w.person, ("anna", "ben", "cas"))
    old = w.request("Old", anna)
    w.progress[old] = "available"
    assert w.go() == []                     # was ready before the app existed
    rid = w.request("Tide", anna, ben)
    assert w.go(lambda: w.push.accepted(rid, by=ben)) == ["anna"]
    w.progress[rid] = "downloading"
    assert w.go() == []
    w.progress[rid] = "available"
    assert w.go() == ["anna", "ben"]
    assert w.go() == []


def test_library_that_does_not_answer(w):
    anna, _ = w.person("anna")
    rid = w.request("Tide", anna)
    assert w.go() == []                     # says "approved": nothing is known, so nothing is written down
    w.progress[rid] = "available"
    assert w.go() == []


def test_ends_with_the_login(w):
    anna, token = w.person("anna")
    rid = w.request("Tide", anna)
    w.store.close_session(token)
    assert w.go(lambda: w.push.tell(rid, "ready")) == [] and w.store.all("SELECT * FROM phones") == []


def test_service_answers(w):
    anna, _ = w.person("anna")
    rid = w.request("Tide", anna)
    w.answers = [503, 429, 201]
    assert w.go(lambda: w.push.tell(rid, "ready")) == ["anna"] * 3
    head = dict(p.strip().split("=", 1) for p in w.last.headers["authorization"].removeprefix("vapid ").split(","))
    text, sig = head["t"].rsplit(".", 1)
    raw = unb64(sig)
    ec.EllipticCurvePublicKey.from_encoded_point(push.CURVE, unb64(head["k"])).verify(
        encode_dss_signature(int.from_bytes(raw[:32]), int.from_bytes(raw[32:])), text.encode(), ec.ECDSA(hashes.SHA256()))
    assert json.loads(unb64(text.split(".")[1]))["aud"] == "https://fcm.googleapis.com"
    assert Push(w.store, w.requests).public == head["k"]        # the same after a restart
    w.answers = [410]
    assert w.go(lambda: w.push.tell(rid, "ready")) == ["anna"] and w.store.all("SELECT * FROM phones") == []


def test_owner_hears_about_new_requests(w):
    (sieb, _), (anna, _) = map(w.person, ("sieb", "anna"))
    w.store.run("INSERT INTO admins VALUES (?)", sieb)
    rid = w.request("Tide", anna)
    by = {"id": anna, "name": "anna"}
    assert w.go(lambda: w.push.asked(rid, by)) == []            # approved automatically
    w.store.run("UPDATE requests SET status='pending' WHERE id=?", rid)
    assert w.go(lambda: w.push.asked(rid, by)) == ["sieb"]
    assert w.go(lambda: w.push.asked(rid, {"id": sieb, "name": "sieb"})) == []      # your own request


def test_declined_with_the_reason(w, monkeypatch):
    (anna, _), (ben, _) = map(w.person, ("anna", "ben"))
    rid = w.request("Tide", anna)
    w.store.run("UPDATE requests SET status='pending' WHERE id=?", rid)
    said = []
    monkeypatch.setattr(push, "encrypt", lambda message, *_: said.append(json.loads(message)) or b"x")
    assert w.go(lambda: w.requests.decline(rid, "Not tonight")) == ["anna"]
    assert said == [{"what": "declined", "title": "Tide", "id": rid, "reason": "Not tonight"}]
    w.progress[rid] = "declined"
    assert w.go() == []


def test_what_an_admin_added(w, monkeypatch):
    (sieb, _), (anna, _) = map(w.person, ("sieb", "anna"))
    boss = w.store.add_user("boss", "x" * 10, "owner")
    made = lambda who: w.store.run("INSERT INTO admins VALUES (?)", who) and w.push.main_admin()
    season = lambda n, have, total: {"number": n, "have": have, "total": total, "monitored": True}
    show, film = Title("series", "tvdb:1", "Tide", have=0, total=9), Title("film", "tmdb:1", "Ferry", state="wanted")
    there = {"series": [show], "film": [film]}

    class Hub:
        async def titles(self, kind):
            if there[kind] is None:
                raise ConnectorError("down")
            return there[kind]
    w.requests.hub = Hub()
    said = []
    monkeypatch.setattr(push, "encrypt", lambda message, *_: said.append(json.loads(message)) or b"x")
    look = lambda: w.go(w.push.look_added)
    made(sieb), made(anna)
    w.push.added({"id": boss}, "series", "tvdb:1")
    w.push.added({"id": anna}, "film", "tmdb:1")
    show.seasons = [season(0, 1, 1), season(1, 3, 6), season(2, 0, 3)]
    show.have = 3
    assert look() == []
    show.seasons, show.have = [season(0, 1, 1), season(1, 6, 6), season(2, 1, 3)], 7
    film.state = "available"
    assert look() == ["anna", "sieb"]       # the owner's login has no phone: the first admin's
    assert sorted((s["title"], s.get("seasons"), s["id"] < 0) for s in said) == [("Ferry", None, True), ("Tide", [1], True)]
    assert look() == []
    show.total, show.seasons[2] = 8, season(2, 2, 3)        # the last episode wasn't on TV yet
    show.have = 8
    assert look() == ["sieb"] and said[-1]["seasons"] == [2]
    show.seasons[2], show.have, show.total = season(2, 3, 3), 9, 9
    assert look() == []                     # once per season
    w.store.run("UPDATE added SET created=0")
    there["series"] = None
    assert look() == [] and w.store.one("SELECT 1 FROM added")
    there["series"] = []
    assert look() == [] and not w.store.one("SELECT 1 FROM added")

    w.store.run("DELETE FROM admins WHERE user_id=?", sieb)
    assert w.push.main_admin() == anna
    ben, _ = w.person("ben")
    made(sieb), made(ben)
    w.store.run("DELETE FROM admins WHERE user_id=?", anna)
    assert w.push.main_admin() is None      # doesn't guess


def test_alerts_once_per_problem_and_once_a_day(w, monkeypatch):
    (sieb, _), (anna, _) = map(w.person, ("sieb", "anna"))
    inbox = Inbox(w.store, None, None, None, w.push)
    clock = [1_000_000.0]
    monkeypatch.setattr(time, "time", lambda: clock[0])
    said = []
    monkeypatch.setattr(push, "encrypt", lambda message, *_: said.append(json.loads(message)) or b"x")
    for token in w.store.all("SELECT token FROM sessions"):
        w.store.run("UPDATE sessions SET expires=? WHERE token=?", clock[0] + 10 * 86400, token["token"])

    def add(key, what):
        w.store.run("INSERT OR REPLACE INTO notices (key,source,what,data,since,shown) VALUES (?,'test',?,'{}',?,?)", key, what, clock[0], clock[0])
    alert = lambda: w.go(inbox.alert)
    add("folder:series:folder", "folder")
    add("warning:series:1", "warning")
    assert alert() == [] and w.store.one("SELECT 1 FROM notices WHERE pushed=0")        # no main admin yet
    w.store.run("INSERT INTO admins VALUES (?)", sieb)
    assert alert() == ["sieb"] and said == [{"what": "alert", "code": "folder"}]
    assert alert() == []                            # once per problem
    add("folder:film:folder", "folder")
    assert alert() == []                            # once a day per kind
    add("vpn", "vpn")
    assert alert() == ["sieb"] and said[-1]["code"] == "vpn"
    clock[0] += 86400
    assert alert() == ["sieb"] and said[-1]["code"] == "folder"       # the second folder, still there a day later
    w.store.put("alerts", False)
    add("usenet:disk", "disk")
    assert alert() == []
    w.store.put("alerts", True)
    assert alert() == ["sieb"] and said[-1]["code"] == "disk"

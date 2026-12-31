"""The log that people share when something is wrong."""
import asyncio
import json
import time

import httpx

from server import diary, web


def test_nothing_private_gets_out():
    settings = {"usenet_servers": [{"host": "news.example.net", "username": "anna7", "password": 'pa"ss-word', "port": 563, "connections": 30}],
                "indexers": [{"name": "Shelf", "url": "https://shelf.example.org/api", "api_key": "0123456789abcdef"}],
                "home_address": {"name": "my-house", "token": "aaaa-bbbb"}, "vpn": {"login": {"id": "p1234567"}}, "series_mode": "on"}
    secrets = diary.secrets_of(settings)
    text = """login anna7 at news.example.net with pa"ss-word, 0123456789abcdef my-house aaaa-bbbb p1234567 """ + json.dumps({"x": 'pa"ss-word'}) + """
      https://other.example.com/get?apikey=zzz 203.0.113.9 magnet:?xt=urn:btih:abc&tr=http://t.example/announce/PASS me@example.com passkey=qqqq
      Show.S01E01.1080p.WEB-DL 5.1 sda1 2026-12-26 03:00:00.123 speed=81.3MB/s version 1.2.3"""
    out = diary.scrub(text, secrets)
    for bad in ("anna7", "news.example", "ss-word", "0123456789", "my-house", "aaaa", "p1234567", "zzz", "203.0", "urn:btih", "PASS", "me@", "qqqq", "example.com"):
        assert bad not in out, (bad, out)
    for good in ("Show.S01E01.1080p.WEB-DL 5.1", "03:00:00.123", "81.3MB/s", "1.2.3"):
        assert good in out, out


def test_keeps_within_limits(tmp_path, monkeypatch):
    monkeypatch.setattr(diary, "LIMIT", 5000)
    d = diary.Diary("x")
    d("early", n=1)
    d.open(tmp_path)
    for n in range(300):
        d("line", n=n, text="two\nlines")
    assert sum(p.stat().st_size for p in tmp_path.iterdir()) < 11_000 and "n=299" in d.read() and len(list(tmp_path.iterdir())) == 2
    assert all("[x]" in line for line in d.read().splitlines())
    d.path = tmp_path / "gone" / "log.txt"
    d("still no error")


def test_disks(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    out = diary.measure({"downloads": tmp_path / "a", "series": tmp_path / "b"}, size=16 * diary.MB)
    assert len(out) == 6 and "MB/s" in out[0] and "copy from downloads to series" in out[2] and "hard link inside series: works" in out, out
    assert not list(tmp_path.rglob("*test*"))
    assert "No such file" in diary.measure({"x": tmp_path / "none"}, size=1)[0]
    m = diary.Machine()
    assert m.look() == {}
    time.sleep(.1)
    assert "disks" in m.look()
    assert len(diary.about({"downloads": tmp_path})) >= 3 and "test_diary" in diary.stacks()


def test_a_slow_answer_is_in_the_log(monkeypatch):
    said = []
    monkeypatch.setattr(web, "SLOW", 0.05)
    monkeypatch.setattr(web.note, "seldom", lambda key, seconds, what, **facts: said.append((what, facts)))
    app = web.base_app("owner")

    @app.get("/week/{key}")
    async def week(key: str):
        await asyncio.sleep(.1 if key == "secretkey" else 0)

    async def ask():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://here") as client:
            await client.get("/week/quick")
            await client.get("/week/secretkey")

    asyncio.run(ask())
    assert [(what, facts["page"]) for what, facts in said] == [("slow answer", "/week/{key}")]          # the key stays out

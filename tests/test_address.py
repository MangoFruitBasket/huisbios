"""The name for your home, over time."""
import asyncio

import httpx
import pytest

from server import address
from server.connectors import ConnectorError
from server.store import Store


@pytest.fixture
def w(tmp_path, monkeypatch):
    w = type("World", (), {"ip": "8.8.4.4", "told": [], "down": False})()

    def answer(r):
        if r.url.host == "api.ipify.org":
            return httpx.Response(200, text=w.ip)
        if w.down:
            raise httpx.ConnectError(f"failed for {r.url}")
        w.told.append(r.url.params["ip"])
        return httpx.Response(200, text="OK")
    real = httpx.AsyncClient
    monkeypatch.setattr(address.httpx, "AsyncClient", lambda **k: real(transport=httpx.MockTransport(answer)))
    monkeypatch.setattr(address, "MY_IP", "https://api.ipify.org")
    monkeypatch.delenv("IP_CHECK", raising=False)
    w.home = address.HomeAddress(Store(tmp_path))
    w.setup = {"provider": "duckdns", "values": {"name": "sieb", "token": "1234abcd-token"}}
    w.tell = lambda: asyncio.run(w.home.tell(w.setup))
    return w


def test_only_tells_what_is_new(w):
    w.tell()
    w.tell()
    assert w.told == ["8.8.4.4"]
    w.ip = "1.1.1.1"
    w.tell()
    assert w.told == ["8.8.4.4", "1.1.1.1"]
    w.home.seen["told"] -= 90000            # once a day it is confirmed
    w.tell()
    assert len(w.told) == 3


def test_problems_say_nothing_secret_and_are_tried_again(w):
    w.down = True
    with pytest.raises(ConnectorError) as e:
        w.tell()
    assert "token" not in str(e.value) and e.value.__cause__ is None and w.home.seen["ip"] is None
    w.down = False
    w.tell()
    assert w.told == ["8.8.4.4"]


def test_strange_answers_are_not_passed_on(w):
    for w.ip in ("<html>login</html>", "192.168.1.5", "100.64.3.2", "2001:db8::1", ""):
        with pytest.raises(ConnectorError):
            w.tell()
    assert not w.told

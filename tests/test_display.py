from types import SimpleNamespace as NS
from unittest.mock import MagicMock

import pytest
import requests

from app import create_app
from app.config import Config

ENV = {"ND_URL": "http://nd:4533", "ND_USER": "u", "ND_PASS": "p"}
HOME = {"REMOTE_ADDR": "192.168.1.20"}
NP = {"index": 0, "position": "0:01:00", "duration": "0:05:00", "title": "T1", "artist": "A",
      "album": "Blue Hour", "state": "PLAYING", "cover": "al-1"}


@pytest.fixture
def ctx():
    app = create_app(Config.from_env(ENV))
    player = app.extensions["player"] = MagicMock()
    player.status.return_value = dict(NP)
    return app.test_client(), player


def get(c, path, addr="192.168.1.20", forwarded=None):
    headers = {"X-Forwarded-For": forwarded} if forwarded else {}
    return c.get(path, environ_base={"REMOTE_ADDR": addr}, headers=headers)


@pytest.mark.parametrize("addr", ["192.168.1.20", "10.0.0.5", "172.16.3.4", "127.0.0.1", "::1",
                                  "fd12:3456::1", "fe80::1", "::ffff:192.168.1.20"])
def test_open_to_the_home_network_without_a_login(ctx, addr):
    c, _ = ctx
    assert get(c, "/display", addr).status_code == 200


@pytest.mark.parametrize("addr", ["8.8.8.8", "2001:4860::8888",
                                  "100.64.0.1",                # Tailscale: reaches in from outside
                                  "203.0.113.9", "198.18.0.1",  # reserved ranges ipaddress calls "private"
                                  "not-an-ip"])
def test_blocked_from_outside(ctx, addr):
    c, _ = ctx
    for path in ("/display", "/display/now", "/display/cover/al-1"):
        assert get(c, path, addr).status_code == 403


def test_through_the_proxy_the_address_it_added_decides(ctx):
    c, _ = ctx
    # The proxy (a home address itself) appends the real client last.
    assert get(c, "/display", "172.18.0.2", forwarded="192.168.1.20").status_code == 200
    assert get(c, "/display", "172.18.0.2", forwarded="9.9.9.9").status_code == 403
    # An outside client can't get in by sending its own header claiming a home address.
    assert get(c, "/display", "172.18.0.2", forwarded="192.168.1.20, 9.9.9.9").status_code == 403


def test_the_rest_of_the_app_is_unaffected(ctx):
    c, _ = ctx
    assert get(c, "/healthz", "8.8.8.8").status_code == 200  # still up to the login proxy, as before


def test_page_is_self_contained_under_display(ctx):
    c, _ = ctx
    html = get(c, "/display").text
    assert "/display/now" in html and "/display/cover/" in html
    assert "/static/" not in html and "serviceWorker" not in html  # one proxy rule covers everything


def test_now_gives_the_cover_and_state(ctx):
    c, player = ctx
    assert get(c, "/display/now").json == {"state": "playing", "cover": "al-1", "title": "T1",
                                           "artist": "A", "album": "Blue Hour"}
    player.status.return_value = dict(NP, state="PAUSED_PLAYBACK")
    assert get(c, "/display/now").json["state"] == "paused"


@pytest.mark.parametrize("status", [None, dict(NP, state="STOPPED"), dict(NP, cover=None)])
def test_now_is_idle_when_nothing_is_showing(ctx, status):
    c, player = ctx
    player.status.return_value = status
    assert get(c, "/display/now").json == {"state": "idle", "cover": None}


def test_now_reads_speaker_trouble_as_idle(ctx):
    c, player = ctx
    player.status.side_effect = requests.ConnectionError()
    r = get(c, "/display/now")
    assert r.status_code == 200 and r.json["state"] == "idle"


def test_cover_is_served_under_display(ctx, monkeypatch):
    c, _ = ctx
    monkeypatch.setattr("app.navidrome._covers.get",
                        lambda *a, **k: NS(ok=True, content=b"IMG", headers={"Content-Type": "image/jpeg"}))
    r = get(c, "/display/cover/al-1?size=1000")
    assert r.status_code == 200 and r.data == b"IMG"

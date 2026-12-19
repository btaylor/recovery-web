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
    for url in ("/display/now", "/display/cover/", "/display/albums", "/display/play/"):
        assert url in html
    assert "/static/" not in html and "serviceWorker" not in html  # one proxy rule covers everything


def test_page_script_declares_no_globals_a_kiosk_app_could_collide_with(ctx):
    """Kiosk Satellite injects its own script with a global `seed`; a top-level `let seed` of ours was a
    SyntaxError that stopped the whole display script, leaving the screen black."""
    import re

    c, _ = ctx
    reporter, main = re.findall(r"<script>(.*?)</script>", get(c, "/display").text, re.S)
    assert main.strip().startswith("(() => {") and main.strip().endswith("})();")
    assert re.findall(r"^\s*function (\w+)", reporter, re.M) == ["playDisplayOops"]  # its one, distinct global


def test_wall_is_three_across_with_no_live_blur_over_it(ctx):
    import re

    c, _ = ctx
    css = re.search(r"<style>(.*?)</style>", get(c, "/display").text, re.S).group(1)
    assert "grid-template-columns: repeat(3, 1fr)" in css  # not a minimum width: CSS width varies with pixel scaling
    for rule in (r"\.pill \{", r"#back \{"):  # both float over the scrolling wall; a live blur made scrolling slow
        assert "backdrop-filter" not in re.search(rule + r"(.*?)\}", css, re.S).group(1)


def test_nothing_that_animates_redraws_a_blur_every_frame(ctx):
    import re

    c, _ = ctx
    css = re.search(r"<style>(.*?)</style>", get(c, "/display").text, re.S).group(1)
    assert "backdrop-filter" not in css  # live blurs of what's behind: redrawn on every frame of a fade or zoom
    assert ".info #now" not in css  # the details dim the art with a dark layer, not a filter on the art


def test_a_tapped_cover_shows_it_is_loading_and_other_taps_wait(ctx):
    c, _ = ctx
    page = get(c, "/display").text
    assert ".tile.chosen::after" in page and "@keyframes spin" in page  # the ring while the album starts
    assert "if (starting) return;" in page  # a second tap mid-load mustn't send a second album


def test_now_names_the_album_so_a_new_track_on_it_keeps_the_same_art(ctx):
    c, player = ctx
    # Navidrome's per-song cover ids differ track to track, even when the album shares one picture.
    for cover in ("mf-1_abc", "mf-2_def"):
        player.status.return_value = dict(NP, cover=cover, song=NS(album_id="al-blue"))
        assert get(c, "/display/now").json["album_id"] == "al-blue"
    page = get(c, "/display").text
    assert "if (art === shownArt)" in page  # the page compares the art, not the cover id


def test_now_gives_the_cover_and_state(ctx):
    c, player = ctx
    assert get(c, "/display/now").json == {"state": "playing", "cover": "al-1", "album_id": None, "title": "T1",
                                           "artist": "A", "album": "Blue Hour", "starred": False}
    player.status.return_value = dict(NP, starred="2026-12-01T10:00:00Z")  # Navidrome's field is a timestamp
    assert get(c, "/display/now").json["starred"] is True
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


def test_albums_is_a_page_of_the_shuffle_as_json(ctx):
    c, _ = ctx
    shuffle = c.application.extensions["shuffle"] = MagicMock()
    shuffle.page.return_value = [NS(id=f"a{i}", name=f"Album {i}", artist="A", cover_art=f"c{i}") for i in range(48)]
    body = get(c, "/display/albums?offset=48&seed=7").json
    assert shuffle.page.call_args.args[1:] == (7, 48, 48)  # seed, offset, page size
    assert body["albums"][0] == {"id": "a0", "name": "Album 0", "artist": "A", "cover": "c0"}
    assert body["next"] == 96 and body["seed"] == 7
    shuffle.page.return_value = shuffle.page.return_value[:5]  # the last page
    assert get(c, "/display/albums?offset=96&seed=7").json["next"] is None


def test_albums_starts_a_new_shuffle_without_a_seed(ctx):
    c, _ = ctx
    shuffle = c.application.extensions["shuffle"] = MagicMock()
    shuffle.page.return_value = []
    assert get(c, "/display/albums").json["seed"] > 0


def play(c, addr="192.168.1.20", headers={"X-Display": "1"}):
    return c.post("/display/play/al1", environ_base={"REMOTE_ADDR": addr}, headers=headers)


def test_tapping_a_cover_plays_the_album(ctx):
    c, player = ctx
    assert play(c).status_code == 204
    player.play_album.assert_called_once_with("al1")


def test_play_needs_the_displays_own_header(ctx):
    c, player = ctx
    assert play(c, headers={}).status_code == 403  # e.g. a form on another web page, posted from a home device
    player.play_album.assert_not_called()


def test_play_is_home_network_only_too(ctx):
    c, player = ctx
    assert play(c, addr="9.9.9.9").status_code == 403
    player.play_album.assert_not_called()


def test_play_with_no_speaker_says_so(ctx):
    from app.sonos import NoRoom

    c, player = ctx
    player.play_album.side_effect = NoRoom("Pick a room first.")
    r = play(c)
    assert r.status_code == 409 and r.text == "Pick a room first."


def star(c, addr="192.168.1.20", headers={"X-Display": "1"}):
    return c.post("/display/star", environ_base={"REMOTE_ADDR": addr}, headers=headers)


def test_favourite_toggles_whats_playing_and_says_the_new_state(ctx):
    c, player = ctx
    player.star_current.return_value = True
    assert star(c).json == {"starred": True}
    player.star_current.return_value = False
    assert star(c).json == {"starred": False}


def test_favourite_of_something_not_in_the_library_is_a_404(ctx):
    c, player = ctx
    player.star_current.return_value = None  # e.g. the radio, or nothing playing
    assert star(c).status_code == 404


def test_favourite_needs_the_displays_header_and_the_home_network(ctx):
    c, player = ctx
    assert star(c, headers={}).status_code == 403
    assert star(c, addr="9.9.9.9").status_code == 403
    player.star_current.assert_not_called()


def track(c, direction, addr="192.168.1.20", headers={"X-Display": "1"}):
    return c.post(f"/display/track/{direction}", environ_base={"REMOTE_ADDR": addr}, headers=headers)


@pytest.mark.parametrize("direction", ["next", "prev"])
def test_swipes_skip_tracks(ctx, direction):
    c, _ = ctx
    sonos = c.application.extensions["sonos"] = MagicMock()
    assert track(c, direction).status_code == 204
    sonos.transport.assert_called_once_with(direction)


def test_track_only_goes_next_or_previous(ctx):
    c, _ = ctx
    sonos = c.application.extensions["sonos"] = MagicMock()
    assert track(c, "toggle").status_code == 404  # pause isn't a swipe
    sonos.transport.assert_not_called()


def test_track_needs_the_displays_header_and_the_home_network(ctx):
    c, _ = ctx
    sonos = c.application.extensions["sonos"] = MagicMock()
    assert track(c, "next", headers={}).status_code == 403
    assert track(c, "next", addr="9.9.9.9").status_code == 403
    sonos.transport.assert_not_called()


def playpause(c, addr="192.168.1.20", headers={"X-Display": "1"}):
    return c.post("/display/playpause", environ_base={"REMOTE_ADDR": addr}, headers=headers)


def test_playpause_toggles_the_speakers(ctx):
    c, _ = ctx
    sonos = c.application.extensions["sonos"] = MagicMock()
    assert playpause(c).status_code == 204
    sonos.transport.assert_called_once_with("toggle")


def test_playpause_needs_the_displays_header_and_the_home_network(ctx):
    c, _ = ctx
    sonos = c.application.extensions["sonos"] = MagicMock()
    assert playpause(c, headers={}).status_code == 403
    assert playpause(c, addr="9.9.9.9").status_code == 403
    sonos.transport.assert_not_called()


def test_details_have_play_pause_previous_and_next(ctx):
    c, _ = ctx
    page = get(c, "/display").text
    for button in ('id="prev"', 'id="toggle"', 'id="next"'):
        assert button in page
    assert "/display/playpause" in page


def test_kiosk_satellite_screensaver_is_held_off_only_while_music_plays(ctx):
    """In Kiosk Satellite the app's own screensaver blanks the screen; the page holds it off while
    playing (and for a while after a pause) and dismisses it when music starts."""
    c, _ = ctx
    page = get(c, "/display").text
    assert "window.kioskSatellite" in page
    assert 'kioskCall("setInteractionActive", hold, "media")' in page
    assert 'kioskCall("stopScreensaver")' in page
    assert "PAUSE_SLEEP_MS" in page


def test_cover_is_served_under_display(ctx, monkeypatch):
    c, _ = ctx
    monkeypatch.setattr("app.navidrome._covers.get",
                        lambda *a, **k: NS(ok=True, content=b"IMG", headers={"Content-Type": "image/jpeg"}))
    r = get(c, "/display/cover/al-1?size=1000")
    assert r.status_code == 200 and r.data == b"IMG"

from types import SimpleNamespace as NS
from unittest.mock import MagicMock

import pytest

from app.player import Player
from app.scrobble import Scrobbler


def song(i):
    return NS(id=f"s{i}", title=f"T{i}", artist="A", album="Al", genre="Jazz", cover_art=f"c{i}",
              content_type="audio/mpeg", duration=300, starred=None)


@pytest.fixture
def s():
    nd, sonos = MagicMock(), MagicMock()
    nd.get_album.return_value = NS(name="Blue Hour", song=[song(1), song(2)])
    nd.get_stream_url.side_effect = lambda sid, tformat: (f"http://nd/stream?id={sid}", {})
    p = Player(nd, sonos)
    p._run = lambda fn, *args: None  # no mix
    p.play_album("al")
    return Scrobbler(p)


def at(s, index, position, duration="0:05:00"):
    s.player.sonos.now_playing.return_value = {"index": index, "position": position, "duration": duration,
                                               "title": f"T{index + 1}", "artist": "A", "album": "Al"}
    s.tick()


def scrobbled(s):
    return [c.args[0] for c in s.player.nd.scrobble.call_args_list]


def test_a_track_is_scrobbled_once_after_half_of_it_has_played(s):
    at(s, 0, "0:02:00")
    assert scrobbled(s) == []
    at(s, 0, "0:02:30")
    at(s, 0, "0:03:00")
    assert scrobbled(s) == ["s1"]
    assert s.player.nd.scrobble.call_args.kwargs["submission"] is True


def test_a_long_track_counts_after_four_minutes(s):
    at(s, 0, "0:03:59", duration="0:20:00")
    assert scrobbled(s) == []
    at(s, 0, "0:04:00", duration="0:20:00")
    assert scrobbled(s) == ["s1"]


def test_each_track_and_each_replay_counts(s):
    at(s, 0, "0:03:00")
    at(s, 1, "0:03:00")
    assert scrobbled(s) == ["s1", "s2"]
    at(s, 1, "0:00:10")   # "previous" restarts the same track
    at(s, 1, "0:02:40")
    assert scrobbled(s) == ["s1", "s2", "s2"]


def test_tracks_other_apps_queued_are_left_alone(s):
    s.player.sonos.now_playing.return_value = {"index": 0, "position": "0:04:00", "duration": "0:05:00",
                                               "title": "Something Else", "artist": "B", "album": "X"}
    s.tick()
    s.player.sonos.now_playing.return_value = None  # nothing playing
    s.tick()
    assert scrobbled(s) == []

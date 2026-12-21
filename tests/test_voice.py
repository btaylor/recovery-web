from types import SimpleNamespace as NS
from unittest.mock import MagicMock

import pytest
from libopensonic.errors import SonicError

from app import create_app
from app.config import Config
from app.sonos import NoRoom
from app.voice import _like

ENV = {"ND_URL": "http://nd:4533", "ND_USER": "u", "ND_PASS": "p", "VOICE_TOKEN": "s3cret"}
AUTH = {"Authorization": "Bearer s3cret"}
HOME = "192.168.1.30"

WHO = NS(id="ar-who", name="The Who")
WHOS_NEXT = NS(id="al-next", name="Who's Next", artist="The Who")
BLUE = NS(id="al-blue", name="Kind of Blue", artist="Miles Davis")
BABA = NS(id="s-baba", title="Baba O'Riley", artist="The Who")
BABA_COVER = NS(id="s-baba2", title="Baba O'Riley", artist="Some Covers Band")


def _search(query, artist_count=20, album_count=20, song_count=20, **_):
    """A small library: Navidrome's search finds anything whose name shares a word with the query."""
    words = set(query.lower().replace("'", " ").split())
    hit = lambda name: words & set(name.lower().replace("'", " ").split())  # noqa: E731
    return NS(artist=[a for a in [WHO] if hit(a.name)][:artist_count] or None,
              album=[a for a in [WHOS_NEXT, BLUE] if hit(a.name)][:album_count] or None,
              song=[s for s in [BABA_COVER, BABA] if hit(s.title)][:song_count] or None)


@pytest.fixture
def ctx():
    app = create_app(Config.from_env(ENV))
    nd = app.extensions["nd"] = MagicMock()
    nd.search3.side_effect = _search
    nd.get_playlists.return_value = [NS(id="pl-dinner", name="Dinner")]
    nd.get_genres.return_value = [NS(value="Jazz", song_count=400), NS(value="Empty", song_count=0)]
    nd.get_top_songs.return_value = [NS(id=f"t{i}", title=f"Hit {i}") for i in range(20)]
    nd.get_random_songs.return_value = [NS(id="j1")]
    player = app.extensions["player"] = MagicMock()
    sonos = app.extensions["sonos"] = MagicMock()
    sonos.zones.return_value = {"Kitchen": object(), "Living Room": object()}
    return app.test_client(), player, sonos, nd


def ask(c, body, addr=HOME, headers=AUTH):
    return c.post("/voice/play", json=body, headers=headers, environ_base={"REMOTE_ADDR": addr})


def test_off_without_a_token():
    app = create_app(Config.from_env({k: v for k, v in ENV.items() if k != "VOICE_TOKEN"}))
    assert ask(app.test_client(), {"query": "the who"}).status_code == 404


def test_needs_the_token(ctx):
    c, player, *_ = ctx
    assert ask(c, {"query": "the who"}, headers={}).status_code == 401
    assert ask(c, {"query": "the who"}, headers={"Authorization": "Bearer nope"}).status_code == 401
    player.play_songs.assert_not_called()


def test_home_network_only_even_with_the_token(ctx):
    c, player, *_ = ctx
    assert ask(c, {"query": "the who"}, addr="8.8.8.8").status_code == 403
    player.play_songs.assert_not_called()


def test_an_artist_plays_their_songs_then_the_mix(ctx):
    c, player, *_ = ctx
    r = ask(c, {"query": "the who", "kind": "artist", "artist": "The Who"})
    assert r.json == {"ok": True, "spoken": "Playing The Who.", "kind": "artist", "name": "The Who",
                      "artist": "The Who", "room": ""}
    songs, label = player.play_songs.call_args.args
    assert label == "The Who" and len(songs) == 20


def test_an_artist_navidrome_has_no_top_songs_for_plays_from_their_albums(ctx):
    c, player, _, nd = ctx
    nd.get_top_songs.return_value = []
    nd.get_artist.return_value = NS(album=[NS(id="al-next")])
    nd.get_album.return_value = NS(song=[NS(id="a"), NS(id="b")])
    ask(c, {"query": "the who"})
    assert sorted(s.id for s in player.play_songs.call_args.args[0]) == ["a", "b"]


def test_an_album_by_its_artist(ctx):
    c, player, *_ = ctx
    r = ask(c, {"query": "who's next by the who", "kind": "album", "album": "Whos Next", "artist": "the who"})
    assert r.json["spoken"] == "Playing Who's Next by The Who."
    player.play_album.assert_called_once_with("al-next")


def test_a_track_is_the_one_by_the_artist_asked_for_then_the_mix(ctx):
    c, player, *_ = ctx
    r = ask(c, {"query": "baba o'riley by the who", "kind": "track", "track": "Baba O'Riley", "artist": "The Who"})
    assert r.json["spoken"] == "Playing Baba O'Riley by The Who."
    player.play_songs.assert_called_once_with([BABA], "Baba O'Riley", follow_on=True)


def test_a_playlist_and_a_genre(ctx):
    c, player, *_ = ctx
    assert ask(c, {"query": "my dinner playlist", "kind": "playlist", "playlist": "dinner"}).json["spoken"] == \
        "Playing your Dinner playlist."
    player.play_playlist.assert_called_once_with("pl-dinner")
    assert ask(c, {"query": "some jazz", "kind": "genre", "genre": "jazz"}).json["spoken"] == "Playing some Jazz."
    player.play_songs.assert_called_with([NS(id="j1")], "Jazz")


@pytest.mark.parametrize("query, played", [
    ("the who", "The Who"),               # no AI: the bare words
    ("The Who.", "The Who"),
    ("some music by the who", "The Who"),
    ("kind of blue", "Kind of Blue"),
    ("the album kind of blue", "Kind of Blue"),
    ("baba o'riley by the who", "Baba O'Riley"),
    ("some jazz", "Jazz"),
])
def test_without_the_ai_the_words_alone_find_it(ctx, query, played):
    c, *_ = ctx
    assert ask(c, {"query": query}).json["name"] == played


def test_when_the_ai_is_wrong_the_words_still_find_it(ctx):
    c, player, *_ = ctx
    r = ask(c, {"query": "kind of blue", "kind": "artist", "artist": "Kind of Blue"})
    assert r.json["kind"] == "album"
    player.play_album.assert_called_once_with("al-blue")


def test_empty_fields_from_the_ai_are_ignored(ctx):
    c, *_ = ctx
    r = ask(c, {"query": "the who", "kind": "track", "track": "None", "artist": None, "album": "n/a"})
    assert r.json["name"] == "The Who"


def test_nothing_close_enough_says_so_and_plays_nothing(ctx):
    c, player, *_ = ctx
    assert ask(c, {"query": "the whom"}).json["name"] == "The Who"  # misheard, but close enough
    player.reset_mock()
    r = ask(c, {"query": "the wombles"})
    assert r.status_code == 200
    assert r.json == {"ok": False, "spoken": "I couldn't find the wombles in your music."}
    player.play_songs.assert_not_called()
    player.play_album.assert_not_called()


def test_plays_in_the_room_it_was_asked_in(ctx):
    c, _, sonos, _ = ctx
    assert ask(c, {"query": "the who", "room": "living room"}).json["room"] == "Living Room"
    sonos.anchor.assert_called_once_with("Living Room")


def test_an_area_with_no_speaker_plays_to_the_current_group(ctx):
    c, _, sonos, _ = ctx
    assert ask(c, {"query": "the who", "room": "Garage"}).json["ok"]
    sonos.anchor.assert_not_called()


def test_trouble_is_said_out_loud(ctx):
    c, player, _, nd = ctx
    player.play_album.side_effect = NoRoom("Choose a room first")
    assert ask(c, {"query": "kind of blue"}).json["spoken"].startswith("There's no speaker")
    nd.search3.side_effect = SonicError("down")
    r = ask(c, {"query": "kind of blue"})
    assert r.status_code == 200 and r.json == {"ok": False, "spoken": "I couldn't reach your music library."}


@pytest.mark.parametrize("a, b", [("The Who", "who"), ("AC/DC", "acdc"), ("Simon & Garfunkel", "simon and garfunkel"),
                                  ("Beyoncé", "beyonce"), ("Who's Next", "whos next")])
def test_names_match_the_way_people_say_them(a, b):
    assert _like(a, b) >= 0.9

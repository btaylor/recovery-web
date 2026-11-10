from types import SimpleNamespace as NS
from unittest.mock import MagicMock

import pytest
from libopensonic.errors import SonicError

from app.shuffle import TasteShuffle

PAGE = 48


def album(prefix, i, artist="ar1"):
    return NS(id=f"{prefix}{i}", name=f"{prefix} {i}", artist="A", artist_id=artist, cover_art=f"c-{prefix}{i}")


def song_on(album_id, artist="ar9"):
    return NS(album_id=album_id, album="Al", artist="B", artist_id=artist, cover_art=f"c-{album_id}")


@pytest.fixture
def nd():
    nd = MagicMock()
    lists = {"recent": [album("t", i) for i in range(30)],
             "frequent": [album("t", i) for i in range(20, 50)],   # overlaps recent: counted once
             "starred": [], "random": [album("r", i) for i in range(PAGE)]}
    nd.get_album_list2.side_effect = lambda kind, **k: lists[kind]
    nd.get_starred2.return_value = NS(song=[song_on("fav1")])
    nd.get_similar_songs2.return_value = [song_on(f"s{i}") for i in range(40)] + [song_on("t1")]
    return nd


@pytest.fixture
def shuffle():
    s = TasteShuffle()
    s._run = lambda fn, *args: fn(*args)  # the similar pool fills straight away in tests
    return s


def kinds(albums):
    return {k: sum(a.id.startswith(k) for a in albums) for k in ("t", "s", "r", "f")}


def test_a_page_is_a_third_taste_a_third_similar_and_the_rest_random(nd, shuffle):
    albums = shuffle.page(nd, seed=1, offset=0, size=PAGE)
    assert len(albums) == PAGE and len({a.id for a in albums}) == PAGE
    k = kinds(albums)
    assert k["t"] + k["f"] == 16 and k["s"] == 16 and k["r"] == 16


def test_taste_includes_albums_holding_a_favourite_song_and_similar_skips_taste(nd, shuffle):
    shuffle.page(nd, seed=1, offset=0, size=PAGE)
    assert "fav1" in {a.id for a in shuffle.taste}
    assert len(shuffle.taste) == 51                   # recent + frequent overlap once, plus the favourite
    assert "t1" not in {a.id for a in shuffle.similar}  # already in taste


def test_pages_of_one_wall_dont_repeat_taste_albums(nd, shuffle):
    first = shuffle.page(nd, seed=7, offset=0, size=PAGE)
    second = shuffle.page(nd, seed=7, offset=PAGE, size=PAGE)
    mine = lambda page: {a.id for a in page if not a.id.startswith("r")}
    assert not mine(first) & mine(second)


def test_with_no_history_it_is_all_random_as_before(nd, shuffle):
    nd.get_album_list2.side_effect = lambda kind, **k: [album("r", i) for i in range(PAGE)] if kind == "random" else []
    nd.get_starred2.return_value = NS(song=[])
    albums = shuffle.page(nd, seed=1, offset=0, size=PAGE)
    assert kinds(albums)["r"] == PAGE
    nd.get_similar_songs2.assert_not_called()


def test_pools_are_reused_until_stale(nd, shuffle):
    shuffle.page(nd, seed=1, offset=0, size=PAGE)
    shuffle.page(nd, seed=2, offset=0, size=PAGE)
    assert nd.get_starred2.call_count == 1


def test_navidrome_trouble_in_a_pool_falls_back_to_random(nd, shuffle):
    nd.get_starred2.side_effect = SonicError("down")
    nd.get_similar_songs2.side_effect = SonicError("no agent")
    albums = shuffle.page(nd, seed=1, offset=0, size=PAGE)
    assert len(albums) == PAGE and kinds(albums)["s"] == 0

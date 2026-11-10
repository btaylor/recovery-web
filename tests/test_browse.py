import re
from types import SimpleNamespace as NS
from unittest.mock import MagicMock

import pytest

from app import create_app
from app.config import Config
from app.routes import PAGE

ENV = {"ND_URL": "http://nd:4533", "ND_USER": "u", "ND_PASS": "p"}


def album(i):
    return NS(id=f"a{i}", name=f"Album {i}", artist="Artist", cover_art=f"c{i}")


@pytest.fixture
def client():
    app = create_app(Config.from_env(ENV))
    nd = app.extensions["nd"] = MagicMock()
    nd.get_genres.return_value = [NS(value="Ambient", album_count=5), NS(value="Jazz", album_count=9),
                                  NS(value="Empty", album_count=0),
                                  NS(value="OneOff", album_count=1), NS(value="Rare", album_count=2)]
    nd.get_album_list2.side_effect = lambda *a, **k: [album(i) for i in range(k["size"])]
    return app.test_client(), nd


def test_index_renders_wall_genres_by_size_and_hides_empty(client):
    c, nd = client
    html = c.get("/").text
    assert html.count('class="tile"') == PAGE
    assert html.index("Jazz") < html.index("Ambient") and "Empty" not in html
    assert "9 albums" in html and "/cover/c0?size=600" in html
    nd.get_album_list2.assert_called_with("random", size=PAGE, offset=0)  # a fresh shuffle each load


def test_one_off_genres_are_hidden_from_rail_and_sheet_with_a_note(client):
    c, nd = client
    html = c.get("/").text
    assert "OneOff" not in html and ">Rare<" not in html          # under MIN_GENRE_ALBUMS
    assert "Ambient" in html and "Jazz" in html
    assert "⌄ 2" in html                                          # only the two listed genres
    assert "2 rarer genres (under 3 albums) not shown." in html   # the empty genre isn't counted
    nd.get_genres.assert_called_once()                            # one call, not one per genre


def test_threshold_is_inclusive_and_note_is_singular(client):
    c, nd = client
    nd.get_genres.return_value = [NS(value="Exactly3", album_count=3), NS(value="Two", album_count=2)]
    html = c.get("/").text
    assert "Exactly3" in html and ">Two<" not in html
    assert "1 rarer genre (under 3 albums) not shown." in html


def test_no_note_when_nothing_is_hidden(client):
    c, nd = client
    nd.get_genres.return_value = [NS(value="Jazz", album_count=9)]
    assert "rarer genre" not in c.get("/").text


def test_rail_is_capped_but_sheet_lists_every_genre_as_plain_links(client):
    from app.routes import RAIL

    c, nd = client
    nd.get_genres.return_value = [NS(value=f"G{i}", album_count=1000 - i) for i in range(RAIL + 50)]
    html = c.get("/").text
    assert html.count('class="chip"') == RAIL + 0  # rail chips ("All" only shows once filtered)
    assert html.count('class="sheet__row"') == RAIL + 50
    assert f"⌄ {RAIL + 50}" in html
    sheet = html[html.index('id="genres"'):html.index("<footer")]
    assert "hx-get" not in sheet  # 700 htmx-enabled rows made the page crawl


def test_genre_sheet_is_alphabetical(client):
    c, nd = client
    nd.get_genres.return_value = [NS(value=v, album_count=n) for v, n in
                                  [("Rock", 50), ("ambient", 40), ("Jazz", 30), ("Blues", 20)]]
    html = c.get("/").text
    sheet = html[html.index('id="genres"'):html.index("<footer")]
    assert re.findall(r'class="sheet__row" href="[^"]*">([^<]*)<', sheet) == ["ambient", "Blues", "Jazz", "Rock"]


def test_full_page_has_infinite_scroll_sentinel_that_keeps_the_walls_shuffle(client):
    c, _ = client
    seed = re.search(rf'hx-get="/albums\?offset={PAGE}&seed=(\d+)"', c.get("/").text).group(1)
    assert f'hx-get="/albums?offset={2 * PAGE}&seed={seed}"' in c.get(f"/albums?offset={PAGE}&seed={seed}").text


def test_last_partial_page_has_no_sentinel(client):
    c, nd = client
    nd.get_album_list2.side_effect = lambda *a, **k: [album(1)]
    assert "sentinel" not in c.get("/albums?offset=48").text


def test_genre_filter_and_paging_keep_the_genre(client):
    c, nd = client
    html = c.get("/albums?genre=Jazz&offset=48").text
    nd.get_album_list2.assert_called_with("byGenre", size=PAGE, offset=48, genre="Jazz")
    assert f"offset={2 * PAGE}&genre=Jazz" in html
    assert "hx-swap-oob" not in html  # only the first page updates the pinned chip


def test_first_page_updates_pinned_genre_chip(client):
    c, _ = client
    assert 'id="current"' in c.get("/albums?genre=Jazz").text


def test_search_uses_search3_and_overrides_genre(client):
    c, nd = client
    nd.search3.return_value = NS(album=[album(1)])
    html = c.get("/albums?q=blue&genre=Jazz").text
    nd.search3.assert_called_with("blue", artist_count=0, song_count=0, album_count=PAGE, album_offset=0)
    assert html.count('class="tile"') == 1 and ">blue<" in html


def test_empty_results_message(client):
    c, nd = client
    nd.search3.return_value = NS(album=None)
    assert "No albums matching" in c.get("/albums?q=zzz").text

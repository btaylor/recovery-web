"""Voice requests from Home Assistant: "play the Who", "put on Kind of Blue", "play some jazz".

Home Assistant hears the sentence and (with an AI Task) splits the request into what kind of thing it is
(artist, album, track, playlist or genre) and its names. Play does the rest: finds the closest match in
the Navidrome library, plays it to the speakers, and answers with a sentence for the assistant to say.
The raw words come along too, so a request the AI got wrong (or no AI at all) still has a fair chance.

/voice is for Home Assistant only: it needs VOICE_TOKEN as a bearer token, and the home network. With no
VOICE_TOKEN set it doesn't exist (404)."""
import hmac
import logging
import random
import re
import unicodedata
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Callable

from flask import Blueprint, abort, current_app, jsonify, request

from .display import client_ip, is_home_network
from .errors import NAVIDROME, SPEAKER
from .sonos import NoRoom

bp = Blueprint("voice", __name__, url_prefix="/voice")
log = logging.getLogger(__name__)

MATCH = 0.75          # how alike a name has to be to count (1.0 = the same once tidied up)
ARTIST_MATCH = 0.7    # the same, for "by <artist>"
SONGS = 50            # how many songs an artist or a genre starts with (the mix carries on after)
ARTIST_ALBUMS = 6     # most albums read to make up an artist's songs when Navidrome has no top songs
KINDS = ("artist", "album", "track", "playlist", "genre")
NOTHING = {"", "none", "null", "unknown", "n/a", "na", "-"}  # what an AI writes for a field it leaves empty

# Words people put in front of what they want: "play *some* jazz", "play *the album* Blue".
FILLER = re.compile(r"^(?:some|a bit of|a little|music by|songs by|something by|anything by|the album|"
                    r"the record|the song|the track|the playlist|my playlist|album|song|track|playlist|my)\s+",
                    re.IGNORECASE)


@bp.before_request
def home_assistant_only():
    token = current_app.extensions["hm_config"].voice_token
    if not token:
        abort(404)
    if not is_home_network(client_ip()):
        abort(403)
    given = request.headers.get("Authorization", "")
    if not hmac.compare_digest(given.encode(), f"Bearer {token}".encode()):
        abort(401)


@dataclass
class Found:
    kind: str
    name: str
    by: str
    play: Callable  # play(player): starts it on the speakers

    @property
    def spoken(self) -> str:
        if self.kind == "genre":
            return f"Playing some {self.name}."
        if self.kind == "playlist":
            return f"Playing your {self.name} playlist."
        return f"Playing {self.name}" + (f" by {self.by}." if self.by and self.kind != "artist" else ".")


@bp.post("/play")
def play():
    """Body (JSON): query (the words as heard), and optionally kind, artist, album, track, playlist, genre
    and room (a Sonos room name, e.g. the voice satellite's area). Always answers 200 with `spoken`, a
    sentence to say, and `ok`; Home Assistant only has to read it out."""
    body = {k: _field(v) for k, v in (request.get_json(silent=True) or {}).items()}
    nd = current_app.extensions["nd"]
    sonos = current_app.extensions["sonos"]
    try:
        found = find(nd, body)
        if found is None:
            what = body.get("query") or next((body[k] for k in KINDS if body.get(k)), "that")
            log.info("Voice: nothing like %r in the library (%s)", what, body)
            return _answer(False, f"I couldn't find {what} in your music.")
        room = _room(sonos, body.get("room", ""))
        if room:
            sonos.anchor(room)  # the room the request came from, as a phone's own room does in the app
        found.play(current_app.extensions["player"])
    except NoRoom:
        return _answer(False, "There's no speaker to play on. Choose a room in Play first.")
    except NAVIDROME:
        log.warning("Voice: Navidrome failed", exc_info=True)
        return _answer(False, "I couldn't reach your music library.")
    except SPEAKER:
        log.warning("Voice: the speakers failed", exc_info=True)
        return _answer(False, "I couldn't reach the speakers.")
    log.info("Voice: %s -> %s %r by %r in %r", body, found.kind, found.name, found.by, room)
    return _answer(True, found.spoken, kind=found.kind, name=found.name, artist=found.by, room=room or "")


def _answer(ok, spoken, **more):
    return jsonify(ok=ok, spoken=spoken, **more)


def _field(v) -> str:
    v = v.strip() if isinstance(v, str) else ""
    return "" if v.lower() in NOTHING else v


def _room(sonos, name: str) -> str | None:
    return next((z for z in sonos.zones() if name and _norm(z) == _norm(name)), None)


# --- Finding things ---

def find(nd, body: dict) -> Found | None:
    """What the request is for: the AI's reading first, then guesses from the words themselves."""
    kind, artist = body.get("kind", ""), body.get("artist", "")
    tries = []
    if kind == "track" and body.get("track"):
        tries.append(lambda: find_track(nd, body["track"], artist))
    elif kind == "album" and body.get("album"):
        tries.append(lambda: find_album(nd, body["album"], artist))
    elif kind == "playlist" and body.get("playlist"):
        tries.append(lambda: find_playlist(nd, body["playlist"]))
    elif kind == "genre" and body.get("genre"):
        tries.append(lambda: find_genre(nd, body["genre"]))
    elif kind == "artist" and artist:
        tries.append(lambda: find_artist(nd, artist))
    tries += guesses(nd, body.get("query", ""))
    for attempt in tries:
        found = attempt()
        if found:
            return found
    return None


def guesses(nd, query: str) -> list[Callable]:
    """Ways to read the bare words, most specific first: "<title> by <artist>", then the whole thing as an
    artist, an album, a playlist, a genre and a track."""
    q = query.strip().rstrip(".!?")
    while (m := FILLER.match(q)):
        q = q[m.end():]
    if not q:
        return []
    tries = []
    if (m := re.match(r"(.+?)\s+by\s+(.+)$", q, re.IGNORECASE)):
        title, by = m.groups()
        tries += [lambda: find_track(nd, title, by), lambda: find_album(nd, title, by)]
    return tries + [lambda: find_artist(nd, q), lambda: find_album(nd, q), lambda: find_playlist(nd, q),
                    lambda: find_genre(nd, q), lambda: find_track(nd, q)]


def find_artist(nd, name: str) -> Found | None:
    a = _best(nd.search3(name, artist_count=10, album_count=0, song_count=0).artist, name, lambda a: a.name)
    if not a:
        return None
    return Found("artist", a.name, a.name, lambda p: p.play_songs(artist_songs(nd, a), a.name))


def find_album(nd, name: str, by: str = "") -> Found | None:
    hits = nd.search3(name, artist_count=0, album_count=20, song_count=0).album
    a = _best(hits, name, lambda a: a.name, by, lambda a: a.artist)
    if not a:
        return None
    return Found("album", a.name, a.artist or "", lambda p: p.play_album(a.id))


def find_track(nd, name: str, by: str = "") -> Found | None:
    hits = nd.search3(name, artist_count=0, album_count=0, song_count=30).song
    s = _best(hits, name, lambda s: s.title, by, lambda s: s.artist)
    if not s:
        return None
    # The one track, then the mix carries on from it, whatever the album screen's setting is.
    return Found("track", s.title, s.artist or "", lambda p: p.play_songs([s], s.title, follow_on=True))


def find_playlist(nd, name: str) -> Found | None:
    pl = _best(nd.get_playlists(), name, lambda p: p.name)
    if not pl:
        return None
    return Found("playlist", pl.name, "", lambda p: p.play_playlist(pl.id))


def find_genre(nd, name: str) -> Found | None:
    g = _best([g for g in nd.get_genres() if g.song_count], name, lambda g: g.value)
    if not g:
        return None
    return Found("genre", g.value, "",
                 lambda p: p.play_songs(nd.get_random_songs(SONGS, genre=g.value) or [], g.value))


def artist_songs(nd, artist) -> list:
    """Some of an artist's songs, shuffled: their top songs where Navidrome knows them (from Last.fm),
    otherwise songs from a few of their albums."""
    try:
        songs = list(nd.get_top_songs(artist.name, SONGS) or [])
    except NAVIDROME:
        songs = []
    if len(songs) < 10:
        albums = list(nd.get_artist(artist.id).album or [])
        random.shuffle(albums)
        songs = []
        for a in albums[:ARTIST_ALBUMS]:
            songs += nd.get_album(a.id).song or []
            if len(songs) >= SONGS:
                break
    random.shuffle(songs)
    return songs[:SONGS]


def _best(items, name, key, by="", by_key=None):
    """The item whose name is most like `name`, if any is close enough. With `by` (an artist), only items
    by someone like that artist count. Ties go to the earlier item: Navidrome's own ranking."""
    items = list(items or [])
    if by and by_key:
        items = [i for i in items if _like(by_key(i) or "", by) >= ARTIST_MATCH]
    scored = [(_like(key(i) or "", name), -n, i) for n, i in enumerate(items)]
    if not scored:
        return None
    score, _, item = max(scored, key=lambda t: t[:2])
    return item if score >= MATCH else None


def _norm(s: str) -> str:
    """For comparing names: lower case, no accents or punctuation, "&" as "and", no leading "the"."""
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().lower().replace("&", " and ")
    words = re.sub(r"[^a-z0-9]+", " ", s).split()
    return " ".join(words[1:] if words[:1] == ["the"] and len(words) > 1 else words)


def _like(a: str, b: str) -> float:
    a, b = _norm(a), _norm(b)
    if a == b:
        return 1.0
    # "AC/DC" heard as "acdc": compare without the spaces too.
    return max(SequenceMatcher(None, a, b).ratio(), SequenceMatcher(None, a.replace(" ", ""), b.replace(" ", "")).ratio())

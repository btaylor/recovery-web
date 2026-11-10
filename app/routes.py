import random
from urllib.parse import quote, unquote

import requests
from flask import Blueprint, Response, abort, current_app, jsonify, make_response, render_template, request
from libopensonic.errors import AuthError, CredentialError, SonicError

from . import navidrome
from .errors import NAVIDROME, SPEAKER
from .sonos import NoRoom
from .version import __version__

bp = Blueprint("main", __name__)

ROOM_COOKIE = "room"  # this browser's own speaker, so each device keeps its own default
ROOM_COOKIE_AGE = 60 * 60 * 24 * 365

PAGE = 48  # a multiple of both wall widths (3 phone, 8 desktop) so rows stay full
RAIL = 15  # genres shown as chips; the rest are in the "all genres" sheet
MIN_GENRE_ALBUMS = 3  # genres with fewer albums (one-off tags) are left out of the rail and sheet


def _nd():
    return current_app.extensions["nd"]


def _fetch(get, item_id):
    """Look up an album/playlist: 404 if Navidrome doesn't have it, but let a bad login through."""
    try:
        return get(item_id)
    except (AuthError, CredentialError):
        raise
    except SonicError:
        abort(404)


def _poll(fn, default=None):
    """For the pollers: they must never fail, or htmx stops updating them. Trouble shows as idle."""
    try:
        return fn()
    except (*SPEAKER, *NAVIDROME):
        return default


def _genres():
    """(genres worth listing, biggest first; how many rare ones were left out).
    getGenres already carries each genre's album count, so this is one call, not one per genre."""
    every = [g for g in _nd().get_genres() if g.album_count]
    shown = sorted((g for g in every if g.album_count >= MIN_GENRE_ALBUMS), key=lambda g: -g.album_count)
    return shown, len(every) - len(shown)


def _albums(genre: str, q: str, offset: int, seed: int):
    if q:
        return _nd().search3(q, artist_count=0, song_count=0, album_count=PAGE, album_offset=offset).album or []
    if genre:
        return _nd().get_album_list2("byGenre", size=PAGE, offset=offset, genre=genre)
    # The "All" wall is a fresh shuffle each load, leaning toward your taste (see shuffle.py). Its random
    # third is a new draw per page (the API doesn't define paging for `random`), so it can occasionally
    # repeat an album from an earlier page.
    return current_app.extensions["shuffle"].page(_nd(), seed, offset, PAGE)


@bp.get("/")
def index():
    genre, q = request.args.get("genre", ""), request.args.get("q", "")
    genres, hidden = _genres()
    chrome = {"genres": genres, "hidden": hidden, "rail": RAIL, "min_albums": MIN_GENRE_ALBUMS}
    if request.args.get("lists"):
        return render_template("index.html", **chrome, q="", genre="", current="Lists",
                               playlists=_nd().get_playlists(), albums=[], next=None)
    return render_template("index.html", **chrome, q=q, genre=genre,
                           current=q or genre or "All", **_page(genre, q, 0, _new_seed()))


@bp.get("/playlists")
def playlists():
    return render_template("_wall.html", oob=True, current="Lists", playlists=_nd().get_playlists(),
                           albums=[], next=None)


@bp.app_template_filter("mmss")
def mmss(seconds):
    return f"{(seconds or 0) // 60}:{(seconds or 0) % 60:02d}"


def _device_room() -> str:
    return unquote(request.cookies.get(ROOM_COOKIE, ""))


def _detail(kind, item, songs, sub, meta):
    sonos = current_app.extensions["sonos"]
    rooms, saved = sorted(sonos.zones()), sonos.group_names
    # This device's own speaker first; the shared playback group only if this device never picked one.
    room = next((r for r in (_device_room(), saved[0] if saved else "") if r in rooms), "")
    return render_template(
        "_detail.html", kind=kind, item=item, songs=songs, sub=sub, meta=meta, rooms=rooms,
        room=room, follow_on=current_app.extensions["player"].follow_on_default,
    )


@bp.get("/album/<album_id>")
def album(album_id):
    a = _fetch(_nd().get_album, album_id)
    meta = " · ".join(str(x) for x in (a.year, a.genre, f"{a.song_count} tracks", f"{round(a.duration / 60)} min") if x)
    return _detail("album", a, a.song or [], a.artist, meta)


@bp.get("/playlist/<playlist_id>")
def playlist(playlist_id):
    p = _fetch(_nd().get_playlist, playlist_id)
    return _detail("playlist", p, p.entry or [], "Playlist", f"{p.song_count} tracks · {round((p.duration or 0) / 60)} min")


@bp.post("/play/<kind>/<item_id>")
def play(kind, item_id):
    player = current_app.extensions["player"]
    sonos = current_app.extensions["sonos"]
    start = request.args.get("start", 0, type=int)
    if _device_room() in sonos.zones():
        sonos.anchor(_device_room())  # play to the speaker this device chose
    try:
        {"album": player.play_album, "playlist": player.play_playlist}[kind](item_id, start)
    except KeyError:
        abort(404)
    except NoRoom as e:
        return str(e), 409, {"Content-Type": "text/plain; charset=utf-8"}  # shown as a toast
    return _refresh()  # the mini bar picks up the new track straight away


def _refresh():
    """Answer an action; every poller listens for this and updates straight away."""
    return "", 204, {"HX-Trigger": "refresh"}


@bp.post("/group")
def group():
    room = request.form.get("room", "")
    if room not in current_app.extensions["sonos"].zones():
        abort(404)
    current_app.extensions["sonos"].set_group([room])
    resp = make_response(_refresh())
    resp.set_cookie(ROOM_COOKIE, quote(room), max_age=ROOM_COOKIE_AGE, samesite="Lax", httponly=True)
    return resp


@bp.post("/group/toggle")
def group_toggle():
    """Join / leave a room. The first room anchors the group and can't be unchecked."""
    sonos = current_app.extensions["sonos"]
    room = request.form.get("room", "")
    names = sonos.group_names
    if room not in sonos.zones() or (names and room == names[0]):
        abort(404)
    sonos.set_group([n for n in names if n != room] if room in names else names + [room])
    return render_template("_mixer.html", m=sonos.mixer())


@bp.get("/mixer")
def mixer():
    return render_template("_mixer.html", m=current_app.extensions["sonos"].mixer())


@bp.post("/volume")
def master_volume():
    """Master: absolute `v`, or relative `delta` (keyboard). Sonos scales the rooms proportionally."""
    group = current_app.extensions["sonos"].coordinator().group
    if "delta" in request.args:
        group.set_relative_volume(request.args.get("delta", type=int))
    else:
        group.volume = max(0, min(100, request.form.get("v", type=int)))
    return render_template("_mixer.html", m=current_app.extensions["sonos"].mixer())


@bp.post("/volume/<room>")
def room_volume(room):
    zones = current_app.extensions["sonos"].zones()
    if room not in zones:
        abort(404)
    zones[room].volume = max(0, min(100, request.form.get("v", type=int)))
    return "", 204


@bp.get("/player")
def player_bar():
    player, sonos = current_app.extensions["player"], current_app.extensions["sonos"]
    return render_template("_player.html", st=_poll(player.status), room=_poll(sonos.label, ""))


@bp.get("/now")
def now():
    return render_template("_now.html")


@bp.get("/now/top")
def now_top():
    return render_template("_np_top.html", st=_poll(current_app.extensions["player"].status))


@bp.get("/speakers")
def speakers():
    return render_template("_speakers.html", m=current_app.extensions["sonos"].mixer())


@bp.post("/transport/<action>")
def transport(action):
    if action not in ("toggle", "next", "prev"):
        abort(404)
    current_app.extensions["sonos"].transport(action)
    return _refresh()


@bp.post("/star")
def star():
    current_app.extensions["player"].star_current()
    return _refresh()


@bp.post("/now/follow-on")
def now_follow_on():
    """The "After this album" switch: changes the mix for the queue that is playing now."""
    player = current_app.extensions["player"]
    player.set_follow_on(not player.follow_on)
    return _refresh()


@bp.app_template_filter("clock")
def clock(hms):
    h, m, sec = (int(x) for x in hms.split(":"))
    return f"{h}:{m:02d}:{sec:02d}" if h else f"{m}:{sec:02d}"


@bp.post("/follow-on")
def follow_on():
    """Flip what the *next* play does after the album/playlist ends (never touches the current queue)."""
    player = current_app.extensions["player"]
    player.follow_on_default = not player.follow_on_default
    return render_template("_follow.html", kind=request.args.get("kind", "album"), follow_on=player.follow_on_default)


@bp.get("/albums")
def albums():
    """Wall fragment: first page swaps the wall (and the pinned genre chip); later pages append."""
    genre, q = request.args.get("genre", ""), request.args.get("q", "")
    offset = request.args.get("offset", 0, type=int)
    seed = request.args.get("seed", type=int) or _new_seed()  # later pages keep the wall's own shuffle
    return render_template("_wall.html", oob=offset == 0, current=q or genre or "All",
                           genre=genre, q=q, **_page(genre, q, offset, seed))


def _new_seed() -> int:
    return random.randrange(1, 1 << 30)


def _page(genre, q, offset, seed):
    albums = _albums(genre, q, offset, seed)
    return {"albums": albums, "next": offset + PAGE if len(albums) == PAGE else None, "seed": seed}


@bp.get("/healthz")
def healthz():
    return {"status": "ok", "version": __version__}


# Installable web app ("Add to Home Screen" on iOS/iPadOS, "Add to Dock" in Safari on macOS 14+).
# `display: standalone` is what makes iOS treat it as an app instead of a bookmark.
MANIFEST = {
    "id": "/",
    "name": "Play",
    "short_name": "Play",
    "description": "Play your Navidrome library on the Sonos speakers at home.",
    "start_url": "/",
    "scope": "/",
    "display": "standalone",
    "background_color": "#0b0b0d",
    "theme_color": "#0b0b0d",
    "icons": [
        {"src": "/static/icons/icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any"},
        {"src": "/static/icons/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any"},
        {"src": "/static/icons/icon-maskable-512.png", "sizes": "512x512", "type": "image/png", "purpose": "maskable"},
    ],
}


@bp.get("/manifest.webmanifest")
def manifest():
    resp = jsonify(MANIFEST)
    resp.mimetype = "application/manifest+json"
    return resp


@bp.get("/sw.js")
def service_worker():
    # Served from the root so its scope covers the whole app. no-cache: browsers re-check it, so updates land.
    resp = current_app.send_static_file("js/sw.js")
    resp.headers["Cache-Control"] = "no-cache"
    return resp


@bp.get("/cover/<cover_id>")
def cover(cover_id):
    try:
        r = navidrome.cover_art(
            current_app.extensions["hm_config"], cover_id, request.args.get("size", type=int)
        )
    except requests.RequestException:
        abort(502)  # Navidrome unreachable: the <img> just doesn't load
    if not r.ok or not r.headers.get("Content-Type", "").startswith("image/"):
        abort(404)
    # Covers rarely change; let the browser cache the wall.
    return Response(
        r.content,
        content_type=r.headers["Content-Type"],
        headers={"Cache-Control": "public, max-age=86400"},
    )

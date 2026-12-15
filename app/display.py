"""An always-on display for the house: what's playing, as full-screen album art. Tapping it zooms out to a
wall of covers (the same taste-leaning shuffle as the main app) to pick the next album from.

It needs no login, so it is for the home network only: every /display request from outside it gets a
403, even one that got past the login proxy. Everything the page uses lives under /display (its cover
art included, and no shared CSS or scripts), so one proxy rule can let the whole display through on the
home network."""
import ipaddress
import random

from flask import Blueprint, abort, current_app, jsonify, render_template, request

from . import routes
from .errors import NAVIDROME, SPEAKER
from .sonos import NoRoom

bp = Blueprint("display", __name__, url_prefix="/display")

# Speaker transport states, as the display shows them.
SHOWN = {"PLAYING": "playing", "TRANSITIONING": "playing", "PAUSED_PLAYBACK": "paused"}


def client_ip() -> str:
    """The address a request really came from. Through a reverse proxy, that's the last address in
    X-Forwarded-For: the proxy adds it, while anything earlier in the header came from the client and
    can't be trusted. With no proxy, it's the connection's own address."""
    forwarded = request.headers.get("X-Forwarded-For", "")
    return forwarded.split(",")[-1].strip() if forwarded else request.remote_addr or ""


def is_home_network(addr: str) -> bool:
    try:
        ip = ipaddress.ip_address(addr)
    except ValueError:
        return False
    ip = getattr(ip, "ipv4_mapped", None) or ip  # "::ffff:192.168.1.5" is an IPv4 client
    return any(ip in net for net in HOME_NETWORKS)


# Spelled out rather than ipaddress's is_private, which also counts reserved and documentation ranges.
# Tailscale's 100.64.0.0/10 is deliberately not here: it reaches in from outside the house.
HOME_NETWORKS = [ipaddress.ip_network(n) for n in (
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.0/8",  # IPv4 private ranges, this machine
    "fc00::/7", "fe80::/10", "::1/128",                              # IPv6 unique local, link-local, this machine
)]


@bp.before_request
def home_network_only():
    if not is_home_network(client_ip()):
        abort(403)


@bp.get("")
def display():
    return render_template("display.html")


@bp.get("/now")
def now():
    """What the display shows. Never fails: trouble with the speakers or Navidrome reads as idle."""
    try:
        st = current_app.extensions["player"].status()
    except (*SPEAKER, *NAVIDROME):
        st = None
    state = SHOWN.get(st["state"], "idle") if st else "idle"
    if state == "idle" or not st.get("cover"):
        return jsonify(state="idle", cover=None)
    # Navidrome gives every song its own cover id, even when the whole album shares one picture: the album
    # tells the display when the art has really changed, so it doesn't crossfade to the same cover.
    album_id = getattr(st.get("song"), "album_id", None)
    return jsonify(state=state, cover=st["cover"], album_id=album_id, title=st["title"], artist=st["artist"],
                   album=st["album"], starred=bool(st.get("starred")))


@bp.get("/albums")
def albums():
    """A page of the wall: the main app's "All" shuffle. Later pages pass back the seed to keep its order."""
    offset = request.args.get("offset", 0, type=int)
    seed = request.args.get("seed", type=int) or random.randrange(1, 1 << 30)
    page = current_app.extensions["shuffle"].page(current_app.extensions["nd"], seed, offset, routes.PAGE)
    return jsonify(
        albums=[{"id": a.id, "name": a.name, "artist": a.artist, "cover": a.cover_art} for a in page],
        next=offset + routes.PAGE if len(page) == routes.PAGE else None,
        seed=seed,
    )


def _from_the_display_only():
    """Actions only the display's own script can call: it sends a custom header, which a page on another
    site can't send here without a CORS preflight this app never answers. Without it, any web page open
    on a home device could start music on the speakers."""
    if request.headers.get("X-Display") != "1":
        abort(403)


@bp.post("/play/<album_id>")
def play(album_id):
    """Play an album to the house's current group, as the main app does for a device with no room of its own."""
    _from_the_display_only()
    try:
        current_app.extensions["player"].play_album(album_id)
    except NoRoom as e:
        return str(e), 409, {"Content-Type": "text/plain; charset=utf-8"}
    return "", 204


@bp.post("/track/<direction>")
def track(direction):
    """Next / previous track (a swipe on the art), as the main app's → and ← keys do."""
    _from_the_display_only()
    if direction not in ("next", "prev"):
        abort(404)
    current_app.extensions["sonos"].transport(direction)
    return "", 204


@bp.post("/playpause")
def playpause():
    """Pause if playing, play otherwise (the button in the middle of the track details)."""
    _from_the_display_only()
    current_app.extensions["sonos"].transport("toggle")
    return "", 204


@bp.post("/star")
def star():
    """Favourite / unfavourite what's playing. 404 if it isn't a song in the library (e.g. the radio)."""
    _from_the_display_only()
    starred = current_app.extensions["player"].star_current()
    if starred is None:
        abort(404)
    return jsonify(starred=starred)


bp.add_url_rule("/cover/<cover_id>", "cover", routes.cover)  # the main cover proxy, under /display

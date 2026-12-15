"""An always-on display for the house: what's playing, as full-screen album art. It needs no login, so it
is for the home network only: every /display request from outside it gets a 403, even one that got past
the login proxy. Everything the page uses lives under /display (its cover art included, and no shared
CSS or scripts), so one proxy rule can let the whole display through on the home network."""
import ipaddress

from flask import Blueprint, abort, current_app, jsonify, render_template, request

from . import routes
from .errors import NAVIDROME, SPEAKER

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
    return jsonify(state=state, cover=st["cover"], title=st["title"], artist=st["artist"], album=st["album"])


bp.add_url_rule("/cover/<cover_id>", "cover", routes.cover)  # the main cover proxy, under /display

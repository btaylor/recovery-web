"""Sonos control. SoCo already does transport (play/pause/next/previous/seek) and
volume (`speaker.volume`, and `coordinator.group.volume` for a proportional master),
so use those directly. This adds only what the app needs on top: the persisted
playback group and loading songs into the queue."""
import json
import logging
import threading
import time
from datetime import timedelta
from pathlib import Path

import requests
import soco
from soco import config as soco_config
from soco.exceptions import SoCoException
from soco.data_structures import DidlMusicTrack, DidlResource
from zeroconf import IPVersion, ServiceBrowser, Zeroconf

# SoCo waits 20s by default; with pollers hitting speakers every 2-3s, one vanished
# speaker would stall the whole UI. Speakers on a LAN answer in milliseconds.
soco_config.REQUEST_TIMEOUT = 5

REDISCOVER_AFTER = 10  # seconds to wait before searching again when no speaker was found

SONOS_SERVICE = "_sonos._tcp.local."
MDNS_WAIT = 3.0    # seconds to wait for the first speaker to answer the mDNS browse
MDNS_GRACE = 0.5   # then this long for the others, so there are spares if the first is unreachable
MDNS_RESOLVE_MS = 1500

log = logging.getLogger(__name__)


def mdns_addresses() -> list[str]:
    """IPv4 addresses of the speakers advertising `_sonos._tcp` over mDNS, first to answer first.

    mDNS works across VLANs when the router forwards it (SSDP doesn't). python-zeroconf binds
    UDP 5353 with SO_REUSEADDR/SO_REUSEPORT, so it shares the port with Home Assistant, Avahi and
    other mDNS software on a host-networked container."""
    names: list[str] = []
    first = threading.Event()

    def seen(zeroconf, service_type, name, state_change):
        if name not in names:
            names.append(name)
        first.set()

    zc = Zeroconf(ip_version=IPVersion.V4Only)
    try:
        browser = ServiceBrowser(zc, SONOS_SERVICE, handlers=[seen])
        if first.wait(MDNS_WAIT):
            time.sleep(MDNS_GRACE)
        browser.cancel()
        addresses = []
        for name in list(names):
            info = zc.get_service_info(SONOS_SERVICE, name, timeout=MDNS_RESOLVE_MS)
            for ip in info.parsed_addresses(IPVersion.V4Only) if info else []:
                if ip not in addresses:
                    addresses.append(ip)
        return addresses
    finally:
        zc.close()


def _mdns_speakers() -> list[soco.SoCo]:
    try:
        return [soco.SoCo(ip) for ip in mdns_addresses()]
    except OSError:  # e.g. no multicast-capable interface
        log.warning("Sonos: mDNS browse failed", exc_info=True)
        return []


def _ssdp_speakers() -> list[soco.SoCo]:
    found = soco.discovery.any_soco()
    return [found] if found is not None else []


class _Steps:
    """Seconds spent in each named step, for the play timing log."""

    def __init__(self):
        self._t = time.monotonic()
        self._parts = []

    def done(self, name: str) -> None:
        now = time.monotonic()
        self._parts.append(f"{name} {now - self._t:.2f}s")
        self._t = now

    def __str__(self) -> str:
        return ", ".join(self._parts) or "no steps finished"


class NoRoom(RuntimeError):
    """No online speaker in the playback group."""


class Sonos:
    def __init__(self, state_dir: str):
        self._state = Path(state_dir) / "sonos.json"
        self._any = None     # the speaker we ask for the household's rooms
        self._spares = []    # other speakers to ask if it stops answering, before searching again
        self._next_search = 0.0
        self._found_none = False  # so "no speakers" is logged once, not every REDISCOVER_AFTER
        self._search = threading.Lock()
        self._names = None  # the group in memory; the file only exists to survive restarts

    def zones(self) -> dict[str, soco.SoCo]:
        """Online speakers by room name. Offline ones are simply absent.

        Visible zones only, so bonded speakers (a Sub, surrounds, a stereo pair's second
        speaker) aren't rooms. No addresses are configured: the speaker that answered last is
        asked first, then the others it listed, and only then is the network searched again."""
        speaker = self._any
        if speaker is not None:
            zones = self._ask(speaker)
            if zones is not None:
                return zones
        with self._search:  # one search at a time; the other request threads wait for its result
            if self._any is not None and self._any is not speaker:
                zones = self._ask(self._any)  # another thread found one while we waited
                if zones is not None:
                    return zones
            self._any = None
            return self._find()

    def _ask(self, speaker) -> dict[str, soco.SoCo] | None:
        try:
            zones = {z.player_name: z for z in speaker.visible_zones}
        except (requests.RequestException, SoCoException):
            log.info("Sonos: %s didn't answer", getattr(speaker, "ip_address", speaker))
            return None
        self._any = speaker
        self._spares = [z for z in zones.values() if z is not speaker]
        return zones

    def _find(self) -> dict[str, soco.SoCo]:
        spares, self._spares = self._spares, []
        for speaker in spares:
            zones = self._ask(speaker)
            if zones is not None:
                return zones
        if time.monotonic() < self._next_search:
            return {}
        for method, search in (("mDNS", _mdns_speakers), ("SSDP", _ssdp_speakers)):
            for speaker in search():
                zones = self._ask(speaker)
                if zones is not None:
                    self._found_none = False
                    log.warning("Sonos: found %d rooms by %s, asking %s",
                                len(zones), method, getattr(speaker, "ip_address", speaker))
                    return zones
        self._next_search = time.monotonic() + REDISCOVER_AFTER
        if not self._found_none:
            self._found_none = True
            log.warning("Sonos: no speakers found by mDNS or SSDP; trying again every %ds",
                        REDISCOVER_AFTER)
        return {}

    @property
    def group_names(self) -> list[str]:
        if self._names is not None:
            return self._names
        try:
            return json.loads(self._state.read_text())["group"]
        except (OSError, ValueError, KeyError):
            return []

    def _save(self, names: list[str]) -> None:
        self._names = list(names)
        try:
            self._state.parent.mkdir(parents=True, exist_ok=True)
            self._state.write_text(json.dumps({"group": names}))
        except OSError as e:
            # Still works, it just won't survive a restart. Usually a volume owned by another user.
            log.warning("Can't save the playback group to %s (%s). It will be forgotten when the "
                        "app restarts; check the permissions of STATE_DIR.", self._state, e)

    def set_group(self, names: list[str]) -> soco.SoCo | None:
        """Make `names` the playback group (first online one coordinates) and persist it.
        Names that are offline are kept in the saved group but skipped for now."""
        self._save(names)
        zones = self.zones()
        members = [zones[n] for n in names if n in zones]
        if not members:
            return None
        coord, rest = members[0], members[1:]
        if not coord.is_coordinator:
            coord.unjoin()
        for z in rest:
            z.join(coord)
        for z in zones.values():
            if z not in members and z in coord.group.members:
                z.unjoin()
        return coord

    def anchor(self, room: str) -> None:
        """Make `room` the group's anchor (what plays and the mini bar follow), keeping the rest of the group."""
        names = [room] + [n for n in self.group_names if n != room]
        if names != self.group_names:
            self.set_group(names)

    def coordinator(self) -> soco.SoCo | None:
        """The coordinator of the saved group, as it is right now. Read-only, cheap enough to poll."""
        zones = self.zones()
        online = [zones[n] for n in self.group_names if n in zones]
        return online[0].group.coordinator if online else None

    def mixer(self) -> dict:
        """Everything the speaker mixer shows: master, grouped rooms with volumes, other rooms."""
        zones = self.zones()
        names = [n for n in self.group_names if n in zones]
        coord = self.coordinator()
        return {
            "master": coord.group.volume if coord else 0,
            "grouped": [(n, zones[n].volume) for n in names],
            "others": [n for n in sorted(zones) if n not in names],
        }

    def label(self) -> str:
        """Short room label for the mini bar: "Kitchen", "Kitchen +2"."""
        zones = self.zones()
        names = [n for n in self.group_names if n in zones]
        return "" if not names else names[0] + (f" +{len(names) - 1}" if len(names) > 1 else "")

    def transport(self, action: str) -> None:
        coord = self.coordinator()
        if coord is None:
            return
        try:
            if action == "toggle":
                playing = coord.get_current_transport_info()["current_transport_state"] == "PLAYING"
                (coord.pause if playing else coord.play)()
            elif action == "next":
                coord.next()
            elif action == "prev":
                coord.previous()
        except SoCoException:  # e.g. next at the end of the queue
            pass

    def play_songs(self, urls_and_songs, start: int = 0) -> None:
        """Replace the queue with (stream_url, song) pairs and play from index `start`."""
        steps = _Steps()
        try:
            coord = self.set_group(self.group_names)  # re-assert the group before starting
            steps.done("group")
            if coord is None:
                raise NoRoom("Choose a room first")
            coord.clear_queue()
            coord.play_mode = "NORMAL"  # albums play in order, whatever the speaker was left on
            steps.done("clear")
            coord.add_multiple_to_queue([_didl(url, s) for url, s in urls_and_songs])
            steps.done("queue")
            coord.play_from_queue(start)
            steps.done("start")
        finally:
            # Logged even when a step fails, so the last line names the step that did not finish.
            log.warning("Play timing (%d tracks): %s", len(urls_and_songs), steps)

    def append_songs(self, urls_and_songs) -> None:
        self.coordinator().add_multiple_to_queue([_didl(url, s) for url, s in urls_and_songs])

    def truncate_queue(self, keep: int) -> None:
        """Drop everything after the first `keep` queue items (playback continues)."""
        coord = self.coordinator()
        extra = coord.queue_size - keep
        if extra > 0:
            coord.avTransport.RemoveTrackRangeFromQueue(
                [("InstanceID", 0), ("UpdateID", 0), ("StartingIndex", keep + 1), ("NumberOfTracks", extra)]
            )

    def now_playing(self) -> dict | None:
        coord = self.coordinator()
        if coord is None:
            return None
        t = coord.get_current_track_info()
        return {
            "title": t["title"], "artist": t["artist"], "album": t["album"],
            "position": t["position"], "duration": t["duration"],
            "index": int(t["playlist_position"]) - 1,
            "state": coord.get_current_transport_info()["current_transport_state"],
        }


def _didl(url: str, song) -> DidlMusicTrack:
    mime = song.content_type or "audio/mpeg"
    return DidlMusicTrack(
        title=song.title, parent_id="-1", item_id="-1",
        creator=song.artist or "", album=song.album or "",
        resources=[DidlResource(
            uri=url, protocol_info=f"http-get:*:{mime}:*",
            duration=str(timedelta(seconds=song.duration or 0)),
        )],
    )

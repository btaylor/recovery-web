"""Tell Navidrome what played, so its play counts and "recently played" reflect the speakers. Sonos fetches
each file itself and never reports a play, so a background watcher polls the speakers (whether or not any
browser is open) and scrobbles each track Play queued once it has played for half its length or 4 minutes,
whichever comes first: the usual scrobbling rule. Tracks queued by other apps are left to those apps."""
import logging
import threading
import time

from .player import _seconds

TICK = 15        # seconds between looks at the speakers
MAX_WAIT = 240   # a long track counts after 4 minutes
REWIND = 5       # the position going back further than this is the track starting again

log = logging.getLogger(__name__)


class Scrobbler:
    def __init__(self, player):
        self.player = player
        self._key = None    # (index in the queue, song id) of the track being watched
        self._pos = 0       # its position at the last look
        self._done = False  # this play of it has been scrobbled

    def start(self) -> None:
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self) -> None:
        while True:
            try:
                self.tick()
            except Exception:  # speakers or Navidrome away: try again next time
                log.debug("Scrobble check failed", exc_info=True)
            time.sleep(TICK)

    def tick(self) -> None:
        np = self.player.sonos.now_playing()
        song = np and self.player.queued_song(np)
        if not song:
            self._key = None
            return
        pos, dur = _seconds(np["position"]), _seconds(np["duration"])
        key = (np["index"], song.id)
        if key != self._key or pos + REWIND < self._pos:  # a new track, or this one again
            self._key, self._done = key, False
        self._pos = pos
        if not self._done and dur and pos >= min(dur // 2, MAX_WAIT):
            self.player.nd.scrobble(song.id, submission=True, listen_time=int(time.time()) - pos)
            self._done = True

"""The "All" wall: a shuffle that leans toward your taste. Each page is about a third albums you've played
or favourited, a third albums by artists similar to those, and a third pure random so new things still
turn up. With no history or favourites yet it is all random, as before.

The two taste pools are built from Navidrome and kept for a while. Similar artists take one lookup per
seed artist (Navidrome asks Last.fm and the like), so that pool is filled in the background and the
first wall after a restart may be taste and random only."""
import logging
import random
import threading
import time
from types import SimpleNamespace as NS

from .errors import NAVIDROME

FRESH = 30 * 60   # seconds before the pools are rebuilt (new plays and favourites show up)
LIST = 100        # albums asked for from each of Navidrome's lists
SEEDS = 8         # artists the similar pool is built from, drawn from the taste pool each rebuild
PER_SEED = 30     # similar songs asked for per seed artist

log = logging.getLogger(__name__)


def _in_background(fn, *args):
    threading.Thread(target=fn, args=args, daemon=True).start()


def _album_of(song):
    """A wall tile for the album a song is on, without asking Navidrome for the album itself."""
    return NS(id=song.album_id, name=song.album, artist=song.artist, artist_id=song.artist_id,
              cover_art=song.cover_art)


def _unique(albums, skip=()):
    seen, out = set(skip), []
    for a in albums:
        if a.id and a.id not in seen:
            seen.add(a.id)
            out.append(a)
    return out


class TasteShuffle:
    def __init__(self):
        self.taste, self.similar = [], []
        self._built = 0           # when the pools were last rebuilt (time.monotonic)
        self._lock = threading.Lock()
        self._run = _in_background  # tests run this inline

    def page(self, nd, seed: int, offset: int, size: int) -> list:
        self._refresh(nd)
        rng = random.Random(seed)  # the same order on every page of one wall, so pages don't repeat
        share, n = size // 3, offset // size
        taste = rng.sample(self.taste, len(self.taste))[n * share:(n + 1) * share]
        similar = rng.sample(self.similar, len(self.similar))[n * share:(n + 1) * share]
        picked = _unique(taste + similar)
        rest = _unique(nd.get_album_list2("random", size=size, offset=offset), skip={a.id for a in picked})
        albums = picked + rest[: size - len(picked)]
        rng.shuffle(albums)  # mixed through the page, not in bands
        return albums

    def _refresh(self, nd) -> None:
        with self._lock:
            if self._built and time.monotonic() - self._built < FRESH:
                return
            self._built = time.monotonic()
        self.taste = self._taste(nd)
        if self.taste:
            self._run(self._fill_similar, nd, list(self.taste))

    def _taste(self, nd) -> list:
        """Albums played recently, played most, favourited, or holding a favourite song."""
        albums = []
        for kind in ("recent", "frequent", "starred"):
            try:
                albums += nd.get_album_list2(kind, size=LIST)
            except NAVIDROME:
                log.warning("Couldn't get the %s albums for the shuffle", kind, exc_info=True)
        try:
            albums += [_album_of(s) for s in nd.get_starred2().song or []]
        except NAVIDROME:
            log.warning("Couldn't get the favourite songs for the shuffle", exc_info=True)
        return _unique(albums)

    def _fill_similar(self, nd, taste) -> None:
        artists = list({a.artist_id for a in taste if getattr(a, "artist_id", None)})
        songs = []
        for artist in random.sample(artists, min(SEEDS, len(artists))):
            try:
                songs += nd.get_similar_songs2(artist, PER_SEED) or []
            except NAVIDROME:  # no similarity data for this one: the others still count
                continue
        self.similar = _unique((_album_of(s) for s in songs), skip={a.id for a in taste})

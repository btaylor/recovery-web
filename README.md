# Play

An album-first web player for a [Navidrome](https://www.navidrome.org/) library that plays to the
home's Sonos speakers. Flask + htmx + [SoCo](https://github.com/SoCo/SoCo). There is no local audio:
the browser is only a remote control, and the speakers fetch the music from Navidrome themselves.

- Edge-to-edge cover wall with a genre rail, search and playlists ("▤ Lists").
- Tap an album to play it start to finish; when it ends a mix seeded from its last song continues
  (`getSimilarSongs2`, falling back to the same genre). Tap a track to start the album from there.
- Mini player, now-playing screen, and a mixer with a slider per room plus a proportional master.
- ♥ favourites are stored in Navidrome. The room group survives restarts; offline speakers are hidden.
- Plays are scrobbled to Navidrome (half the track or 4 minutes, whichever is first), so its play
  counts and "recently played" include the speakers, as does Last.fm/ListenBrainz if you've linked one.
  Only tracks Play queued count; apps that queue their own tracks report those themselves.

## Configuration

Set these in the environment (copy `.env.example` to `.env`):

| Variable | Required | Notes |
|---|---|---|
| `ND_URL` | yes | e.g. `http://navidrome.local:4533` |
| `ND_USER` | yes | |
| `ND_PASS` | yes | |
| `STATE_DIR` | no | where the playback group is saved (default `./data`, `/data` in Docker) |
| `PORT` | no | default 8000 (Docker) |
| `VOICE_TOKEN` | no | a long random secret for Home Assistant's voice requests (see [Voice assistant](#voice-assistant)); unset turns `/voice` off |

The app refuses to start if a required variable is missing.

## Networking (read this first)

- **Finding the speakers.** The app browses mDNS for `_sonos._tcp` and asks the first speaker that
  answers for the household's rooms, falling back to SoCo's SSDP search (multicast to
  239.255.255.250:1900). mDNS works across VLANs if the router forwards it (UniFi: *mDNS* on for
  both networks); SSDP only works on the speakers' own network. No speaker addresses are
  configured: the last one that answered is remembered in memory, then the other rooms it listed
  are tried, then the network is searched again. The log says which method found them
  (`Sonos: found 6 rooms by mDNS, asking …`). After that, control is unicast HTTP to TCP 1400
  on each speaker, which the firewall must allow from the app to the speakers' VLAN.
- **Navidrome must be reachable from the speakers**, not just from the app: Sonos downloads each
  track from the stream URL itself. Use a hostname or IP the speakers can resolve, in `ND_URL`.
  Best is Navidrome's own port on the LAN (e.g. `http://192.168.1.2:4533`). A reverse-proxy
  hostname only works if the speakers can resolve it, the certificate is valid, and the `/rest`
  path skips any login page such as Authelia (speakers can't sign in).
- The stream URLs carry a Subsonic token and salt (never the password) in the query string,
  because Sonos can't send auth headers.
- **Docker:** `docker-compose.yml` uses `network_mode: host` so multicast (mDNS and SSDP) works. The
  app shares UDP 5353 with other mDNS software on the host, such as Home Assistant or Avahi
  (python-zeroconf binds it with `SO_REUSEPORT`). That works on a
  Linux host or NAS. Docker Desktop on macOS/Windows runs containers in a VM and does not put them on
  your LAN, so run the app natively there. Host networking also means the app takes a port on the host
  itself (`PORT`, default 8000) and `ports:` in compose has no effect. If something already uses 8000 you'll
  see `Address already in use` in `docker logs`; set another port, e.g. `PORT=8181` in `.env`.
  (Avoid 8123 specifically — that's Home Assistant's own default port, a common collision on a NAS.)
- **There is no login.** Anyone who can reach the port can control your speakers. Keep it on the LAN.
- **Behind a login proxy** (e.g. Authelia forward auth), Play notices an expired session and reloads
  so the proxy can send you through its login. It checks by fetching `/healthz`, so don't exempt
  `/healthz` from the proxy's login, or Play will never see that you've been logged out.

## Run

Natively:

    python -m venv .venv && . .venv/bin/activate
    pip install -e '.[dev]'
    set -a; . ./.env; set +a
    flask --app app.wsgi run --port 8000

With Docker (Linux host), using the published image (`linux/amd64` and `linux/arm64`):

    cp .env.example .env   # then edit it
    docker compose pull && docker compose up -d

To build from source instead: `docker compose up --build -d`. To update later, run the pull and up
commands again.

Then open `http://<host>:8000`. Tests: `pytest`.

Run a single worker (the Dockerfile does): the player remembers what it queued in memory.

## Using it

- **Wall:** genre chips scroll sideways; "⌄ N" lists every genre with album counts; ⌕ searches.
  Long-press (or hover on desktop) a cover to see its title. The "All" wall is a fresh shuffle every
  time the page loads that leans toward your taste: about a third albums you've played recently, play
  most or have favourited (or hold a favourite song), a third by artists similar to those
  (`getSimilarSongs2`, which needs Navidrome's Last.fm agent or similar), and the rest random. With no
  history yet it's all random. These pools refresh every 30 minutes, and the similar artists fill in
  the background, so the first wall after a restart may have none. Genre views keep Navidrome's own
  order. Scrolling far can occasionally repeat an album, because the API doesn't define paging for `random`.
- **Album / playlist:** opens as a panel over the wall, so your scroll position is kept.
  "Then: mix from this album — change" sets what happens after it ends, for the next play.
- **Rooms:** pick a room in the album panel, or tap the room name in the mini bar to open the mixer.
  Tick other rooms to bring them into the group (they join mid-track). The first room anchors the group.
- **Now playing:** tap the mini bar. The "After this album" switch changes the mix for the current queue;
  on the last track a banner counts down to the mix and offers "stop after".
- **Desktop keys:** space play/pause, ←/→ previous/next, `+`/`-` volume. (Browsers can't see hardware
  volume keys, so those aren't supported.)

## Always-on display

`/display` shows what's playing in the house as full-screen album art, for an old tablet or a screen on
the wall. It crossfades on each new track, dims while paused, and goes black when nothing is playing.
Swipe left on the art for the next track, right for the previous one.
Tap it to dim the art and show the track, artist and album, with play/pause, previous and next in the
middle and ♥ to favourite the track; tap again
(or leave it 15 seconds) to hide them. The ✕ there zooms out to a wall of big covers (the same shuffle
as "All"); tap a cover to play that album to the current speaker group. The ‹ at the top left,
or a minute untouched, zooms back in. With nothing playing, a tap goes straight to the wall.
It needs no login, so **it only answers the home network**: a request from anywhere else gets a 403,
even with a valid login. "Home" means 10.x, 172.16–31.x, 192.168.x, the machine itself, and IPv6
local addresses. Tailscale's 100.64.x addresses count as outside.

Behind a reverse proxy, Play judges a request by the address the proxy adds last to
`X-Forwarded-For` (nginx, Traefik and Caddy all do this by default). Everything the page loads lives
under `/display`, so one Authelia rule covers it. The same rules cover the
[voice assistant](#voice-assistant)'s `/voice`. Put these above your other rules for Play's domain:

```yaml
access_control:
  rules:
    - domain: play.example.com
      resources: ['^/(display|voice)([/?].*)?$']
      networks: ['10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16']
      policy: bypass   # no login at home
    - domain: play.example.com
      resources: ['^/(display|voice)([/?].*)?$']
      policy: deny     # and nothing from outside (Play refuses these too)
```

Alternatively, point the display straight at the app on the LAN (`http://<host>:8000/display`), which
skips the proxy entirely. Either way:
- If your router sends LAN traffic for the public hostname out and back in ("hairpin NAT"), the proxy
  can see the router's or the public address instead of the tablet's. If the display gets a 403 at home,
  that's the likely cause: use the LAN address, or a local DNS entry for the hostname.
- Over HTTPS the page asks the browser to keep the screen awake. Plain HTTP doesn't allow that, so set
  the device's own auto-lock to never.
- On an iPad, Share → Add to Home Screen opens it full screen with no browser chrome.
- In [Kiosk Satellite](https://github.com/jxlarrea/kiosk-satellite), the screen can go dark when
  nothing is playing. Turn its screensaver on, choose **Black**, and set the idle timeout (a minute or
  so). The page holds the screensaver off while music plays and for 5 minutes after a pause. Starting
  music anywhere in the house dismisses it, and so does a touch. Leave **Turn screen off after** at 0:
  the screensaver keeps the page running underneath, so it notices music starting, but a powered-off
  panel may not.

## Voice assistant

With Home Assistant's voice assistant, say "play the Who", "put on Kind of Blue", "play Baba O'Riley by
the Who", "play my dinner playlist" or "play some jazz". Play finds the closest match in the library
(spelling and small mishearings are forgiven), plays it to the speakers, and the assistant says what's
playing. An artist plays a shuffle of their top songs (from Navidrome's Last.fm data, or from a few of
their albums), a genre plays random songs from it, and a track plays on its own; then the mix carries on,
as it does after an album.

The room is the voice satellite's area in Home Assistant, if a Sonos room has the same name (case
doesn't matter). Otherwise it plays to the current group.

Setting it up:

1. Give Play a secret: put `VOICE_TOKEN=<a long random string>` in `.env` (`openssl rand -hex 32` makes
   one) and restart it. Without it, `/voice` doesn't exist.
2. Tell Home Assistant how to reach Play. Add this to `configuration.yaml`, and
   `play_voice_auth: "Bearer <the same token>"` to `secrets.yaml`, then restart Home Assistant:

   ```yaml
   rest_command:
     play_music:
       url: http://192.168.1.10:8000/voice/play   # Play on the LAN, not through the login proxy
       method: POST
       headers:
         Authorization: !secret play_voice_auth
       content_type: application/json
       timeout: 20
       payload: >-
         {{ {"query": query, "room": room, "kind": kind, "artist": artist, "album": album,
             "track": track, "playlist": playlist, "genre": genre} | tojson }}
   ```
3. Import the blueprint (Settings → Automations & scenes → Blueprints → Import blueprint) from
   `https://github.com/btaylor/recovery-web/blob/main/home-assistant/play_music_by_voice.yaml`,
   or copy the file into `blueprints/automation/` in your Home Assistant config. Then create an
   automation from it.
4. Optional, and recommended: set up an AI Task (for example with the OpenAI, Google or Ollama
   integration) and choose it under Settings → System → General → AI suggestions. It sorts out what
   kind of thing was asked for: "play Who's Next" is clearly an album to it. Without one, Play guesses
   from the words: "X by Y" is a track or album by an artist, otherwise it tries an artist, an album, a
   playlist, a genre and a track, in that order.

Like `/display`, `/voice` only answers the home network. It also needs the token, because it starts
music. The [Authelia rules](#always-on-display) for `/display` cover `/voice` too, so the
`rest_command` can use Play's public address. Pointing it straight at Play on the LAN
(`http://<host>:8000/voice/play`) skips the proxy and works without them.

The sentences are checked before Home Assistant's own, so "play {query}" claims every sentence that
starts with "play". Change them in the automation if that gets in the way. If your voice assistant
uses an AI conversation agent, keep "Prefer handling commands locally" on, or the sentences never get a
look in.

## Install it as an app

Play is an installable web app (it has a manifest and icons, and no service worker):

- **iPhone / iPad:** open it in Safari, tap Share, then **Add to Home Screen**. It opens full-screen like an app.
- **Mac:** open it in Safari (macOS 14 or later), then **File → Add to Dock**.

Use an address that won't change (a fixed IP or a hostname): an installed app is tied to the address it
was installed from. Plain `http://` on the LAN is fine for installing. It needs no HTTPS, but there is
also no offline mode, since the app is only a remote control and needs the server.

## When things go wrong

- **Navidrome unreachable or wrong login:** a full page says so (with a hint) on navigation; failed
  actions show a short toast. The mini bar and now-playing keep polling and show "Nothing playing"
  until things recover. Covers just don't load.
- **A speaker vanishes:** it disappears from the room list. Actions that reach it show
  "Can't reach the speaker." Speaker requests time out after 5 seconds (SoCo's default is 20).
  If no speaker is found the app searches again at most every 10 seconds.
- **No room chosen:** Play says "Choose a room first".

## Known limits

- The "then: mix / stop" default resets to "mix" when the app restarts.
- After a restart the app no longer knows what it queued, so the now-playing cover, ♥ and handoff banner
  come back on the next play. Sonos keeps playing meanwhile.
- Joining a room that is grouped in the Sonos app (e.g. a home-theatre set) pulls it out of that group.
- Genres with fewer than 3 albums (`MIN_GENRE_ALBUMS` in `app/routes.py`) are left out of the genre rail
  and sheet, with a note in the sheet saying how many. Their albums still appear under "All" and in search.
- Genre names are matched exactly, so "pop" and "Pop" are separate genres.

## Code layout

- `app/config.py` – environment settings.
- `app/navidrome.py` – builds a [py-opensonic](https://pypi.org/project/py-opensonic/) connection
  (`app.extensions["nd"]`), plus stream-URL and cover-art helpers.
- `app/sonos.py` – SoCo wrapper: online speakers by room name, the saved playback group
  (`STATE_DIR/sonos.json`), the mixer view, and loading songs into the queue. Transport and volume use
  SoCo directly.
- `app/player.py` – playback orchestration: album/playlist + mix, "stop after", status for the pollers, ♥.
- `app/routes.py`, `app/templates/`, `app/static/` – the UI. Pages are server-rendered; htmx swaps
  fragments (`/albums`, `/album/<id>`, `/player`, `/now/top`, `/mixer`, ...).
- `app/display.py`, `app/templates/display.html` – the always-on display, home network only.
- `app/voice.py`, `home-assistant/` – voice requests from Home Assistant: finding what was asked for in
  the library, and the blueprint.
- `app/errors.py` – maps library exceptions to what the user sees.
- `tests/` – unit tests with mocked Navidrome and Sonos.

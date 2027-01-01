# Spotify speaker

Turns any Bluetooth speaker into a Spotify Connect device that plays from the home server, without a
phone. Pick it in any Spotify app, use its web page, or use Home Assistant. The page is styled like a
Marshall amp; nothing else depends on the speaker's brand or model.

| Part | What it does |
|---|---|
| `player/volume-sync.py` | One volume for Spotify and the speaker, the speaker's own buttons, wakes the speaker on demand, signs out guests after 10 minutes without music |
| `player/web.py`, `player/web/` | The page: now playing, controls, history. Also the API for Home Assistant |
| `player/accounts.py`, `player/forget-login.sh` | Tells the owner from guests, deletes a guest's login |
| `player/lan-only.c` | Makes Spotify Connect advertise only the home network address |
| `systemd/` | User services: the player (Spotify Soloist), the two helpers, a weekly player update |
| `wireplumber/` | Audio settings for WirePlumber 0.4 and 0.5: no login seat, no hidden second volume, stay on the speaker |
| `custom_components/spotify_speaker/` | The Home Assistant integration |

Spotify's Soloist program, its API key and the listening history are not in this repository.

## Install

Needs a Linux machine with Bluetooth at home, a Spotify Premium account and a Bluetooth speaker. The
system must be Ubuntu 24.04, Debian 13, Raspberry Pi OS based on Debian 13, or newer. Log in as a normal
user that may use `sudo`, not as root.

1. Pair the speaker: put it in pairing mode, run `bluetoothctl`, and type `scan on`, then
   `pair ADDRESS` and `trust ADDRESS` with the address that shows up, then `quit`. (No
   `bluetoothctl` yet? Do step 3 first: it installs what is missing and then asks for this.)
2. Create your own API key at https://developer.spotify.com/dashboard/soloist.
3. Get this repository and run the installer:

   ```sh
   git clone https://github.com/yurasmetanka/spotify-speaker
   cd spotify-speaker
   ./install.sh
   ```

   It installs the packages, asks which speaker to use and what to call it, downloads the player from
   Spotify, asks for the API key and starts everything.
4. Pick the speaker in the Spotify app, on the same network. The page is at http://speaker.local:8097.

The page has no login: anyone on the home network can use it. Don't make it reachable from the internet.

## Home Assistant

Made for and tested with Home Assistant 2026.12.

1. Home Assistant on this machine: set `HA_CONFIG` in the settings to its configuration folder and run
   `./install.sh`. On another machine: copy `custom_components/spotify_speaker` into the
   `custom_components` folder of its configuration.
2. Restart Home Assistant.
3. **Settings > Devices & services > Add integration > Spotify Speaker**. The suggested address is the
   page's default one. If Home Assistant cannot find a `.local` name, use the machine's IP address, such
   as `http://192.168.1.10:8097`.

What you get:

- **`media_player.spotify_speaker`**: play, pause, skip, seek, volume, shuffle, repeat, song and cover.
  Changes arrive at once; nothing is polled.
- **Off** means that Spotify is not using the speaker. What the account plays on other devices is
  not shown and cannot be controlled.
- **Turn on** brings Spotify to the speaker and plays. **Turn off** stops and frees the speaker for
  other people.
- **Play media** takes a link to a song, episode, album or playlist:

  ```yaml
  action: media_player.play_media
  target:
    entity_id: media_player.spotify_speaker
  data:
    media_content_type: music
    media_content_id: https://open.spotify.com/playlist/37i9dQZF1DXcBWIGoYBM5M
  ```

- **`binary_sensor.spotify_speaker_bluetooth`**: whether the speaker is connected. Off is normal when
  nothing plays: many speakers sleep after a few minutes.

## Settings

`~/.config/spotify-speaker.env` holds everything about this speaker and home; `settings.example.env`
explains each line. Apply changes with `systemctl --user restart spotify-speaker` (stops the music). To use
another speaker, pair it and change `SPEAKER_MAC` and `AUDIO_DEVICE`.

**The page's address** is `PAGE_HOST`. Names ending in `.local` are announced on the home network by the
page itself, through Avahi. You can use another `.local` name, a name from your own DNS, or several,
separated by spaces. The IP address always works. For an address without a port, put a reverse proxy on
port 80 in front of `PAGE_LISTEN` and let it pass on the `Host` header.

**The two-way volume link** needs a speaker that reports its volume over Bluetooth (AVRCP absolute
volume). The Bluetooth adapter must be `hci0`.

**The speaker's buttons** (play/pause, next, previous) control Spotify while it is using the speaker, and
do nothing otherwise, so they never touch music on your other devices. Each press is logged:
`journalctl --user -u spotify-volume-sync`.

**Guests.** Anyone on the home network can pick the speaker in their own Spotify app. Spotify's player keeps
only one login: a guest replaces yours and stays signed in, also after leaving your home. So:

- A guest who has not played on the speaker for 10 minutes is signed out: their login is deleted and the
  player restarts. The page also shows a **Remove guest** button, for guests who leave while music plays.
- To use the speaker yourself after a guest, pick it in Spotify once at home. Until then the page and Home
  Assistant cannot start music.
- The owner is never signed out, however long the pause. While paused, Spotify may show the speaker as in
  use to others; turning it off in Home Assistant frees it.

The first account that signs in is the owner. To change that, or to add family members, edit `owners` in
`DATA_DIR`: one Spotify user name per line, as in `journalctl --user -u spotify-speaker | grep "logged in"`.
The page cannot change it, because it has no login.

## Change something

The speaker runs installed copies in `~/.local/lib/soloist`. Never edit those: edit here and test, merge to
`main`, then run `./install.sh` in the main folder. It refuses to run in a git worktree.

```sh
tests/e2e.py              # real page, fake player, throwaway Home Assistant; about a minute
tests/helpers.py          # the speaker's buttons and guests, with a fake speaker and player; a minute
tests/clean_install.sh    # the installer on an empty Ubuntu; or: clean_install.sh debian:trixie
./install.sh              # copies what changed; never interrupts the music
```

`e2e.py` and `clean_install.sh` need Docker. The first one also needs a Home Assistant image: see `HA_IMAGE` in it.

## API of the page

Home network only, no login. The `Host` header must be one of the names in `PAGE_HOST` or an IP address.

- `GET /events`: server-sent events, `state` (now and after every change) and `stats`.
- `POST /do` with the header `X-Speaker: 1` and `{"do": ..., "value": ...}`:

  | `do` | `value` |
  |---|---|
  | `here` | nothing, or a Spotify URI: bring playback to the speaker |
  | `release` | stop and free the speaker |
  | `forget` | sign out the guest; 409 if the owner or nobody is signed in |
  | `play`, `pause`, `next`, `prev` | |
  | `volume` | 0 to 100 |
  | `seek` | milliseconds |
  | `shuffle` | `true`, `false` |
  | `repeat` | `off`, `context`, `track` |

  Everything except `here` and `forget` answers 409 while Spotify is not using the speaker.

## Licence

[MIT](LICENSE). It covers this repository only: Spotify's Soloist player is Spotify's own software under
its own terms, and the installer downloads it from Spotify. This project is not affiliated with Spotify
or Marshall.

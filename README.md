# Spotify speaker

Turns any Bluetooth speaker into a Spotify Connect device that plays from the home server, without a
phone. Pick it in any Spotify app, use its web page, or use Home Assistant. The page is styled like a
Marshall amp; nothing else depends on the speaker's brand or model.

| Part | What it does |
|---|---|
| `player/volume-sync.py` | One volume for Spotify and the speaker, wakes the speaker on demand, frees it after 10 minutes of pause |
| `player/web.py`, `player/web/` | The page: now playing, controls, history. Also the API for Home Assistant |
| `player/lan-only.c` | Makes Spotify Connect advertise only the home network address |
| `systemd/` | User services: the player (Spotify Soloist), the two helpers, a weekly player update |
| `wireplumber/` | Audio settings: no login seat, no hidden second volume, stay on the speaker |
| `custom_components/spotify_speaker/` | The Home Assistant integration |

Spotify's Soloist program, its API key and the listening history are not in this repository.

## Home Assistant

After `./install.sh` and a restart of Home Assistant: **Settings > Devices & services > Add
integration > Spotify Speaker**. The suggested address, http://speaker.local:8097, is the default.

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
explains each line. To use another speaker, pair it and change `SPEAKER_MAC` and `AUDIO_DEVICE`. Apply
with `systemctl --user restart spotify-speaker` (stops the music).

The page is at http://speaker.local:8097. The page itself announces that name on the home network
(Avahi must be running, as on most Linux systems). `PAGE_HOST` changes it: another `.local` name, a
name from your own DNS, or several, separated by spaces. Behind a reverse proxy on port 80, the address
has no port: route the name to `PAGE_LISTEN` and keep the `Host` header.

The two-way volume link needs a speaker that reports its volume over Bluetooth (AVRCP absolute
volume). The server's Bluetooth adapter must be `hci0`.

## Change something

Edit here, not in `~/.local/lib/soloist`, then:

```sh
tests/e2e.py    # real page + fake player + throwaway Home Assistant in Docker, about a minute
./install.sh    # copies what changed; never interrupts the music
```

## New server

1. Packages, Bluetooth and pairing: `~/docker/local/docs/setup.md`, "Bluetooth speaker".
2. `./install.sh` creates `~/.config/spotify-speaker.env`. Fill it in: see "Settings".
3. `./install.sh` again, then `systemctl --user start spotify-speaker-update` to download the player.
4. `~/.local/lib/soloist/soloist setup-api-key --data-dir ~/docker/appdata/spotify-speaker`
5. `systemctl --user enable --now spotify-speaker spotify-volume-sync spotify-speaker-web spotify-speaker-update.timer`

## API of the page

Home network only, no login. The `Host` header must be one of the names in `PAGE_HOST`.

- `GET /events`: server-sent events, `state` (now and after every change) and `stats`.
- `POST /do` with the header `X-Speaker: 1` and `{"do": ..., "value": ...}`:

  | `do` | `value` |
  |---|---|
  | `here` | nothing, or a Spotify URI: bring playback to the speaker |
  | `release` | stop and free the speaker |
  | `play`, `pause`, `next`, `prev` | |
  | `volume` | 0 to 100 |
  | `seek` | milliseconds |
  | `shuffle` | `true`, `false` |
  | `repeat` | `off`, `context`, `track` |

  Everything except `here` answers 409 while Spotify is not using the speaker.

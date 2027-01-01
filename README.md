# Spotify on the Marshall

Plays Spotify on a Marshall speaker (Bluetooth) from the home server, without a phone. Pick
**Marshall (server)** in any Spotify app, use the page at http://speaker.home.arpa, or use Home
Assistant.

| Part | What it does |
|---|---|
| `player/volume-sync.py` | One volume for Spotify and the speaker, wakes the speaker on demand, frees it after 10 minutes of pause |
| `player/web.py`, `player/web/` | The page: now playing, controls, history. Also the API for Home Assistant |
| `player/lan-only.c` | Makes Spotify Connect advertise only the home network address |
| `systemd/` | User services: the player (Spotify Soloist), the two helpers, a weekly player update |
| `wireplumber/` | Audio settings: no login seat, no hidden second volume, stay on the speaker |
| `custom_components/marshall_speaker/` | The Home Assistant integration |

Spotify's Soloist program, its API key and the listening history are not in this repository.

## Home Assistant

After `./install.sh` and a restart of Home Assistant: **Settings > Devices & services > Add
integration > Marshall Speaker**. The suggested address is right for this server.

- **`media_player.marshall`**: play, pause, skip, seek, volume, shuffle, repeat, song and cover.
  Changes arrive at once; nothing is polled.
- **Off** means that Spotify is not using the speaker. What the account plays on other devices is
  not shown and cannot be controlled.
- **Turn on** brings Spotify to the speaker and plays. **Turn off** stops and frees the speaker for
  other people.
- **Play media** takes a link to a song, episode, album or playlist:

  ```yaml
  action: media_player.play_media
  target:
    entity_id: media_player.marshall
  data:
    media_content_type: music
    media_content_id: https://open.spotify.com/playlist/37i9dQZF1DXcBWIGoYBM5M
  ```

- **`binary_sensor.marshall_bluetooth`**: whether the speaker is connected. Off is normal when
  nothing plays: the speaker sleeps after about 10 minutes.

## Change something

Edit here, not in `~/.local/lib/soloist`, then:

```sh
tests/e2e.py    # real page + fake player + throwaway Home Assistant in Docker, about a minute
./install.sh    # copies what changed; never interrupts the music
```

## New server

1. Packages, Bluetooth and pairing: `~/docker/local/docs/setup.md`, "Bluetooth speaker".
2. Adjust what belongs to this home in `systemd/`: the speaker's Bluetooth address, the network
   interface, the page's address and name.
3. `./install.sh`, then `systemctl --user start spotify-speaker-update` to download the player.
4. `~/.local/lib/soloist/soloist setup-api-key --data-dir ~/docker/appdata/spotify-speaker`
5. `systemctl --user enable --now spotify-speaker spotify-volume-sync spotify-speaker-web spotify-speaker-update.timer`

## API of the page

Home network only, no login. The `Host` header must be the page's name.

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

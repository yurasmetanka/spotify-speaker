#!/bin/bash
# Installs this repository on the server it runs on. Safe to repeat.
# Restarts the page and the volume helper if they changed. Never restarts the player (that would
# stop the music) or Home Assistant: it says so when one of them needs it.
set -euo pipefail
cd "$(dirname "$0")"
lib=~/.local/lib/soloist
units=~/.config/systemd/user
settings=~/.config/spotify-speaker.env
ha=${HA_CONFIG:-~/docker/appdata/homeassistant}
restart=() notes=() reload=

if [ ! -e "$settings" ]; then
  install -D -m 600 settings.example.env "$settings"
  echo "Fill in $settings, then run this again."
  exit 1
fi

put() {   # put FILE TARGET: copy when different; succeeds only if it changed something
  cmp -s "$1" "$2" && return 1
  install -D -m 644 "$1" "$2.new" && mv -f "$2.new" "$2"
  echo "updated $2"
}

if put player/volume-sync.py "$lib/volume-sync.py"; then restart+=(spotify-volume-sync); fi
if put player/web.py "$lib/web.py"; then restart+=(spotify-speaker-web); fi
put player/web/index.html "$lib/web/index.html" || true
if put player/lan-only.c "$lib/lan-only.c" || [ ! -e "$lib/lan-only.so" ]; then
  gcc -O2 -shared -fPIC -o "$lib/lan-only.so.new" player/lan-only.c -ldl
  mv -f "$lib/lan-only.so.new" "$lib/lan-only.so"
  notes+=("the player: systemctl --user restart spotify-speaker")
fi
for f in systemd/*; do
  name=$(basename "$f")
  put "$f" "$units/$name" || continue
  reload=1
  case $name in
    spotify-speaker.service) notes+=("the player: systemctl --user restart spotify-speaker") ;;
    spotify-speaker-web.service | spotify-volume-sync.service) restart+=("${name%.service}") ;;
  esac
done
while read -r f; do
  if put "$f" ~/.config/"$f"; then
    notes+=("audio: systemctl --user restart pipewire pipewire-pulse wireplumber spotify-speaker")
  fi
done < <(find wireplumber -type f)

if [ -d "$ha" ]; then
  changed=
  while read -r f; do
    if put "$f" "$ha/$f"; then changed=1; fi
  done < <(find custom_components -type f -not -path '*/__pycache__/*')
  if [ "$changed" ]; then notes+=("Home Assistant: ~/docker/ops apps restart homeassistant"); fi
fi

if [ "$reload" ]; then systemctl --user daemon-reload; fi
if [ ${#restart[@]} -gt 0 ]; then
  mapfile -t restart < <(printf '%s\n' "${restart[@]}" | sort -u)
  systemctl --user restart "${restart[@]}"
  echo "restarted ${restart[*]}"
fi
[ -x "$lib/soloist" ] || notes+=("the Spotify player is missing: see README, \"New server\"")
if [ ${#notes[@]} -gt 0 ]; then
  echo "Restart when it suits you:"
  printf '  %s\n' "${notes[@]}" | sort -u
fi

#!/bin/bash
# Installs or updates everything on this machine, as a normal user (not root). Safe to repeat.
# The first run asks a few questions. Later runs copy what changed and restart the page and the
# volume helper if needed, but never the player (that would stop the music) or Home Assistant.
# Without questions: SPEAKER_MAC=... DEVICE_NAME=... ./install.sh
set -euo pipefail
cd "$(dirname "$0")"
lib=~/.local/lib/soloist
units=~/.config/systemd/user
settings=~/.config/spotify-speaker.env
restart=() notes=() reload=

die() { printf '%s\n' "$@" >&2; exit 1; }
ask() {   # ask QUESTION DEFAULT: prints the answer
  local answer=
  if [ -t 0 ]; then read -rp "$1 [$2]: " answer; fi
  echo "${answer:-$2}"
}

[ "$(id -u)" != 0 ] || die "Run this as your normal user, not as root."
if gitdir=$(git rev-parse --absolute-git-dir 2>/dev/null) && [ "$gitdir" != "$(realpath "$(git rev-parse --git-common-dir)")" ]; then
  die "This is a git worktree: installing from here would make the speaker differ from the main folder." \
    "Merge to main first, then pull and run install.sh in $(git worktree list --porcelain | sed -n '1s/^worktree //p')"
fi
export XDG_RUNTIME_DIR=${XDG_RUNTIME_DIR:-/run/user/$(id -u)}

# ---- what the system needs
case $(uname -m) in x86_64 | aarch64 | armv7l) ;; *) die "Spotify has no player for this processor ($(uname -m))." ;; esac
glibc=$(getconf GNU_LIBC_VERSION 2>/dev/null | sed 's/.* //')
[ "$(printf '%s\n' 2.38 "${glibc:-0}" | sort -V | head -1)" = 2.38 ] ||
  die "This system is too old for Spotify's player: it needs glibc 2.38, this has ${glibc:-another C library}." \
    "Ubuntu 24.04, Debian 13 and Raspberry Pi OS based on Debian 13 are new enough."
if command -v dpkg-query >/dev/null; then
  missing=()
  for p in bluez pipewire pipewire-pulse wireplumber libspa-0.2-bluetooth avahi-daemon python3-gi curl libatomic1 gcc libc6-dev iproute2; do
    [ "$(dpkg-query -W -f '${db:Status-Status}' "$p" 2>/dev/null)" = installed ] || missing+=("$p")
  done
  if [ ${#missing[@]} -gt 0 ]; then
    echo "Installing: ${missing[*]}"
    sudo apt-get update -q
    sudo apt-get install -y -q --no-install-recommends "${missing[@]}"
  fi
else
  for c in bluetoothctl wpctl pw-dump avahi-daemon curl gcc ip python3; do
    PATH=$PATH:/usr/sbin command -v $c >/dev/null || die "Missing: $c. Install BlueZ, PipeWire, WirePlumber, Avahi, PyGObject, curl and gcc first."
  done
fi
if [ "$(loginctl show-user "$USER" -p Linger --value 2>/dev/null)" != yes ]; then
  echo "Letting your services run without a login"
  sudo loginctl enable-linger "$USER"
fi
session() { systemctl --user show-environment >/dev/null 2>&1; }
for _ in $(seq 30); do session && break; sleep 1; done   # a fresh one takes a moment to start
session || die "No systemd user session. Log in directly (not with su or sudo) and run this again."

# ---- settings
if [ ! -e "$settings" ]; then
  mac=${SPEAKER_MAC:-}
  if [ -z "$mac" ]; then
    mapfile -t paired < <(timeout 10 bluetoothctl devices Paired 2>/dev/null | sed -n 's/^Device //p')
    [ ${#paired[@]} -gt 0 ] || die "Pair the speaker first. Put it in pairing mode, then run bluetoothctl and type:" \
      "  scan on             wait until the speaker shows up with its address" \
      "  pair ADDRESS" "  trust ADDRESS" "  quit" "Then run ./install.sh again."
    echo "Paired Bluetooth devices:"
    for i in "${!paired[@]}"; do echo "  $((i + 1)). ${paired[$i]}"; done
    n=$(ask "Which one is the speaker?" 1)
    [[ $n =~ ^[0-9]+$ ]] && [ "$n" -ge 1 ] && [ "$n" -le ${#paired[@]} ] || die "No such device: $n"
    mac=${paired[$((n - 1))]%% *}
  fi
  mac=${mac^^}
  [[ $mac =~ ^([0-9A-F]{2}:){5}[0-9A-F]{2}$ ]] || die "Not a Bluetooth address: $mac"
  name=${DEVICE_NAME:-$(ask "Name to show in Spotify" Speaker)}
  [[ $name != *[\"\\\$\`]* ]] || die "The name cannot contain quotes, \\, \$ or \`."
  host=${PAGE_HOST:-$(ask "Address of the web page" speaker.local)}
  [[ $host =~ ^[A-Za-z0-9.\ -]+$ ]] || die "Not a host name: $host"
  iface=${LAN_ONLY_IFACE:-$(ip -4 route show default | sed -n 's/.* dev \([^ ]*\).*/\1/p' | head -1)}
  [ -n "$iface" ] || die "No network connection found. Set LAN_ONLY_IFACE and run this again."
  new=$(mktemp)
  sed -e "s|^DEVICE_NAME=.*|DEVICE_NAME=\"${name//[&|]/\\&}\"|" -e "s|^SPEAKER_MAC=.*|SPEAKER_MAC=$mac|" \
    -e "s|^AUDIO_DEVICE=.*|AUDIO_DEVICE=bluez_output.${mac//:/_}.1|" -e "s|^LAN_ONLY_IFACE=.*|LAN_ONLY_IFACE=$iface|" \
    -e "s|^PAGE_HOST=.*|PAGE_HOST=\"$host\"|" -e "s|^DATA_DIR=.*|DATA_DIR=$HOME/.local/share/spotify-speaker|" \
    -e '1,2d' settings.example.env >"$new"
  install -D -m 600 "$new" "$settings"
  rm "$new"
  echo "Settings saved in $settings"
fi
unset HA_CONFIG
# shellcheck disable=SC1090
. "$settings"
for v in DEVICE_NAME SPEAKER_MAC AUDIO_DEVICE LAN_ONLY_IFACE PAGE_LISTEN PAGE_HOST DATA_DIR; do
  [ -n "${!v:-}" ] || die "$settings lacks $v: see settings.example.env."
done

# ---- files
put() {   # put FILE TARGET: copy when different; succeeds only if it changed something
  cmp -s "$1" "$2" && return 1
  install -D -m 644 "$1" "$2.new" && mv -f "$2.new" "$2"
  echo "updated $2"
}

if put player/accounts.py "$lib/accounts.py"; then restart+=(spotify-volume-sync spotify-speaker-web); fi
put player/forget-login.sh "$lib/forget-login.sh" || true
if put player/volume-sync.py "$lib/volume-sync.py"; then restart+=(spotify-volume-sync); fi
if put player/web.py "$lib/web.py"; then restart+=(spotify-speaker-web); fi
put player/web/index.html "$lib/web/index.html" || true
put player/update.sh "$lib/update.sh" || true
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
case $(wireplumber --version) in *" 0.4."*) wp=wireplumber/0.4 ;; *) wp=wireplumber/0.5 ;; esac
audio=
while read -r f; do
  if put "$wp/$f" ~/.config/wireplumber/"$f"; then audio=1; fi
done < <(cd "$wp" && find . -type f | sed 's|^\./||')
if [ -n "${HA_CONFIG:-}" ]; then
  [ -d "$HA_CONFIG" ] || die "HA_CONFIG in $settings is not a folder: $HA_CONFIG"
  changed=
  while read -r f; do
    if put "$f" "$HA_CONFIG/$f"; then changed=1; fi
  done < <(find custom_components -type f -not -path '*/__pycache__/*')
  if [ "$changed" ]; then notes+=("Home Assistant, to load its integration"); fi
fi
if [ "$reload" ]; then systemctl --user daemon-reload; fi

# ---- the player, its key, and the services
install -d -m 700 "$DATA_DIR"
if [ ! -x "$lib/soloist" ]; then
  echo "Downloading the player from Spotify"
  systemctl --user start spotify-speaker-update || die "That failed: journalctl --user -u spotify-speaker-update"
fi
if [ ! -s "$DATA_DIR/credentials/api_key" ]; then
  echo "The player needs your own API key (Spotify Premium): https://developer.spotify.com/dashboard/soloist"
  "$lib/soloist" setup-api-key --data-dir "$DATA_DIR" || die "No key saved. Run ./install.sh again when you have it."
fi
if ! systemctl --user -q is-enabled spotify-speaker 2>/dev/null; then
  systemctl --user enable --now pipewire pipewire-pulse wireplumber
  if [ "$audio" ]; then systemctl --user restart wireplumber; fi
  systemctl --user enable spotify-speaker spotify-volume-sync spotify-speaker-web spotify-speaker-update.timer
  systemctl --user start spotify-speaker spotify-speaker-update.timer
  [[ $PAGE_LISTEN == *:80 ]] && port= || port=:${PAGE_LISTEN##*:}
  echo "Done. Pick \"$DEVICE_NAME\" in the Spotify app on your home network."
  echo "The page: http://${PAGE_HOST%% *}$port"
  exit
fi
if [ "$audio" ]; then notes+=("audio: systemctl --user restart pipewire pipewire-pulse wireplumber spotify-speaker"); fi
if [ ${#restart[@]} -gt 0 ]; then
  mapfile -t restart < <(printf '%s\n' "${restart[@]}" | sort -u)
  systemctl --user restart "${restart[@]}"
  echo "restarted ${restart[*]}"
fi
if [ ${#notes[@]} -gt 0 ]; then
  echo "Restart when it suits you:"
  printf '  %s\n' "${notes[@]}" | sort -u
fi

#!/bin/bash
# Installs on an empty system in a container, as a new user would. Usage: clean_install.sh [IMAGE]
# Covers everything except what needs real hardware or an account: Bluetooth, sound, Spotify login.
set -euo pipefail
image=${1:-ubuntu:24.04}
cd "$(dirname "$0")/.."
id=speaker-clean-$(tr -c 'a-z0-9\n' - <<<"$image")
trap 'docker rm -f "$id" >/dev/null 2>&1; docker rmi -f "$id" >/dev/null 2>&1' EXIT
docker build -q -t "$id" - >/dev/null <<D
FROM $image
RUN apt-get update -q && apt-get install -y -q --no-install-recommends systemd systemd-sysv dbus dbus-user-session libpam-systemd sudo ca-certificates >/dev/null
RUN useradd -u 2000 -m -s /bin/bash me && echo 'me ALL=(ALL) NOPASSWD: ALL' > /etc/sudoers.d/me
CMD ["/bin/sh", "-c", "mount -o remount,rw /sys/fs/cgroup && exec /sbin/init"]
D
docker run -d --name "$id" --cgroupns private --cap-add SYS_ADMIN --security-opt apparmor=unconfined \
  --security-opt seccomp=unconfined --tmpfs /run --tmpfs /run/lock --tmpfs /tmp "$id" >/dev/null
root() { docker exec -i "$id" "$@"; }
me() { docker exec -i -u me -e USER=me -e HOME=/home/me -e XDG_RUNTIME_DIR=/run/user/2000 -w /home/me/repo "$id" "$@"; }
ok() { echo "ok   [$image ${SECONDS}s] $1"; }
for _ in $(seq 50); do [[ $(root systemctl is-system-running 2>/dev/null) =~ running|degraded ]] && break; sleep 0.2; done
git ls-files -co --exclude-standard | tar -c -T - | root tar -x -C /home/me --one-top-level=repo
root chown -R me:me /home/me/repo

if [ "$(root getconf GNU_LIBC_VERSION | sed 's/.* 2\.//')" -lt 38 ]; then
  out=$(me ./install.sh </dev/null 2>&1) && { echo "$out"; exit 1; }
  grep -q 'too old' <<<"$out" || { echo "$out"; exit 1; }
  ok "refuses this old system before changing anything"
  echo "PASSED $image"
  exit
fi
out=$(me ./install.sh </dev/null 2>&1) && { echo "$out"; exit 1; }
grep -q 'Pair the speaker first' <<<"$out" || { echo "$out" | tail -20; exit 1; }
ok "installs packages, then explains pairing"
printf '%064d\n' 0 | me env SPEAKER_MAC=aa:bb:cc:dd:ee:ff DEVICE_NAME='Kitchen & "' ./install.sh >/dev/null 2>&1 && exit 1
ok "refuses a name that would break the settings"
printf '%064d\n' 0 | me env SPEAKER_MAC=aa:bb:cc:dd:ee:ff DEVICE_NAME='Kitchen & co' PAGE_HOST="$id.local" ./install.sh 2>&1 | tail -4
sleep 8
me systemctl --user is-active spotify-speaker spotify-speaker-web spotify-volume-sync wireplumber spotify-speaker-update.timer ||
  { me journalctl --user -n 40 --no-pager; exit 1; }
ok "everything runs"
me sh -c 'tr "\0" "\n" < /proc/$(systemctl --user show -p MainPID --value spotify-speaker)/cmdline' | grep -qx 'Kitchen & co'
ok "the player has its name"
ip=$(docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' "$id")
curl -fsS "http://$ip:8097/" | grep -q '<title>'
ok "the page opens by address"
me sh -c 'curl -sN -m 3 http://localhost:8097/events -H "Host: '"$id"'.local"' | grep -m1 -o '"name": "[^"]*"' || true
me journalctl --user -u spotify-speaker-web -o cat --no-pager | grep "announced $id.local at $ip"
if command -v avahi-resolve >/dev/null; then
  timeout 10 avahi-resolve -4 -n "$id.local" | grep -F "$ip"
  ok "another machine finds the .local name"
fi
errors=$(me journalctl --user -u wireplumber -o cat --no-pager | grep -iE 'spotify-speaker.conf|parse|syntax|failed to load' || true)
[ -z "$errors" ] || { echo "$errors"; exit 1; }
ok "WirePlumber $(me wireplumber --version | grep -o '[0-9]\.[0-9.]*' | head -1) accepts the audio settings"
again=$(me ./install.sh </dev/null 2>&1)
[ -z "$again" ] || { echo "second run was not quiet: $again"; exit 1; }
ok "a second run changes nothing"
echo "PASSED $image"

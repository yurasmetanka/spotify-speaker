#!/bin/sh
# Installs the current build of Spotify Soloist. Builds expire 90 days after their build date.
set -eu
case $(uname -m) in
  x86_64) arch=x86_64 ;;
  aarch64) arch=arm64 ;;
  armv7l) arch=arm32 ;;
  *) echo "Spotify has no player for $(uname -m)" >&2; exit 1 ;;
esac
lib=$HOME/.local/lib/soloist
curl -fsSL --retry 5 --retry-delay 30 -o s.tgz "https://soloist-builds.spotifycdn.com/soloist_release_$arch.tar.gz"
tar -xzf s.tgz --no-same-owner soloist
./soloist --version
install -m 755 soloist "$lib/soloist.new"
mv -f "$lib/soloist.new" "$lib/soloist"
systemctl --user try-restart spotify-speaker.service

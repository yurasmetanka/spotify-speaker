#!/bin/sh
# Runs before the player starts. If a helper asked for it, deletes the Spotify login and everything the
# player stored about that account. Keeps the API key, the speaker's identity and the history.
set -eu
data=${1:?data folder}
[ -e "$data/forget-login" ] || exit 0
rm -rf "$data/cache" "$data/settings"
rm "$data/forget-login"
echo "the guest's login is deleted"

"""Whose Spotify login the player has: the owner's or a guest's. Used by both helpers.

Soloist keeps one login. Whoever picks the speaker on the home network replaces it, and then stays
signed in and can use the speaker from anywhere. It has no command to sign out, and only its log says
who is signed in. So a guest is removed by deleting the login while the player restarts.

DATA/owners lists the accounts that are not guests, one per line. The first login creates it.
"""
import os, re, subprocess

UNIT = "spotify-speaker.service"
LINE = r"^[0-9-]+ [0-9:.]+: (logged in as [^ ]+|logged out|waiting for login .*)$"


def user():
    """The account that is signed in, or None (nobody, or unknown)."""
    out = subprocess.run(["journalctl", "--user", "-u", UNIT, "-o", "cat", "-n", "1", "--no-pager", "-g", LINE],
                         capture_output=True, text=True, timeout=20).stdout
    m = re.search(r": logged in as (\S+)$", out.strip())
    return m[1] if m else None


def owners(data):
    try:
        with open(os.path.join(data, "owners")) as f:
            return f.read().split()
    except FileNotFoundError:
        return []


def is_guest(data):
    """Only if sure: an unknown account, or no owner yet, is not a guest."""
    known = owners(data)
    return bool(known) and (user() or known[0]) not in known


def first_owner(data):
    """The first account that signs in owns the speaker. Returns whether that was now."""
    if owners(data) or not (who := user()):
        return False
    with open(os.path.join(data, "owners"), "w") as f:
        f.write(who + "\n")
    return True


def forget(data):
    """Restart the player; forget-login.sh deletes the login before it starts again."""
    with open(os.path.join(data, "forget-login"), "w"):
        pass
    # not waiting: this also restarts the helper that asks for it
    subprocess.run(["systemctl", "--user", "restart", "--no-block", UNIT], timeout=10, check=True)

#!/usr/bin/python3
"""The speaker's buttons and guests: the real volume-sync.py and web.py with a fake player and BlueZ.

Needs dbus-daemon and python3-gi. Runs on its own message bus, with a fake log and a
fake systemctl: never touches the real speaker or player.
"""
import json, os, pathlib, shutil, subprocess, sys, tempfile, time
import urllib.error, urllib.request
import gi
gi.require_version("Gio", "2.0")
from gi.repository import Gio, GLib

ROOT = pathlib.Path(__file__).resolve().parent.parent
MAC = "00:00:00:00:00:01"
DEV = "/org/bluez/hci0/dev_" + MAC.replace(":", "_")
PLAYER = "org.mpris.MediaPlayer2.Player"
tmp = pathlib.Path(tempfile.mkdtemp(prefix="spotify-speaker-buttons-"))
players, statuses = [], []       # what the helper registered, what it reported
WEB = "http://127.0.0.1:18098"
# the log says who is signed in; a restart runs the same script as the real unit does
JOURNALCTL = """#!/usr/bin/python3
import json, sys
if "logged in as" in " ".join(sys.argv):
    user = json.load(open("{data}/fake.json"))["user"]
    print("2027-01-01 20:00:00.123:", "logged in as " + user if user else 'waiting for login x')
"""
SYSTEMCTL = """#!/bin/sh
echo "$*" >>"{data}/systemctl.log"
sh "{player}/forget-login.sh" "{data}" >/dev/null
[ -e "{data}/settings" ] || "{player}/soloist" ctl -D "{data}" login
"""


def on_bluez(_c, sender, _p, _i, method, args, call):
    if method == "GetManagedObjects":
        call.return_value(GLib.Variant("(a{oa{sa{sv}}})", (
            {DEV: {"org.bluez.Device1": {"Connected": GLib.Variant("b", True)}}},)))
    else:
        path, props = args.unpack()
        players.append((sender, path, props))
        statuses.append(props["PlaybackStatus"])
        call.return_value(None)


def start_bluez():
    """A new connection each time, like a restarted daemon."""
    c = Gio.DBusConnection.new_for_address_sync(
        address, Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION)
    for path, iface, method in (
            ("/", "org.freedesktop.DBus.ObjectManager",
             '<method name="GetManagedObjects"><arg type="a{oa{sa{sv}}}" direction="out"/></method>'),
            ("/org/bluez/hci0", "org.bluez.Media1",
             '<method name="RegisterPlayer"><arg type="o" direction="in"/><arg type="a{sv}" direction="in"/></method>')):
        node = Gio.DBusNodeInfo.new_for_xml(f'<node><interface name="{iface}">{method}</interface></node>')
        c.register_object(path, node.interfaces[0], on_bluez)
    c.signal_subscribe(None, "org.freedesktop.DBus.Properties", "PropertiesChanged", None, PLAYER,
                       Gio.DBusSignalFlags.NONE,
                       lambda *a: statuses.append(a[5].unpack()[1]["PlaybackStatus"]))
    Gio.bus_own_name_on_connection(c, "org.bluez", Gio.BusNameOwnerFlags.NONE, None, None)
    return c


def wait(what, check, seconds=10):
    end = time.time() + seconds
    while time.time() < end:
        while GLib.MainContext.default().iteration(False):
            pass
        if check():
            print("ok  ", what)
            return
        time.sleep(0.02)
    raise AssertionError(f"{what}: statuses {statuses}, commands {commands()}")


def commands():
    path = tmp / "data/commands.log"
    return [l for l in path.read_text().splitlines() if not l.startswith("volume")] if path.exists() else []


def ctl(*args):
    subprocess.run([tmp / "player/soloist", "ctl", "-D", tmp / "data", *args], check=True)


def lines(name):
    path = tmp / "data" / name
    return path.read_text().splitlines() if path.exists() else []


def sign_in(user):
    for d in ("cache", "settings/Users"):
        (tmp / "data" / d).mkdir(parents=True, exist_ok=True)
        (tmp / "data" / d / user).touch()
    ctl("login", user)


def signed_out():
    return not any((tmp / "data" / d).exists() for d in ("cache", "settings", "forget-login")) and \
        json.loads((tmp / "data/fake.json").read_text())["user"] is None


def page_guest():
    with urllib.request.urlopen(WEB + "/events", timeout=5) as r:
        r.readline()
        return json.loads(r.readline()[6:])["guest"]


def page_forget():
    req = urllib.request.Request(WEB + "/do", b'{"do": "forget"}', {"X-Speaker": "1"})
    try:
        return urllib.request.urlopen(req, timeout=10).status
    except urllib.error.HTTPError as e:
        return e.code


def stays(what, check, seconds):
    end = time.time() + seconds
    while time.time() < end:
        assert check(), what
        time.sleep(0.1)
    print("ok  ", what)


def press(button):
    sender, path, _ = players[-1]
    bluez.call(sender, path, PLAYER, button, None, None, Gio.DBusCallFlags.NONE, 5000, None, None)


dbus = helper = web = None
try:
    shutil.copytree(ROOT / "player", tmp / "player")
    shutil.copy(ROOT / "tests/fake_soloist.py", tmp / "player/soloist")
    os.chmod(tmp / "player/soloist", 0o755)
    (tmp / "data/history").mkdir(parents=True)
    (tmp / "data/credentials").mkdir()
    (tmp / "data/credentials/api_key").write_text("key")
    sync = tmp / "player/volume-sync.py"
    text = sync.read_text()
    assert "FORGET = 600 " in text
    sync.write_text(text.replace("FORGET = 600 ", "FORGET = 3 "))
    (tmp / "bin").mkdir()
    for name, script in (("journalctl", JOURNALCTL), ("systemctl", SYSTEMCTL)):
        (tmp / "bin" / name).write_text(script.replace("{data}", str(tmp / "data")).replace("{player}", str(tmp / "player")))
        (tmp / "bin" / name).chmod(0o755)
    dbus = subprocess.Popen(["dbus-daemon", "--session", "--nofork", "--print-address"],
                            stdout=subprocess.PIPE, text=True)
    address = dbus.stdout.readline().strip()
    bluez = start_bluez()
    wait("fake BlueZ", lambda: bluez.call_sync(
        "org.freedesktop.DBus", "/", "org.freedesktop.DBus", "NameHasOwner", GLib.Variant("(s)", ("org.bluez",)),
        None, Gio.DBusCallFlags.NONE, 5000, None).unpack()[0])
    env = {**os.environ, "DBUS_SYSTEM_BUS_ADDRESS": address, "PATH": f"{tmp}/bin:{os.environ['PATH']}"}
    sign_in("owner")
    (tmp / "data/commands.log").unlink()
    helper = subprocess.Popen([sys.executable, "-I", sync, MAC, tmp / "data"], env=env)
    wait("the helper registers a player", lambda: players)
    props = players[0][2]
    assert all(props[k] is True for k in ("CanControl", "CanPlay", "CanPause", "CanGoNext", "CanGoPrevious")), props

    press("Play")
    press("Next")
    wait("still answering", lambda: helper.poll() is None)
    time.sleep(0.5)
    assert commands() == [], commands()
    print("ok   buttons never touch playback on other devices")

    ctl("activate")
    wait("the speaker hears: paused", lambda: statuses[-1] == "Paused")
    press("Play")
    wait("play", lambda: commands() == ["activate", "play"])
    wait("the speaker hears: playing", lambda: statuses[-1] == "Playing")
    press("Next")
    wait("next", lambda: commands()[2:] == ["next"])
    press("Previous")
    wait("previous", lambda: commands()[3:] == ["prev"])
    press("Pause")
    wait("pause", lambda: commands()[4:] == ["pause"])
    wait("the speaker hears: paused", lambda: statuses[-1] == "Paused")
    ctl("play")
    wait("the speaker hears about other controls too", lambda: statuses[-1] == "Playing")

    bluez.close_sync(None)
    bluez = start_bluez()
    wait("registers again after a BlueZ restart", lambda: len(players) == 2 and statuses[-1] == "Playing")
    press("Pause")
    wait("and the buttons still work", lambda: commands()[-1] == "pause")

    wait("the first account owns the speaker", lambda: lines("owners") == ["owner"])
    before = len(commands())
    stays("the owner's pause never ends", lambda: not lines("systemctl.log") and len(commands()) == before, 5)
    web = subprocess.Popen([sys.executable, "-I", tmp / "player/web.py", "127.0.0.1:18098", "127.0.0.1", MAC,
                            tmp / "data", "Test", "lo"], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(3)
    assert page_guest() is False and page_forget() == 409 and not signed_out()
    print("ok   the page cannot sign out the owner")

    sign_in("visitor")
    wait("the page shows a guest", page_guest)
    ctl("activate")
    ctl("play")
    stays("a guest's music is never cut off", lambda: not lines("systemctl.log"), 5)
    ctl("pause")
    wait("a guest is forgotten after a pause", signed_out)
    assert lines("systemctl.log") == ["--user restart --no-block spotify-speaker.service"], lines("systemctl.log")
    assert lines("credentials/api_key") == ["key"] and (tmp / "data/history").exists()
    print("ok   the key and the history stay")
    wait("the page shows no guest", lambda: not page_guest())
    stays("nobody signed in: no more restarts", lambda: len(lines("systemctl.log")) == 1, 5)

    sign_in("visitor")
    wait("a guest who never plays is forgotten too", signed_out)
    sign_in("visitor")
    ctl("activate")
    ctl("play")
    wait("the page shows a guest again", page_guest)
    assert page_forget() == 200 and signed_out()
    print("ok   the page removes a guest while music plays")
    sign_in("owner")
    stays("the owner comes back and stays", lambda: not signed_out(), 5)
    assert lines("owners") == ["owner"] and len(lines("systemctl.log")) == 3
    print("PASSED")
finally:
    for p in (web, helper, dbus):
        if p:
            p.kill()
    shutil.rmtree(tmp, ignore_errors=True)

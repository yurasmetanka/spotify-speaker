#!/usr/bin/python3
"""The speaker's buttons: the real volume-sync.py with a fake player and a fake BlueZ.

Needs dbus-daemon and python3-gi. Runs on its own message bus: never touches the real speaker.
"""
import json, os, pathlib, shutil, subprocess, sys, tempfile, time
import gi
gi.require_version("Gio", "2.0")
from gi.repository import Gio, GLib

ROOT = pathlib.Path(__file__).resolve().parent.parent
MAC = "00:00:00:00:00:01"
DEV = "/org/bluez/hci0/dev_" + MAC.replace(":", "_")
PLAYER = "org.mpris.MediaPlayer2.Player"
tmp = pathlib.Path(tempfile.mkdtemp(prefix="spotify-speaker-buttons-"))
players, statuses = [], []       # what the helper registered, what it reported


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


def press(button):
    sender, path, _ = players[-1]
    bluez.call(sender, path, PLAYER, button, None, None, Gio.DBusCallFlags.NONE, 5000, None, None)


dbus = helper = None
try:
    shutil.copytree(ROOT / "player", tmp / "player")
    shutil.copy(ROOT / "tests/fake_soloist.py", tmp / "player/soloist")
    os.chmod(tmp / "player/soloist", 0o755)
    (tmp / "data").mkdir()
    dbus = subprocess.Popen(["dbus-daemon", "--session", "--nofork", "--print-address"],
                            stdout=subprocess.PIPE, text=True)
    address = dbus.stdout.readline().strip()
    bluez = start_bluez()
    wait("fake BlueZ", lambda: bluez.call_sync(
        "org.freedesktop.DBus", "/", "org.freedesktop.DBus", "NameHasOwner", GLib.Variant("(s)", ("org.bluez",)),
        None, Gio.DBusCallFlags.NONE, 5000, None).unpack()[0])
    helper = subprocess.Popen([sys.executable, "-I", tmp / "player/volume-sync.py", MAC, tmp / "data"],
                              env={**os.environ, "DBUS_SYSTEM_BUS_ADDRESS": address})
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
    print("PASSED")
finally:
    for p in (helper, dbus):
        if p:
            p.kill()
    shutil.rmtree(tmp, ignore_errors=True)

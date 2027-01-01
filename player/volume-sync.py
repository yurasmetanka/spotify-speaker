#!/usr/bin/python3
"""One volume: Spotify's slider <-> the Bluetooth speaker's own level. Also the speaker's buttons.

Soloist runs with --volume-passthrough, so it only reports the slider. This helper puts the
slider's value on the speaker, and the speaker's value (its knob) on the slider. When Spotify
starts using the player, the speaker's level wins, so playback never starts with a jump.

It also connects the speaker on demand. The speaker hangs up after about 10 minutes without
music and may then sleep: nothing reconnects it until someone selects this player in Spotify or
presses play. Playback is held until the speaker is ready, so the start of a song is not lost.

The speaker's play/pause and skip buttons reach Spotify through a media player registered with BlueZ.
Without one, BlueZ types them on a virtual keyboard that nothing reads on a server. The speaker is
told whether music plays: its play/pause button needs that to know which of the two to send.

A guest who picked the speaker stays signed in and could use it from anywhere after leaving. So the
player forgets a guest who has not played here for FORGET seconds. The owner is never signed out.
"""
import json, os, subprocess, sys, time
import gi
gi.require_version("Gio", "2.0")
from gi.repository import Gio, GLib
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import accounts

MAC, DATA = sys.argv[1], sys.argv[2]
SOLOIST = os.path.join(os.path.dirname(os.path.abspath(__file__)), "soloist")
DEV = "/dev_" + MAC.replace(":", "_")
SINK = "bluez_output." + MAC.replace(":", "_")
TRANSPORT = "org.bluez.MediaTransport1"
DEVICE = "org.bluez.Device1"
FORGET = 600     # s without music after which a guest is signed out
TRIES = 4        # connection attempts per request; then playback stays paused
GRACE = 2.5      # s after activation in which Spotify's own level is ignored
ECHO = 1.5       # s in which a reply to our own change is not a new change
PLAYER = "org.mpris.MediaPlayer2.Player"
PLAYER_PATH = "/spotify_speaker/player"
BUTTONS = {"Play": "play", "Pause": "pause", "Stop": "pause", "Next": "next", "Previous": "prev"}

speaker = None                   # last known speaker level, percent
wanted = None                    # slider value waiting to be applied
grace_until = 0.0
sent_speaker = sent_slider = (None, 0.0)
push_timer = 0
idle_timer = 0
active = playing = False         # Spotify uses this player / is playing on it
linked = connecting = held = False   # speaker connected / attempt running / playback waits for it
told = None                          # playback status the speaker knows


def log(*a):
    print(*a, flush=True)


def is_echo(sent, value, slack):
    return sent[0] is not None and time.monotonic() - sent[1] < ECHO and abs(sent[0] - value) <= slack


def sink():
    """The speaker's PipeWire node id and level in percent, or (None, None)."""
    out = subprocess.run(["pw-dump"], capture_output=True, text=True, timeout=5).stdout
    # pw-dump may append a second array when something changes while it runs
    for o in json.JSONDecoder().raw_decode(out.lstrip() or "[]")[0]:
        if o.get("type") == "PipeWire:Interface:Node":
            if str(o["info"]["props"].get("node.name", "")).startswith(SINK):
                props = (o["info"].get("params", {}).get("Props") or [{}])[0]
                levels = props.get("channelVolumes") or []
                level = round(max(levels) ** (1 / 3) * 100) if levels else None
                return str(o["id"]), level
    return None, None


def ctl(*args):
    return subprocess.run([SOLOIST, "ctl", "-D", DATA, *args],
                          capture_output=True, text=True, timeout=5)


def connect_speaker(attempt=1):
    """Connect the speaker, unless it is connected or an attempt is already running."""
    global connecting
    if linked or (connecting and attempt == 1):
        return False
    if not active:               # Spotify moved on while we were trying
        connecting = False
        return False
    connecting = True
    log(f"connecting the speaker (attempt {attempt})")

    def done(b, result):
        global connecting, held
        try:
            b.call_finish(result)
            connecting = False
        except GLib.Error as e:
            log("speaker did not connect:", e.message)
            if attempt < TRIES:
                GLib.timeout_add_seconds(3, connect_speaker, attempt + 1)
            else:
                connecting = held = False
                log("giving up until the player is selected or play is pressed again")

    bus.call("org.bluez", "/org/bluez/hci0" + DEV, DEVICE, "Connect", None, None,
             Gio.DBusCallFlags.NONE, 30000, None, done)
    return False


def hold_playback():
    global held
    if not active:
        return
    held = True
    ctl("pause")
    log("playback waits for the speaker")


def on_linked(now):
    global linked
    if now == linked:
        return
    linked = now
    log("speaker connected" if now else "speaker disconnected")
    if now:
        GLib.timeout_add(250, speaker_ready, [60])
    elif playing:                # lost while music was playing
        hold_playback()
        connect_speaker()


def speaker_ready(left):
    """Once the speaker's output exists: make sure it is not muted, then release playback."""
    global held
    if not linked:
        return False
    try:
        node, _ = sink()
        if node is None:
            left[0] -= 1
            if left[0] > 0:
                return True      # up to 15 s
            log("the speaker connected without an audio output")
        else:
            subprocess.run(["wpctl", "set-mute", node, "0"], timeout=5)
            if held and active:
                time.sleep(0.5)  # let PipeWire move the stream to the speaker
                ctl("play")
                log("playback released")
    except (subprocess.SubprocessError, ValueError) as e:
        log("could not prepare the speaker:", e)
    held = False
    return False


def watch_idle(restart=False):
    """Count down to forgetting a guest while nothing plays here. Only music stops the countdown:
    what the guest does on other devices must not keep them signed in."""
    global idle_timer
    if idle_timer and (playing or restart):
        GLib.source_remove(idle_timer)
        idle_timer = 0
    if not playing and not idle_timer:
        idle_timer = GLib.timeout_add_seconds(FORGET, forget_guest)


def forget_guest():
    global idle_timer
    idle_timer = 0
    try:
        if not accounts.is_guest(DATA):
            return False         # the next event starts a new countdown
        out = ctl("now", "--json").stdout      # ask the player itself: never cut off music
        now = json.loads(out) if out.strip() else {}
        if not now.get("is_active") or now.get("status") == "paused":
            log("a guest has not played for long: signing them out")
            accounts.forget(DATA)
    except (subprocess.SubprocessError, OSError, ValueError) as e:
        log("could not sign out the guest:", e)
    watch_idle()                 # not done: try again later
    return False


def on_login():
    try:
        if accounts.first_owner(DATA):
            log("the account that is signed in now owns the speaker")
    except (subprocess.SubprocessError, OSError) as e:
        log("could not check the account:", e)
    return False


def on_active(now):
    global active, playing, held
    active = now
    if now:
        start_grace()
        connect_speaker()
    else:
        playing = held = False
    watch_idle()


def on_status(status):
    global playing
    # Soloist also reports, and "ctl" also controls, playback on the account's other devices.
    # Never touch those: act only while this player is the active one.
    playing = active and status == "playing"
    watch_idle()
    if playing and not linked:
        hold_playback()
        connect_speaker()


def apply_to_speaker():
    global wanted, sent_speaker, speaker
    value, wanted = wanted, None
    try:
        node, _ = sink()
        if node and value is not None:
            sent_speaker = (value, time.monotonic())
            subprocess.run(["wpctl", "set-volume", node, f"{value / 100:.2f}"], timeout=5, check=True)
            speaker = value
            log(f"slider -> speaker {value}%")
    except (subprocess.SubprocessError, ValueError) as e:
        log("could not set the speaker:", e)
    return False


def push_to_slider():
    global push_timer, sent_slider, speaker
    push_timer = 0
    try:                         # WirePlumber may restore the level after a reconnect
        speaker = next((v for v in [sink()[1]] if v is not None), speaker)
    except (subprocess.SubprocessError, ValueError):
        pass
    if active and speaker is not None:
        sent_slider = (speaker, time.monotonic())
        r = ctl("volume", str(speaker))
        log(f"speaker -> slider {speaker}%" + ("" if r.returncode == 0 else " (player not ready)"))
    return False


def schedule_push(ms=250):
    global push_timer
    if push_timer:
        GLib.source_remove(push_timer)
    push_timer = GLib.timeout_add(ms, push_to_slider)


def start_grace():
    global grace_until
    grace_until = time.monotonic() + GRACE
    schedule_push(50)
    GLib.timeout_add(int(GRACE * 1000) - 300, lambda: schedule_push(50))


def on_slider(value):
    global wanted
    if not active:
        return                   # another device's volume
    if time.monotonic() < grace_until or is_echo(sent_slider, value, 7):
        return                   # 7: the slider only has 16 steps
    if speaker is not None and value == speaker:
        return
    if wanted is None:
        GLib.timeout_add(60, apply_to_speaker)
    wanted = value


def on_speaker(raw):
    global speaker
    value = round(raw * 100 / 127)
    if is_echo(sent_speaker, value, 2):
        return
    if value != speaker:
        speaker = value
        schedule_push()


def on_transport(_c, _s, path, _i, _sig, params):
    iface, changed, _ = params.unpack()
    if iface == TRANSPORT and DEV in path and "Volume" in changed:
        on_speaker(changed["Volume"])


def on_device(_c, _s, _path, _i, _sig, params):
    changed = params.unpack()[1]
    if "Connected" in changed:
        on_linked(changed["Connected"])


def on_added(_c, _s, _p, _i, _sig, params):
    path, ifaces = params.unpack()
    if DEV in path and "Volume" in ifaces.get(TRANSPORT, {}):
        on_speaker(ifaces[TRANSPORT]["Volume"])
        for seconds in (4, 12):
            GLib.timeout_add_seconds(seconds, schedule_push_once)


def schedule_push_once():
    schedule_push()
    return False


def playback_status():
    return "Playing" if playing else "Paused" if active else "Stopped"


def tell_speaker():
    global told
    if told is not None and told != playback_status():
        told = playback_status()
        bus.emit_signal(None, PLAYER_PATH, "org.freedesktop.DBus.Properties", "PropertiesChanged",
                        GLib.Variant("(sa{sv}as)", (PLAYER, {"PlaybackStatus": GLib.Variant("s", told)}, [])))


def register_player(tries=10):
    """Offer BlueZ our player, so that it gets the speaker's buttons."""
    global told
    told = playback_status()
    props = {"PlaybackStatus": GLib.Variant("s", told)}
    for can in ("CanControl", "CanPlay", "CanPause", "CanGoNext", "CanGoPrevious"):
        props[can] = GLib.Variant("b", True)

    def done(b, result):
        try:
            b.call_finish(result)
            log("speaker buttons ready")
        except GLib.Error as e:
            if tries > 1:        # just started: the adapter shows up a little later
                GLib.timeout_add_seconds(3, register_player, tries - 1)
            else:
                log("the speaker's buttons will not work:", e.message)

    bus.call("org.bluez", "/org/bluez/hci0", "org.bluez.Media1", "RegisterPlayer",
             GLib.Variant("(oa{sv})", (PLAYER_PATH, props)), None, Gio.DBusCallFlags.NONE, 5000, None, done)
    return False


def on_button(_c, _s, _p, _i, method, _args, call):
    global held
    call.return_value(None)
    if not active:               # Spotify plays elsewhere or not at all: not ours to control
        log(f"button {method}: ignored, Spotify is not using the speaker")
        return
    if BUTTONS[method] == "pause":
        held = False             # don't resume by ourselves after this
    try:
        ok = ctl(BUTTONS[method]).returncode == 0
        log(f"button {method}" + ("" if ok else " (player not ready)"))
    except subprocess.SubprocessError as e:
        log(f"button {method} failed:", e)


def start_trace():
    p = subprocess.Popen([SOLOIST, "ctl", "-D", DATA, "trace"], stdout=subprocess.PIPE,
                         stderr=subprocess.DEVNULL)
    os.set_blocking(p.stdout.fileno(), False)
    buf = bytearray()
    start_grace()

    def readable(fd, cond):
        global active, playing
        try:
            data = os.read(fd, 65536)
        except BlockingIOError:
            return True
        if not data:
            p.wait()
            GLib.timeout_add_seconds(2, start_trace)
            return False
        buf.extend(data)
        while b"\n" in buf:
            line, _, rest = bytes(buf).partition(b"\n")
            buf[:] = rest
            try:
                ev = json.loads(line[line.index(b"{"):])
            except ValueError:
                continue
            kind = ev.get("type")
            if kind == "device_changed":
                on_active(bool(ev.get("is_active")))
            elif kind == "auth_state":     # sent first: the state we joined, not a request
                active = bool(ev.get("is_active"))
                playing = playing and active
                watch_idle(restart=True)       # also sent when someone else signs in
                if ev.get("logged_in"):
                    GLib.timeout_add_seconds(1, on_login)   # the log line may come a little later
            elif kind == "playback_state":
                now = active and ev.get("status") == "playing"
                if now != playing:         # the first one tells what was going on before us
                    playing = now
                    watch_idle()
            elif kind == "playback_changed":
                on_status(ev.get("status"))
            elif kind == "volume_changed" and isinstance(ev.get("volume"), int):
                on_slider(ev["volume"])
            tell_speaker()
        return True

    GLib.io_add_watch(p.stdout.fileno(), GLib.IOCondition.IN | GLib.IOCondition.HUP, readable)
    return False


bus = Gio.bus_get_sync(Gio.BusType.SYSTEM)
bus.signal_subscribe("org.bluez", "org.freedesktop.DBus.Properties", "PropertiesChanged", None,
                     TRANSPORT, Gio.DBusSignalFlags.NONE, on_transport)
bus.signal_subscribe("org.bluez", "org.freedesktop.DBus.Properties", "PropertiesChanged",
                     "/org/bluez/hci0" + DEV, DEVICE, Gio.DBusSignalFlags.NONE, on_device)
bus.signal_subscribe("org.bluez", "org.freedesktop.DBus.ObjectManager", "InterfacesAdded", "/",
                     None, Gio.DBusSignalFlags.NONE, on_added)
objs = bus.call_sync("org.bluez", "/", "org.freedesktop.DBus.ObjectManager", "GetManagedObjects",
                     None, None, Gio.DBusCallFlags.NONE, 5000, None).unpack()[0]
for path, ifaces in objs.items():
    if DEV in path and "Volume" in ifaces.get(TRANSPORT, {}):
        speaker = round(ifaces[TRANSPORT]["Volume"] * 100 / 127)
    if path.endswith(DEV):
        linked = bool(ifaces.get(DEVICE, {}).get("Connected"))
bus.register_object(PLAYER_PATH, Gio.DBusNodeInfo.new_for_xml(
    f'<node><interface name="{PLAYER}">' + "".join(f'<method name="{m}"/>' for m in BUTTONS) +
    "</interface></node>").interfaces[0], on_button)
# also runs when BlueZ comes back after a restart
Gio.bus_watch_name_on_connection(bus, "org.bluez", Gio.BusNameWatcherFlags.NONE,
                                 lambda *_: register_player(), None)
log("speaker level now:", speaker, "- connected" if linked else "- not connected")
start_trace()
GLib.MainLoop().run()

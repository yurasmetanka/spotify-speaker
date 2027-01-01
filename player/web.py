#!/usr/bin/python3
"""Web page for the Spotify player on the speaker: now playing, controls, history.

Follows "soloist ctl trace", keeps a listening history in SQLite and serves web/index.html.
Usage: web.py ADDR:PORT HOSTNAMES SPEAKER_MAC DATA_DIR DEVICE_NAME INTERFACE

HOSTNAMES is one or more names, separated by spaces. Names ending in .local are announced on
INTERFACE through Avahi (mDNS); others need DNS.

Soloist also reports, and "ctl" also controls, playback on the account's other devices. The page
shows, records and controls playback only while this player is the active device.
"""
import fcntl, ipaddress, json, os, queue, re, socket, sqlite3, struct, subprocess, sys, threading, time
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import gi
gi.require_version("Gio", "2.0")
from gi.repository import Gio, GLib
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import accounts

ADDR, HOSTS, MAC, DATA, NAME, IFACE = sys.argv[1:7]
HOSTS = HOSTS.lower().split()
HERE = os.path.dirname(os.path.abspath(__file__))
SOLOIST = os.path.join(HERE, "soloist")
DB = os.path.join(DATA, "history", "history.db")
DEV = "/org/bluez/hci0/dev_" + MAC.replace(":", "_")
UNIT = accounts.UNIT
COUNTS = 30                      # s of listening that make a play
URI = re.compile(r"spotify:(track|episode):[A-Za-z0-9]{22}")
PLAYABLE = re.compile(r"spotify:(track|episode|album|playlist):[A-Za-z0-9]{22}")
COVER = "https://i.scdn.co/image/"

lock = threading.RLock()
listeners = set()
state = {"active": False, "status": "paused", "item": None, "position": None, "volume": None,
         "shuffle": False, "repeat": "off", "quality": None, "context": None}
speaker = {"connected": None, "since": None}
upnext, expires = [], None
guest = False                    # a guest is signed in to the player
cur, last_tick = None, 0.0       # the play being recorded


def log(*a):
    print(*a, flush=True)


def ctl(*args, timeout=6):
    return subprocess.run([SOLOIST, "ctl", "-D", DATA, *args], capture_output=True, text=True,
                          timeout=timeout)


# ---------------------------------------------------------------- history

def db():
    c = sqlite3.connect(DB, timeout=10)
    c.row_factory = sqlite3.Row
    return c


def save(p):
    with lock, db() as c:
        if p.get("id") is None:
            p["id"] = c.execute("INSERT INTO plays(started) VALUES(?)", (p["started"],)).lastrowid
        c.execute("UPDATE plays SET ended=?,uri=?,title=?,artists=?,album=?,cover=?,duration=?,"
                  "context=?,listened=? WHERE id=?",
                  (p["ended"], p["uri"], p["title"], p["artists"], p.get("album"), p.get("cover"),
                   p.get("duration"), p.get("context"), round(p["listened"], 1), p["id"]))


def backfill():
    """First start: rebuild the history from the player's own log."""
    out = subprocess.run(["journalctl", "--user", "-u", UNIT, "-o", "cat", "--no-pager"],
                         capture_output=True, text=True, timeout=60).stdout
    pat = re.compile(r'^(\S+ \S+): (playing|paused) (spotify:\S+) "(.*)" by "(.*)" \[(\d+):(\d+) / (\d+):(\d+)\]$')
    head = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\.\d+): (.*)$")
    play, playing, before, n = None, False, 0.0, 0
    for line in out.splitlines():
        h = head.match(line)
        if not h:
            continue
        now = datetime.strptime(h[1], "%Y-%m-%d %H:%M:%S.%f").timestamp()
        if play and playing:     # while it plays, the player logs every 10 s
            play["listened"] += min(max(now - before, 0), 12)
            play["ended"] = now
        before, m = now, pat.match(line)
        if not m:
            if not h[2].startswith("volume changed"):
                playing = False
            continue
        playing = m[2] == "playing"
        if not play or play["uri"] != m[3]:
            if play and play["listened"] >= 5:
                save(play); n += 1
            play = {"started": now, "ended": now, "uri": m[3], "title": m[4], "artists": m[5],
                    "duration": (int(m[8]) * 60 + int(m[9])) * 1000, "listened": 0.0}
    if play and play["listened"] >= 5:
        save(play); n += 1
    log(f"history rebuilt from the log: {n} entries")


def fill_covers():
    """Tracks from the old log have no cover: ask Spotify's public oEmbed service once."""
    with db() as c:
        uris = [r[0] for r in c.execute("SELECT DISTINCT uri FROM plays WHERE cover IS NULL")]
    for uri in uris:
        if not URI.fullmatch(uri):
            continue
        kind, ident = uri.split(":")[1:]
        try:
            out = subprocess.run(["curl", "-fsS", "-m", "8", "-G", "https://open.spotify.com/oembed",
                                  "--data-urlencode", f"url=https://open.spotify.com/{kind}/{ident}"],
                                 capture_output=True, text=True, timeout=12).stdout
            m = re.search(r"/image/([0-9a-f]{40})$", json.loads(out).get("thumbnail_url") or "")
        except (ValueError, subprocess.SubprocessError):
            continue
        if m:
            with lock, db() as c:
                c.execute("UPDATE plays SET cover=? WHERE uri=? AND cover IS NULL", (COVER + m[1], uri))
        time.sleep(0.3)


def tick():
    """Add the time since the last tick to the current play."""
    global last_tick
    now = time.time()
    if cur and state["active"] and state["status"] == "playing":
        cur["listened"] += min(max(now - last_tick, 0), 30)
        cur["ended"] = now
    last_tick = now


def finish():
    global cur
    if cur and cur["listened"] >= 5:
        save(cur)
        threading.Thread(target=broadcast, args=("stats",), daemon=True).start()
    cur = None


def begin():
    """Start recording the current item, or carry on after a restart of this service."""
    global cur
    i = state["item"]
    cur = {"id": None, "started": time.time(), "ended": time.time(), "listened": 0.0, "uri": i["uri"],
           "title": i["title"], "artists": ", ".join(i["artists"]), "album": i["album"],
           "cover": i["cover"], "duration": i["duration"], "context": state["context"]}
    with db() as c:
        r = c.execute("SELECT * FROM plays ORDER BY started DESC LIMIT 1").fetchone()
    if r and r["uri"] == cur["uri"] and time.time() - r["ended"] < 60 and \
            r["listened"] * 1000 < (r["duration"] or 0) - 5000:
        cur.update(id=r["id"], started=r["started"], listened=r["listened"])


def stats():
    today = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
    days = [today - timedelta(days=n) for n in range(13, -1, -1)]
    q = {}
    with lock:
        tick()
        if cur and cur["listened"] >= 5:
            save(cur)
    with db() as c:
        def rows(sql, *a):
            return [dict(r) for r in c.execute(sql, a)]
        q["days"] = []
        for d in days:
            s = c.execute("SELECT COALESCE(SUM(listened),0) FROM plays WHERE started>=? AND started<?",
                          (d.timestamp(), (d + timedelta(days=1)).timestamp())).fetchone()[0]
            q["days"].append({"date": d.strftime("%Y-%m-%d"), "seconds": round(s)})
        hours = [0.0] * 24
        for r in c.execute("SELECT started, listened FROM plays"):
            hours[datetime.fromtimestamp(r[0]).hour] += r[1]
        q["hours"] = [round(h) for h in hours]
        q["total"] = rows("SELECT COALESCE(SUM(listened),0) seconds, COALESCE(SUM(listened>=?),0) plays,"
                          " COUNT(DISTINCT CASE WHEN listened>=? THEN uri END) tracks,"
                          " MIN(started) since FROM plays", COUNTS, COUNTS)[0]
        q["artists"] = rows("SELECT artists name, SUM(listened) seconds, SUM(listened>=?) plays,"
                            " MAX(cover) cover FROM plays GROUP BY artists ORDER BY seconds DESC LIMIT 6",
                            COUNTS)
        q["tracks"] = rows("SELECT uri, title, artists, MAX(cover) cover, SUM(listened>=?) plays,"
                           " SUM(listened) seconds FROM plays GROUP BY uri HAVING plays>0"
                           " ORDER BY plays DESC, seconds DESC LIMIT 6", COUNTS)
        q["recent"] = rows("SELECT uri, title, artists, album, cover, started, listened, duration"
                           " FROM plays ORDER BY started DESC LIMIT 12")
    return q


# ---------------------------------------------------------------- live state

def snapshot():
    s = {"name": NAME, "active": state["active"], "speaker": speaker, "guest": guest, "expires": expires, "now": time.time() * 1000}
    if state["active"]:          # what plays on other devices stays private
        s.update({k: v for k, v in state.items() if k != "active"}, queue=upnext)
    return s


def broadcast(kind="state"):
    msg = f"event: {kind}\ndata: {json.dumps(snapshot() if kind == 'state' else stats())}\n\n".encode()
    with lock:
        for q in list(listeners):
            try:
                q.put_nowait(msg)
            except queue.Full:
                listeners.discard(q)


def name(x):
    return (((x or {}).get("decorations") or {}).get("identity") or {}).get("name")


def take(ev):
    """Take over a full playback_state event."""
    i = ev.get("item")
    if i:
        dec = i.get("decorations") or {}
        covers = {c.get("size"): c.get("url") for c in (dec.get("visual_identity") or {}).get("cover") or []}
        cover = covers.get("large") or covers.get("default") or ""
        state["item"] = {
            "uri": i.get("uri") or "", "title": name(i) or "Unknown",
            "artists": [n for n in (name(c.get("entity")) for c in dec.get("creators") or []) if n],
            "album": name((dec.get("parent") or {}).get("entity")),
            "cover": cover if cover.startswith(COVER) else None,
            "duration": (dec.get("playback") or {}).get("duration_ms") or 0}
    else:
        state["item"] = None
    o = ev.get("options") or {}
    state.update(status=ev.get("status") or "paused", position=ev.get("position"),
                 shuffle=bool(o.get("shuffle")), repeat=o.get("repeat") or "off",
                 quality=(ev.get("audio_quality") or {}).get("tier"), context=name(ev.get("context")))
    if isinstance(ev.get("volume"), int):
        state["volume"] = ev["volume"]
    if "is_active" in ev:
        state["active"] = bool(ev["is_active"])


refresh = threading.Event()


def refresher():
    """After an event, and every 15 s while playing, read the full state and the queue."""
    global upnext
    while True:
        busy = state["active"] and state["status"] == "playing"
        if refresh.wait(15 if busy else None):
            time.sleep(0.25)
            refresh.clear()
        try:
            r = ctl("now", "--json")
            ev = json.loads(r.stdout) if r.returncode == 0 else None
            nxt = []
            if ev and ev.get("is_active"):
                for line in ctl("queue", "6").stdout.splitlines():
                    if m := re.match(r"\s*\d+\.\s(.*)$", line):
                        nxt.append(m[1])
        except (ValueError, subprocess.SubprocessError):
            continue
        if ev:
            with lock:
                upnext = nxt
                handle({**ev, "type": "playback_state"})


def handle(ev):
    kind = ev.get("type")
    with lock:
        tick()
        if kind in ("auth_state", "device_changed"):
            state["active"] = bool(ev.get("is_active"))
        elif kind == "playback_state":
            take(ev)
        elif kind == "playback_changed":
            state["status"] = ev.get("status") or state["status"]
        elif kind == "position_sync":
            state["position"] = ev.get("position")
        elif kind == "volume_changed" and isinstance(ev.get("volume"), int):
            state["volume"] = ev["volume"]
        item, pos = state["item"], (state["position"] or {}).get("position_ms", 0)
        if cur and (not state["active"] or not item or item["uri"] != cur["uri"]
                    or (pos < 2000 and cur["listened"] * 1000 > (cur["duration"] or 0) * 0.9)):
            finish()
        if not cur and state["active"] and item and state["status"] == "playing":
            begin()
    broadcast()


def check_guest():
    global guest
    time.sleep(1)                # the log line may come a little later than the event
    try:
        guest = accounts.is_guest(DATA)
    except (subprocess.SubprocessError, OSError) as e:
        log("could not check the account:", e)
    broadcast()


def follow():
    while True:
        p = subprocess.Popen([SOLOIST, "ctl", "-D", DATA, "trace"], stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL)
        for line in p.stdout:
            try:
                ev = json.loads(line[line.index(b"{"):])
                handle(ev)
            except (ValueError, AttributeError) as e:
                log("skipped an event:", e)
                continue
            if ev.get("type") == "auth_state":
                threading.Thread(target=check_guest, daemon=True).start()
            if ev.get("type") not in ("position_sync", "volume_changed"):
                refresh.set()
        p.wait()
        handle({"type": "device_changed", "is_active": False})   # the player is gone
        time.sleep(3)


def saver():
    n = 0
    while True:
        time.sleep(10)
        n += 1
        with lock:
            tick()
            if cur and cur["listened"] >= 5 and state["status"] == "playing":
                save(cur)
        if n % 360 == 1:
            read_expiry()


def read_expiry():
    global expires
    out = subprocess.run(["journalctl", "--user", "-u", UNIT, "-o", "json", "-g", "client expires in",
                          "-n", "1", "--no-pager"], capture_output=True, text=True, timeout=30).stdout
    try:
        e = json.loads(out)
        expires = int(e["__REALTIME_TIMESTAMP"]) / 1e6 + 86400 * int(re.search(r"in (\d+) day", e["MESSAGE"])[1])
    except (ValueError, KeyError, TypeError):
        pass


def watch_speaker():
    bus = Gio.bus_get_sync(Gio.BusType.SYSTEM)

    def seen(now, since):
        if now != speaker["connected"]:
            speaker.update(connected=now, since=since)
            broadcast()

    def changed(_c, _s, _p, _i, _sig, params):
        ch = params.unpack()[1]
        if "Connected" in ch:
            seen(ch["Connected"], time.time())

    bus.signal_subscribe("org.bluez", "org.freedesktop.DBus.Properties", "PropertiesChanged", DEV,
                         "org.bluez.Device1", Gio.DBusSignalFlags.NONE, changed)
    v = bus.call_sync("org.bluez", DEV, "org.freedesktop.DBus.Properties", "Get",
                      GLib.Variant("(ss)", ("org.bluez.Device1", "Connected")), None,
                      Gio.DBusCallFlags.NONE, 5000, None).unpack()[0]
    out = subprocess.run(["journalctl", "--user", "-u", "spotify-volume-sync", "-o", "json", "-g",
                          "^speaker (dis)?connected$", "-n", "1", "--no-pager"],
                         capture_output=True, text=True, timeout=30).stdout
    try:
        e = json.loads(out)
        since = int(e["__REALTIME_TIMESTAMP"]) / 1e6 if (e["MESSAGE"] == "speaker connected") == v else None
    except (ValueError, KeyError):
        since = None
    seen(v, since)
    GLib.MainLoop().run()


# ---------------------------------------------------------------- .local name

def address():
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:    # 0x8915: SIOCGIFADDR
        r = fcntl.ioctl(s, 0x8915, struct.pack("256s", IFACE.encode()[:15]))
    return socket.inet_ntoa(r[20:24])


def announce():
    """Keep the .local names pointing at this server, also after a new address or an Avahi restart."""
    names = [h for h in HOSTS if h.endswith(".local")]
    if not names:
        return
    bus = Gio.bus_get_sync(Gio.BusType.SYSTEM)
    group, at, said = None, None, None

    def avahi(path, iface, method, args=None):
        r = bus.call_sync("org.freedesktop.Avahi", path, "org.freedesktop.Avahi." + iface, method,
                          args, None, Gio.DBusCallFlags.NONE, 5000, None).unpack()
        return r[0] if r else None

    while True:
        try:
            ip = address()
            state = avahi(group, "EntryGroup", "GetState") if group else None
            if state not in (1, 2) or ip != at:      # not registering or established
                if group:
                    old, group = group, None
                    avahi(old, "EntryGroup", "Free")
                group, at = avahi("/", "Server", "EntryGroupNew"), ip
                for n in names:                      # IPv4; 16: no reverse entry, the server has one
                    avahi(group, "EntryGroup", "AddAddress", GLib.Variant(
                        "(iiuss)", (socket.if_nametoindex(IFACE), 0, 16, n, ip)))
                avahi(group, "EntryGroup", "Commit")
                time.sleep(3)
                state = avahi(group, "EntryGroup", "GetState")
            now = f"announced {', '.join(names)} at {ip}" if state in (1, 2) else \
                f"could not announce {', '.join(names)}: another device may use the name"
        except (GLib.Error, OSError) as e:
            group, now = None, f"could not announce {', '.join(names)}: {e}"
        if now != said:
            log(now)
            said = now
        time.sleep(30)


# ---------------------------------------------------------------- web

def command(b):
    """Validate a request (page or Home Assistant) and run it. Returns (status code, message)."""
    act, val = b.get("do"), b.get("value")
    if act == "here":            # bring playback to the speaker, optionally with something to play
        if val is not None and not (isinstance(val, str) and PLAYABLE.fullmatch(val)):
            return 400, "Not a Spotify song, episode, album or playlist"
        if not state["active"]:
            if ctl("activate").returncode:
                return 502, "The player did not answer"
            for _ in range(20):
                if state["active"]:
                    break
                time.sleep(0.1)
        args = ["play"] + ([val] if val else [])
    elif act == "forget":        # checked again here: the page cannot sign out the owner
        if not accounts.is_guest(DATA):
            return 409, "No guest is signed in"
        accounts.forget(DATA)
        log("the page signs out the guest")
        return 200, "ok"
    elif not state["active"]:    # never touch the owner's phone
        return 409, "The speaker is not in use"
    elif act in ("play", "pause", "next", "prev"):
        args = [act]
    elif act == "release":       # stop, and free the speaker for other people
        if state["status"] in ("playing", "buffering") and ctl("pause").returncode:
            return 502, "The player did not accept that"
        args = ["deactivate"]
    elif act in ("volume", "seek") and type(val) is int and 0 <= val <= (100 if act == "volume" else 86400000):
        args = [act, str(val)]
    elif act == "shuffle" and type(val) is bool:
        args = ["shuffle", "on" if val else "off"]
    elif act == "repeat" and val in ("off", "context", "track"):
        args = ["repeat", val]
    else:
        return 400, "Unknown command"
    r = ctl(*args)
    refresh.set()
    return (200, "ok") if r.returncode == 0 else (502, "The player did not accept that")


class Web(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def send(self, code, body, kind="application/json"):
        body = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy",
                         "default-src 'none'; img-src 'self' data: https://i.scdn.co; connect-src 'self';"
                         " style-src 'unsafe-inline'; script-src 'unsafe-inline'; base-uri 'none';"
                         " form-action 'none'; frame-ancestors 'self'")
        self.end_headers()
        self.wfile.write(body)

    def known(self):             # stops other sites that point a name at this address
        host = (self.headers.get("Host") or "").split(":")[0].lower()
        if host in HOSTS:
            return True
        try:
            ipaddress.ip_address(host)       # a bare address is not such a name
            return True
        except ValueError:
            pass
        self.close_connection = True
        self.send(421, {"error": "Unknown host"})
        return False

    def do_GET(self):
        if not self.known():
            return
        path = self.path.split("?")[0]
        if path == "/":
            with open(os.path.join(HERE, "web", "index.html"), "rb") as f:
                self.send(200, f.read(), "text/html; charset=utf-8")
        elif path == "/healthz":
            self.send(200, {"ok": True})
        elif path == "/events":
            self.events()
        else:
            self.send(404, {"error": "Not found"})

    def events(self):
        q = queue.Queue(200)
        self.close_connection = True
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        try:
            for kind, data in (("state", snapshot()), ("stats", stats())):
                self.wfile.write(f"event: {kind}\ndata: {json.dumps(data)}\n\n".encode())
            self.wfile.flush()
            with lock:
                if len(listeners) >= 40:
                    return
                listeners.add(q)
            while True:
                try:
                    self.wfile.write(q.get(timeout=20))
                except queue.Empty:
                    if q not in listeners:
                        return
                    self.wfile.write(b": still here\n\n")
                self.wfile.flush()
        except OSError:
            pass
        finally:
            with lock:
                listeners.discard(q)

    def do_POST(self):
        if not self.known():
            return
        size = self.headers.get("Content-Length") or ""
        # The custom header cannot be sent by another site's page without permission.
        if self.path != "/do" or self.headers.get("X-Speaker") != "1" or not size.isdigit() or int(size) > 500:
            self.close_connection = True
            return self.send(400, {"error": "Bad request"})
        try:
            b = json.loads(self.rfile.read(int(size)))
            code, msg = command(b) if isinstance(b, dict) else (400, "Bad request")
        except ValueError:
            code, msg = 400, "Bad request"
        except subprocess.SubprocessError:
            code, msg = 504, "The player did not answer"
        self.send(code, {"ok": True} if code == 200 else {"error": msg})


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):
        if not isinstance(sys.exc_info()[1], OSError):
            super().handle_error(request, client_address)


def main():
    os.makedirs(os.path.dirname(DB), mode=0o700, exist_ok=True)
    with db() as c:
        c.execute("CREATE TABLE IF NOT EXISTS plays(id INTEGER PRIMARY KEY, started REAL NOT NULL,"
                  " ended REAL, uri TEXT, title TEXT, artists TEXT, album TEXT, cover TEXT,"
                  " duration INTEGER, context TEXT, listened REAL NOT NULL DEFAULT 0)")
        c.execute("CREATE INDEX IF NOT EXISTS plays_started ON plays(started)")
        empty = not c.execute("SELECT 1 FROM plays LIMIT 1").fetchone()
    if empty:
        backfill()
    read_expiry()
    ip, port = ADDR.rsplit(":", 1)
    server = Server((ip, int(port)), Web)
    for job in (follow, refresher, saver, watch_speaker, fill_covers, announce):
        threading.Thread(target=job, daemon=True).start()
    log("listening on", ADDR)
    server.serve_forever()


if __name__ == "__main__":
    main()

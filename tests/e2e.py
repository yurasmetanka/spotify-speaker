#!/usr/bin/python3
"""End-to-end test: the real web.py with a fake player, and a throwaway Home Assistant.

Needs Docker and python3-gi. Uses the image of the running Home Assistant unless HA_IMAGE is set.
Never touches the real player, speaker or Home Assistant. For a minute, the fake player's page is
reachable on the home network as spotify-speaker-e2e.local:18097, to test the .local name.
"""
import json, os, pathlib, shutil, socket, sqlite3, subprocess, sys, tempfile, time
import urllib.error, urllib.parse, urllib.request

ROOT = pathlib.Path(__file__).resolve().parent.parent
WEB, HA = "spotify-speaker-e2e.local:18097", "http://127.0.0.1:18123"
NAME, PLAYER, BT = "spotify-speaker-e2e", "media_player.spotify_speaker", "binary_sensor.spotify_speaker_bluetooth"
image = os.environ.get("HA_IMAGE") or subprocess.run(
    ["docker", "inspect", "-f", "{{.Image}}", "homeassistant"],
    capture_output=True, text=True, check=True).stdout.strip()
LOCAL = WEB.split(":")[0]
IFACE = json.loads(subprocess.run(["ip", "-j", "route", "show", "default"],
                                  capture_output=True, check=True).stdout)[0]["dev"]
tmp = pathlib.Path(tempfile.mkdtemp(prefix="spotify-speaker-e2e-"))
data, config, token, web = tmp / "data", tmp / "config", None, None


def http(method, url, body=None, form=False, headers=None):
    headers = dict(headers or {})
    if token:
        headers["Authorization"] = "Bearer " + token
    if body is not None:
        body = (urllib.parse.urlencode(body) if form else json.dumps(body)).encode()
        if not form:
            headers["Content-Type"] = "application/json"
    try:
        with urllib.request.urlopen(urllib.request.Request(url, body, headers, method=method), timeout=40) as r:
            return r.status, json.loads(r.read() or "null")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


def wait(what, check, seconds=15):
    end = time.time() + seconds
    while time.time() < end:
        try:
            if (got := check()) not in (None, False):
                print("ok  ", what)
                return got
        except (OSError, KeyError, TypeError):
            pass
        time.sleep(0.1)
    raise AssertionError(what)


def same(what, got, want):
    assert got == want, f"{what}: got {got!r}, want {want!r}"
    print("ok  ", what)


def start_web():
    global web
    web = subprocess.Popen([sys.executable, "-I", str(tmp / "player/web.py"), "0.0.0.0:18097", "127.0.0.1 " + LOCAL,
                            "00:00:00:00:00:00", str(data), "Test speaker", IFACE], stderr=subprocess.DEVNULL)


def state(entity=PLAYER):
    return http("GET", f"{HA}/api/states/{entity}")[1]


def is_(value, **attributes):
    def check():
        s = state()
        return s["state"] == value and all(s["attributes"].get(k) == v for k, v in attributes.items()) and s
    return check


def call(service, **fields):
    return http("POST", f"{HA}/api/services/media_player/{service}", {"entity_id": PLAYER, **fields})[0]


def commands():
    path = data / "commands.log"
    lines = path.read_text().splitlines() if path.exists() else []
    path.unlink(missing_ok=True)
    return lines


def main():
    global token
    shutil.copytree(ROOT / "player", tmp / "player")
    shutil.copy(ROOT / "tests/fake_soloist.py", tmp / "player/soloist")
    os.chmod(tmp / "player/soloist", 0o755)
    shutil.copytree(ROOT / "custom_components", config / "custom_components",
                    ignore=shutil.ignore_patterns("__pycache__"))
    (config / "configuration.yaml").write_text(
        "api:\nconfig:\nonboarding:\nhttp:\n  server_host: 127.0.0.1\n  server_port: 18123\n")
    (data / "history").mkdir(parents=True)
    with sqlite3.connect(data / "history/history.db") as c:   # not empty: don't read the real log
        c.execute("CREATE TABLE plays(id INTEGER PRIMARY KEY, started REAL NOT NULL, ended REAL, uri TEXT,"
                  " title TEXT, artists TEXT, album TEXT, cover TEXT, duration INTEGER, context TEXT,"
                  " listened REAL NOT NULL DEFAULT 0)")
        c.execute("INSERT INTO plays(started, ended, uri, title, artists, cover) VALUES(1,1,'x','x','x','x')")
    start_web()
    wait("the page announces its .local name", lambda: socket.gethostbyname(LOCAL) != "127.0.0.1", 20)
    same("the page answers to it", http("GET", f"http://{WEB}/healthz")[0], 200)
    same("and to its other name", http("GET", "http://127.0.0.1:18097/healthz")[0], 200)
    same("but not to unknown names", http("GET", "http://127.0.0.1:18097/healthz", headers={"Host": "evil.example"})[0], 421)
    subprocess.run(["docker", "run", "-d", "--rm", "--name", NAME, "--network", "host",
                    "--user", f"{os.getuid()}:{os.getgid()}", "-e", "HOME=/tmp", "-v", f"{config}:/config",
                    "--entrypoint", "python3", image, "-m", "homeassistant", "--config", "/config"],
                   check=True, stdout=subprocess.DEVNULL)
    wait("Home Assistant starts", lambda: http("GET", f"{HA}/api/onboarding")[0] == 200, 120)
    client = HA + "/"
    code = wait("test account", lambda: http("POST", f"{HA}/api/onboarding/users", {
        "client_id": client, "name": "t", "username": "t", "password": "test-only", "language": "en"})[1]["auth_code"], 60)
    token = http("POST", f"{HA}/auth/token", {"grant_type": "authorization_code", "code": code,
                                            "client_id": client}, form=True)[1]["access_token"]
    wait("Home Assistant is ready", lambda: http("GET", f"{HA}/api/config")[1]["state"] == "RUNNING", 120)

    flows = f"{HA}/api/config/config_entries/flow"
    flow = http("POST", flows, {"handler": "spotify_speaker"})[1]
    same("form", (flow["type"], flow["step_id"]), ("form", "user"))
    bad = http("POST", f"{flows}/{flow['flow_id']}", {"url": "127.0.0.1:1"})[1]
    same("wrong address is explained", bad["errors"], {"base": "cannot_connect"})
    bad = http("POST", f"{flows}/{flow['flow_id']}", {"url": "ftp://x"})[1]
    same("nonsense address is explained", bad["errors"], {"url": "invalid_url"})
    done = http("POST", f"{flows}/{flow['flow_id']}", {"url": WEB})[1]
    same("added", (done["type"], done["title"]), ("create_entry", "Spotify speaker"))
    entry = done["result"]["entry_id"]

    wait("off while not in use", is_("off"))
    same("no song shown while not in use", state()["attributes"].get("media_title"), None)
    wait("bluetooth sensor exists", lambda: state(BT)["state"] in ("unknown", "on", "off"))
    same("play is refused while not in use", call("media_play"), 500)
    same("turning off twice is fine", call("turn_off"), 200)
    same("the player was not touched", commands(), [])

    call("turn_on")
    wait("turn on plays", is_("playing", media_title="Song A", media_artist="Band", media_album_name="Album",
                              media_duration=200, volume_level=0.3, media_playlist="Test playlist"))
    same("commands", commands(), ["activate", "play"])
    stamp = state()["attributes"]["media_position_updated_at"]
    call("volume_set", volume_level=0.42)
    wait("volume", is_("playing", volume_level=0.42))
    call("volume_up")
    wait("volume step", is_("playing", volume_level=0.48))
    call("shuffle_set", shuffle=True)
    wait("shuffle", is_("playing", shuffle=True))
    for mode in ("all", "one", "off"):
        call("repeat_set", repeat=mode)
        wait("repeat " + mode, is_("playing", repeat=mode))
    same("steady playback keeps its position anchor", state()["attributes"]["media_position_updated_at"], stamp)
    call("media_seek", seek_position=90)
    wait("seek", lambda: 88 <= state()["attributes"]["media_position"] <= 93)
    call("media_next_track")
    wait("next", is_("playing", media_title="Song N", media_position=0))
    call("media_previous_track")
    wait("previous", is_("playing", media_title="Song A"))
    call("media_pause")
    wait("pause", is_("paused"))
    call("media_play")
    wait("play", is_("playing"))
    same("commands", commands(), ["volume 42", "volume 48", "shuffle on", "repeat context", "repeat track",
                                  "repeat off", "seek 90000", "next", "prev", "pause", "play"])
    i = "37i9dQZF1DXcBWIGoYBM5M"
    for link in (f"spotify:playlist:{i}", f"https://open.spotify.com/playlist/{i}?si=abc",
                 f"https://open.spotify.com/intl-pl/album/{i}"):
        same("play " + link, call("play_media", media_content_type="music", media_content_id=link), 200)
    same("commands", commands(), [f"play spotify:playlist:{i}"] * 2 + [f"play spotify:album:{i}"])
    same("other media is refused", call("play_media", media_content_type="music",
                                        media_content_id="http://example.com/a.mp3"), 400)
    call("turn_off")
    wait("turn off frees the speaker", is_("off"))
    same("commands", commands(), ["pause", "deactivate"])
    same("play media while off", call("play_media", media_content_type="music",
                                      media_content_id=f"spotify:album:{i}"), 200)
    same("commands", commands(), ["activate", f"play spotify:album:{i}"])
    wait("playing again", is_("playing"))

    web.terminate()
    web.wait()
    wait("unavailable without the server", is_("unavailable"))
    start_web()
    wait("comes back by itself", is_("playing"), 30)

    entries = f"{HA}/api/config/config_entries/entry/{entry}"
    same("reload", http("POST", f"{entries}/reload", {})[0], 200)
    wait("works after a reload", is_("playing"))
    same("remove", http("DELETE", entries)[0], 200)
    wait("gone after removal", lambda: http("GET", f"{HA}/api/states/{PLAYER}")[0] == 404)
    log = subprocess.run(["docker", "logs", NAME], capture_output=True, text=True)
    bad = [l for l in (log.stdout + log.stderr).splitlines()
           if "spotify_speaker" in l.lower() and ("ERROR" in l or "Traceback" in l or "WARNING" in l)
           and "not been tested by Home Assistant" not in l and "Not connected" not in l]
    print("\n".join(["log lines about the integration:", *bad]) if bad else "ok   clean log")


try:
    main()
    print("PASSED")
except BaseException:
    subprocess.run(["docker", "logs", "--tail", "60", NAME])
    raise
finally:
    if web:
        web.kill()
    subprocess.run(["docker", "rm", "-f", NAME], capture_output=True)
    shutil.rmtree(tmp, ignore_errors=True)

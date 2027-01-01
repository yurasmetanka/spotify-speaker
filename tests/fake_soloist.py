#!/usr/bin/python3
"""Stands in for "soloist ctl": keeps the player in DATA/fake.json and logs commands."""
import fcntl, json, os, sys, time

data, cmd, args = sys.argv[3], sys.argv[4], sys.argv[5:]
PATH = os.path.join(data, "fake.json")
START = {"active": False, "status": "paused", "uri": "spotify:track:" + "A" * 22, "pos": 0,
         "at": 0, "volume": 30, "shuffle": False, "repeat": "off", "user": "owner"}


def load():
    try:
        with open(PATH) as f:
            return json.load(f)
    except FileNotFoundError:
        return dict(START, at=time.time() * 1000)


def event(s):
    return {"type": "playback_state", "is_active": s["active"], "status": s["status"],
            "volume": s["volume"], "options": {"shuffle": s["shuffle"], "repeat": s["repeat"]},
            "position": {"position_ms": round(s["pos"]), "timestamp_ms": round(s["at"]),
                         "speed": 1 if s["status"] == "playing" else 0},
            "context": {"decorations": {"identity": {"name": "Test playlist"}}},
            "item": {"uri": s["uri"], "decorations": {
                "identity": {"name": "Song " + s["uri"][-1]}, "playback": {"duration_ms": 200000},
                "creators": [{"entity": {"decorations": {"identity": {"name": "Band"}}}}],
                "parent": {"entity": {"decorations": {"identity": {"name": "Album"}}}}}}}


if cmd == "trace":
    old = load()
    def auth(s):
        print("auth", json.dumps({"type": "auth_state", "logged_in": bool(s["user"]),
                                  "is_active": s["active"]}), flush=True)

    auth(old)
    print("state", json.dumps(event(old)), flush=True)
    while True:
        time.sleep(0.05)
        s = load()
        if s != old:
            if s["user"] != old["user"]:
                auth(s)
            elif s["active"] != old["active"]:
                print("x", json.dumps({"type": "device_changed", "is_active": s["active"]}), flush=True)
            print("x", json.dumps(event(s)), flush=True)
            old = s
elif cmd == "now":
    print(json.dumps(event(load())))
elif cmd == "queue":
    print("  1. Next song - Band")
else:
    with open(os.path.join(data, "fake.lock"), "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        s, now = load(), time.time() * 1000
        if s["status"] == "playing":
            s["pos"] += now - s["at"]
        s["at"] = now
        if cmd in ("activate", "deactivate"):
            s["active"] = cmd == "activate"
        elif cmd == "play":
            s["status"] = "playing"
            if args:
                s.update(uri="spotify:track:" + "P" * 22, pos=0)
        elif cmd == "login":       # not a real command: someone picks the speaker in their app
            s.update(user=args[0] if args else None, active=False, status="paused")
        elif cmd == "pause":
            s["status"] = "paused"
        elif cmd in ("next", "prev"):
            s.update(uri="spotify:track:" + ("N" if cmd == "next" else "A") * 22, pos=0)
        elif cmd == "seek":
            s["pos"] = int(args[0])
        elif cmd == "volume":
            s["volume"] = int(args[0])
        elif cmd == "shuffle":
            s["shuffle"] = args[0] == "on"
        elif cmd == "repeat":
            s["repeat"] = args[0]
        with open(PATH + ".new", "w") as f:
            json.dump(s, f)
        os.replace(PATH + ".new", PATH)
        with open(os.path.join(data, "commands.log"), "a") as f:
            f.write(" ".join([cmd, *args]) + "\n")

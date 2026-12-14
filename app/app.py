"""netmon-web: one web page for viewing and controlling home network monitoring.

Runs on xmas-pi (headless). Pings the targets in targets.toml, receives
heartbeats from WiFi probes (Pico W etc.), keeps per-minute history in SQLite,
works out which layer (WAN / LAN / WiFi) is at fault, and offers a few safe
controls: traceroute, speed test, pause, and a change log.
"""
import collections
import json
import os
import re
import sqlite3
import subprocess
import threading
import time
import tomllib
import urllib.request

from flask import Flask, jsonify, request, send_from_directory

CONFIG_FILE = os.environ.get("TARGETS_FILE", "/config/targets.toml")
DB_FILE = os.environ.get("DB_FILE", "/data/netmon.db")
SPEEDTEST_URL = os.environ.get("SPEEDTEST_URL", "")  # e.g. http://speedtest-tracker
SPEEDTEST_TOKEN = os.environ.get("SPEEDTEST_TOKEN", "")
ACTION_TOKEN = os.environ.get("ACTION_TOKEN", "")  # optional: required for POST actions

HOST_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.\-:]*$")
RTT_RE = re.compile(r"time[=<]([\d.]+)")
RECENT = 720  # samples kept in memory per target

app = Flask(__name__, static_folder="static", static_url_path="/static")
lock = threading.Lock()
paused = threading.Event()

cfg = {}
targets = {}  # name -> dict
devices = {}  # name -> dict


def load_config():
    with open(CONFIG_FILE, "rb") as f:
        c = tomllib.load(f)
    for t in c.get("target", []):
        if not HOST_RE.match(t["host"]):
            raise ValueError("bad host: %r" % t["host"])
    return c


def db():
    conn = sqlite3.connect(DB_FILE, timeout=10)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=OFF")
    return conn


def init_db():
    os.makedirs(os.path.dirname(DB_FILE), exist_ok=True)
    with db() as c:
        c.execute("CREATE TABLE IF NOT EXISTS pings (ts INTEGER, name TEXT, sent INTEGER, lost INTEGER, avg REAL, mx REAL)")
        c.execute("CREATE INDEX IF NOT EXISTS pings_i ON pings (name, ts)")
        c.execute("CREATE TABLE IF NOT EXISTS beats (ts INTEGER, name TEXT, rssi INTEGER)")
        c.execute("CREATE INDEX IF NOT EXISTS beats_i ON beats (name, ts)")
        c.execute("CREATE TABLE IF NOT EXISTS notes (ts INTEGER, text TEXT)")


def ping_once(host):
    """Return RTT in ms, or None if lost."""
    try:
        p = subprocess.run(["ping", "-n", "-c", "1", "-W", "1", host],
                           capture_output=True, text=True, timeout=4)
    except (subprocess.TimeoutExpired, OSError):
        return None
    if p.returncode != 0:
        return None
    m = RTT_RE.search(p.stdout)
    return float(m.group(1)) if m else None


def flush_bucket(name, minute, bucket):
    if not bucket["sent"]:
        return
    with db() as c:
        c.execute("INSERT INTO pings VALUES (?,?,?,?,?,?)",
                  (minute * 60, name, bucket["sent"], bucket["lost"],
                   bucket["sum"] / max(1, bucket["sent"] - bucket["lost"]), bucket["max"]))


def monitor(name):
    t = targets[name]
    bucket = {"sent": 0, "lost": 0, "sum": 0.0, "max": 0.0}
    cur = int(time.time() // 60)
    interval = float(cfg.get("settings", {}).get("interval_s", 5))
    while True:
        started = time.time()
        if not paused.is_set():
            rtt = ping_once(t["host"])
            now = time.time()
            minute = int(now // 60)
            if minute != cur:
                flush_bucket(name, cur, bucket)
                bucket = {"sent": 0, "lost": 0, "sum": 0.0, "max": 0.0}
                cur = minute
            bucket["sent"] += 1
            if rtt is None:
                bucket["lost"] += 1
            else:
                bucket["sum"] += rtt
                bucket["max"] = max(bucket["max"], rtt)
            with lock:
                t["recent"].append((now, rtt))
        time.sleep(max(0.2, interval - (time.time() - started)))


def prune():
    while True:
        cutoff = int(time.time()) - 14 * 86400
        with db() as c:
            c.execute("DELETE FROM pings WHERE ts < ?", (cutoff,))
            c.execute("DELETE FROM beats WHERE ts < ?", (cutoff,))
        time.sleep(3600)


def target_state(t, window=60):
    samples = list(t["recent"])[-window:]
    if not samples:
        return {"state": "unknown", "loss": 0, "avg": None, "last": None, "spark": []}
    lost = sum(1 for _, r in samples if r is None)
    rtts = [r for _, r in samples if r is not None]
    last3 = [r for _, r in samples[-3:]]
    if len(last3) == 3 and all(r is None for r in last3):
        state = "down"
    elif lost * 100 / len(samples) > 2:
        state = "degraded"
    else:
        state = "ok"
    return {"state": state, "loss": round(lost * 100 / len(samples), 1),
            "avg": round(sum(rtts) / len(rtts), 1) if rtts else None,
            "last": samples[-1][1], "spark": [r for _, r in samples[-40:]]}


def device_state(d, now):
    age = now - d["last"] if d["last"] else None
    limit = 3 * d["interval_s"]
    state = "unknown" if age is None else ("ok" if age <= limit else "down")
    return {"name": d["name"], "label": d["label"], "state": state, "rssi": d["rssi"],
            "age_s": round(age) if age is not None else None, "layer": "wifi"}


WORSE = {"unknown": 0, "ok": 1, "degraded": 2, "down": 3}


def diagnose(layers, rows):
    s = {k: v for k, v in layers.items()}
    if all(v == "unknown" for v in s.values()):
        return "good", "Waiting for first results."
    down = [r["name"] for r in rows if r["state"] == "down" and r["layer"] == "wifi"]
    if s.get("lan") == "down" and s.get("wan") == "down":
        return "bad", "Router or LAN unreachable (or xmas-pi itself is offline). Check router power and cabling."
    if s.get("wan") in ("down", "degraded") and s.get("lan") == "ok":
        word = "down" if s["wan"] == "down" else "dropping packets"
        return "bad" if s["wan"] == "down" else "warn", \
            "Internet is %s but the local network is fine: ISP / Virgin line or hub. Check the hub signal page." % word
    if s.get("lan") in ("down", "degraded"):
        return "warn", "Local network is unstable: check the router / Deco units and the wireless link."
    if down:
        return "warn", "Only these WiFi devices are unreachable: %s. Suspect that WiFi node or its backhaul." % ", ".join(down)
    if s.get("wifi") == "degraded":
        return "warn", "WiFi devices are dropping packets while wired links are fine: check WiFi signal / interference."
    return "good", "All checks healthy."


def build_status():
    now = time.time()
    rows = []
    with lock:
        for name, t in targets.items():
            st = target_state(t)
            rows.append({"name": name, "host": t["host"], "layer": t.get("layer", "wan"),
                         "label": t.get("label", name), **st})
        devs = [device_state(d, now) for d in devices.values()]
    rows += [{**d, "host": "heartbeat", "loss": None, "avg": None, "last": None, "spark": []} for d in devs]
    layers = {}
    for r in rows:
        layers[r["layer"]] = max(layers.get(r["layer"], "unknown"), r["state"], key=lambda s: WORSE[s])
    level, text = diagnose(layers, rows)
    return {"now": now, "paused": paused.is_set(), "level": level, "diagnosis": text,
            "layers": layers, "rows": rows, "links": cfg.get("links", {})}


def need_token():
    if ACTION_TOKEN and request.headers.get("X-Token") != ACTION_TOKEN:
        return jsonify(error="bad or missing token"), 403
    return None


@app.get("/")
def index():
    return send_from_directory(app.static_folder, "index.html")


@app.get("/api/status")
def api_status():
    return jsonify(build_status())


@app.get("/api/history")
def api_history():
    name = request.args.get("name", "")
    hours = min(336, max(1, int(request.args.get("hours", 24))))
    since = int(time.time()) - hours * 3600
    with db() as c:
        pings = c.execute("SELECT ts, sent, lost, avg, mx FROM pings WHERE name=? AND ts>=? ORDER BY ts",
                          (name, since)).fetchall()
        beats = c.execute("SELECT ts, rssi FROM beats WHERE name=? AND ts>=? ORDER BY ts",
                          (name, since)).fetchall()
        notes = c.execute("SELECT ts, text FROM notes WHERE ts>=? ORDER BY ts", (since,)).fetchall()
    return jsonify(pings=pings, beats=beats, notes=notes)


@app.route("/api/heartbeat/<name>", methods=["GET", "POST"])
def api_heartbeat(name):
    d = devices.get(name)
    if d is None:
        return jsonify(error="unknown device"), 404
    try:
        rssi = int(request.values.get("rssi", 0))
    except ValueError:
        rssi = 0
    now = time.time()
    with lock:
        d["last"], d["rssi"] = now, rssi
    with db() as c:
        c.execute("INSERT INTO beats VALUES (?,?,?)", (int(now), name, rssi))
    return jsonify(ok=True)


@app.post("/api/pause")
def api_pause():
    bad = need_token()
    if bad:
        return bad
    if paused.is_set():
        paused.clear()
    else:
        paused.set()
    return jsonify(paused=paused.is_set())


@app.post("/api/note")
def api_note():
    bad = need_token()
    if bad:
        return bad
    text = (request.get_json(silent=True) or {}).get("text", "").strip()[:300]
    if not text:
        return jsonify(error="empty"), 400
    with db() as c:
        c.execute("INSERT INTO notes VALUES (?,?)", (int(time.time()), text))
    return jsonify(ok=True)


@app.get("/api/notes")
def api_notes():
    with db() as c:
        rows = c.execute("SELECT ts, text FROM notes ORDER BY ts DESC LIMIT 20").fetchall()
    return jsonify(rows)


@app.post("/api/run/traceroute")
def api_traceroute():
    bad = need_token()
    if bad:
        return bad
    name = (request.get_json(silent=True) or {}).get("target", "")
    t = targets.get(name)
    if t is None:  # only configured targets: no arbitrary hosts
        return jsonify(error="unknown target"), 404
    try:
        p = subprocess.run(["traceroute", "-n", "-w", "1", "-m", "15", t["host"]],
                           capture_output=True, text=True, timeout=45)
        out = p.stdout + p.stderr
    except (subprocess.TimeoutExpired, OSError) as e:
        out = "traceroute failed: %s" % e
    return jsonify(output=out)


@app.post("/api/run/speedtest")
def api_speedtest():
    bad = need_token()
    if bad:
        return bad
    if not (SPEEDTEST_URL and SPEEDTEST_TOKEN):
        return jsonify(error="SPEEDTEST_URL / SPEEDTEST_TOKEN not set"), 400
    req = urllib.request.Request(SPEEDTEST_URL.rstrip("/") + "/api/v1/speedtests/run", method="POST",
                                 headers={"Authorization": "Bearer " + SPEEDTEST_TOKEN,
                                          "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return jsonify(ok=True, status=r.status)
    except Exception as e:  # network / auth errors
        return jsonify(error=str(e)), 502


def start():
    global cfg
    cfg = load_config()
    init_db()
    for t in cfg.get("target", []):
        targets[t["name"]] = {**t, "recent": collections.deque(maxlen=RECENT)}
    for d in cfg.get("device", []):
        devices[d["name"]] = {"name": d["name"], "label": d.get("label", d["name"]),
                              "interval_s": d.get("interval_s", 20), "last": None, "rssi": None}
    for name in targets:
        threading.Thread(target=monitor, args=(name,), daemon=True).start()
    threading.Thread(target=prune, daemon=True).start()


start()

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 8080)), threaded=True)

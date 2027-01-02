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
import urllib.error
import urllib.request

from flask import Flask, jsonify, request, send_from_directory

from alerts import Alerts, valid_hm
import hub
import trends

CONFIG_FILE = os.environ.get("TARGETS_FILE", "/config/targets.toml")
DB_FILE = os.environ.get("DB_FILE", "/data/netmon.db")
SPEEDTEST_URL = os.environ.get("SPEEDTEST_URL", "")  # e.g. http://speedtest-tracker
SPEEDTEST_TOKEN = os.environ.get("SPEEDTEST_TOKEN", "")
ACTION_TOKEN = os.environ.get("ACTION_TOKEN", "")  # optional: required for POST actions
NTFY_URL = os.environ.get("NTFY_URL", "https://ntfy.sh")
NTFY_TOPIC = os.environ.get("NTFY_TOPIC", "")  # empty = alerts only shown on the page
NTFY_TOKEN = os.environ.get("NTFY_TOKEN", "")

HOST_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.\-:]*$")
RTT_RE = re.compile(r"time[=<]([\d.]+)")
RECENT = 720  # samples kept in memory per target
# How long history is kept. Pings and lights health are one row per target/board per minute, so 90 days
# is ~2 M rows (~100 MB): enough to compare before/after a router change weeks later. Hub readings are
# one row per 5 min. Events, alerts and notes are small and kept for good.
KEEP_DAYS = int(os.environ.get("KEEP_DAYS", 90))
HUB_KEEP_DAYS = int(os.environ.get("HUB_KEEP_DAYS", 365))
CHART_POINTS = 1500  # long chart ranges are averaged down to about this many points (phones stay fast)

app = Flask(__name__, static_folder="static", static_url_path="/static")
lock = threading.Lock()
paused = threading.Event()

cfg = {}
targets = {}  # name -> dict
devices = {}  # name -> dict
alerts = None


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
        c.execute("CREATE TABLE IF NOT EXISTS lights (ts INTEGER, board TEXT, heard REAL, signal REAL, up REAL, joins INTEGER,"
                  " UNIQUE(ts, board))")
        c.execute("CREATE TABLE IF NOT EXISTS hub (ts INTEGER PRIMARY KEY, data TEXT)")   # data = hub.summary() as JSON
        c.execute("CREATE TABLE IF NOT EXISTS hub_events (ts INTEGER, prio INTEGER, text TEXT, UNIQUE(ts, text))")
        c.execute("CREATE TABLE IF NOT EXISTS lights_events (ts INTEGER, board TEXT, kind TEXT, text TEXT,"
                  " UNIQUE(ts, board, kind, text))")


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
        now = int(time.time())
        cutoff = now - KEEP_DAYS * 86400
        with db() as c:
            c.execute("DELETE FROM pings WHERE ts < ?", (cutoff,))
            c.execute("DELETE FROM beats WHERE ts < ?", (cutoff,))
            c.execute("DELETE FROM lights WHERE ts < ?", (cutoff,))
            c.execute("DELETE FROM hub WHERE ts < ?", (now - HUB_KEEP_DAYS * 86400,))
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
    # The ISP's hub sits between the router and the internet. When it is the one not answering and
    # the router and WiFi points are fine, blame the hub, not the local network (seen when the hub rebooted).
    lan_fine = s.get("lan", "ok") == "ok"
    if s.get("hub") == "down" and lan_fine:
        return "bad", "The ISP hub is not answering but the router is fine: the hub is restarting, " \
                      "switched off, or its cable to the router is out. No internet until it is back."
    if s.get("hub") == "degraded" and lan_fine:
        return "warn", "The ISP hub is dropping packets while the router is fine: check the hub and its cable."
    if s.get("wan") in ("down", "degraded") and s.get("lan") == "ok":
        word = "down" if s["wan"] == "down" else "dropping packets"
        return "bad" if s["wan"] == "down" else "warn", \
            "Internet is %s but the local network is fine: ISP / Virgin line or hub. Check the hub signal page." % word
    if s.get("lan") in ("down", "degraded"):
        return "warn", "Local network is unstable: check the router, any WiFi points and their cables."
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


# ---- the lights app's own log: disconnects, rejoins, restarts -------------------------------
LINE_RE = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)\.\d{3} (.)(\S+)\s+(.*)$")
HEALTH_RE = re.compile(r"^(.+?): last heard ([\d.]+) s ago, signal (\S+), up (\S+) s, joined (\S+) times")
OFFLINE_RE = re.compile(r"^(.+) stopped answering$")
ONLINE_RE = re.compile(r"^(.+) is answering again")
GONE_S = 16  # the lights app calls a board offline after this many seconds without a word
lights_state = {"ok": None, "error": "not polled yet", "checked": None}


def num(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def board_wanted(board, only):
    """Is this board logged and shown? only = the names in [lights] only; none listed = every board."""
    return not only or board.lower() in {b.lower() for b in only}


def lights_only():
    return cfg.get("lights", {}).get("only", [])


def add_event(c, out, ts, board, kind, text):
    if c.execute("INSERT OR IGNORE INTO lights_events VALUES (?,?,?,?)", (ts, board, kind, text)).rowcount:
        out.append((ts, board, kind, text))


def ingest_line(c, line, out):
    m = LINE_RE.match(line)
    if not m:
        return
    stamp, _flag, kind, text = m.groups()
    ts = int(time.mktime(time.strptime(stamp, "%Y-%m-%d %H:%M:%S")))
    if kind == "event":
        who = OFFLINE_RE.match(text) or ONLINE_RE.match(text)
        if who and not board_wanted(who.group(1), lights_only()):
            return
        c.execute("INSERT OR IGNORE INTO lights_events VALUES (?,?,?,?)", (ts, "", "event", text[:200]))
        off, on = OFFLINE_RE.match(text), ONLINE_RE.match(text)
        if off:
            add_event(c, out, ts, off.group(1), "offline", "went offline")
        elif on:
            board = on.group(1)
            was = c.execute("SELECT ts FROM lights_events WHERE board=? AND kind='offline' AND ts<=? ORDER BY ts DESC LIMIT 1",
                            (board, ts)).fetchone()
            how = "back online after about %d s" % (ts - was[0] + GONE_S) if was else "back online"
            add_event(c, out, ts, board, "online", how)
        return
    if kind != "health":
        return
    h = HEALTH_RE.match(text)
    if not h:
        return
    board, heard, signal, up, joins = h.groups()
    if not board_wanted(board, lights_only()):
        return
    heard, signal, up = num(heard), num(signal), num(up)
    joins = int(joins) if joins.isdigit() else None
    cur = c.execute("INSERT OR IGNORE INTO lights VALUES (?,?,?,?,?,?)", (ts, board, heard, signal, up, joins))
    if cur.rowcount == 0:
        return  # already seen (the log is re-read from the start after a restart)
    prev = c.execute("SELECT heard, up, joins FROM lights WHERE board=? AND ts<? ORDER BY ts DESC LIMIT 1",
                     (board, ts)).fetchone()
    if not prev:
        return
    p_heard, p_up, p_joins = prev
    ev = []
    if joins is not None and p_joins is not None and joins > p_joins:
        ev.append(("rejoin", "rejoined WiFi (%d time%s)" % (joins - p_joins, "" if joins - p_joins == 1 else "s")))
    if up is not None and p_up is not None and up < p_up - 5:
        ev.append(("restart", "restarted"))
    for k, t in ev:
        add_event(c, out, ts, board, k, t)


def lights_poll():
    url = cfg.get("lights", {}).get("url", "").rstrip("/")
    if not url:
        lights_state.update(ok=None, error="no [lights] url in targets.toml")
        return
    after = 0
    while True:
        try:
            with urllib.request.urlopen("%s/api/log?after=%d" % (url, after), timeout=10) as r:
                d = json.load(r)
            conn, new = db(), []
            with conn:
                for line in sorted(d.get("lines", [])):
                    ingest_line(conn, line, new)
            conn.close()
            for ev in new:  # after the transaction is closed, so the alert can write too
                alerts.lights_event(*ev)
            after = d.get("next", after)
            lights_state.update(ok=True, error=None, checked=time.time(), board=d.get("board"))
        except urllib.error.HTTPError as e:
            lights_state.update(ok=False, checked=time.time(),
                                error="the lights app said HTTP %d (does its page have a password?)" % e.code)
        except Exception as e:  # unreachable, bad JSON, ...
            lights_state.update(ok=False, checked=time.time(), error=str(e))
        time.sleep(30)


# ---- the Virgin hub's own line status (cable signal levels and its event log) -----------------
hub_state = {"ok": None, "error": "not polled yet", "checked": None}


def hub_poll():
    conf = cfg.get("hub", {})
    url = conf.get("url", "").rstrip("/")
    if not url:
        hub_state.update(ok=None, error="no [hub] url in targets.toml")
        return
    every = max(60, int(conf.get("interval_s", 300)))
    while True:
        try:
            with urllib.request.urlopen(url + hub.STATUS_PATH, timeout=15) as r:
                raw = json.load(r)
            s = hub.summary(raw)
            if not s["ds_n"] and not s["us_n"]:
                raise ValueError("the hub answered but gave no channel data (different hub model or firmware?)")
            with db() as c:
                c.execute("INSERT OR REPLACE INTO hub VALUES (?,?)", (int(time.time()), json.dumps(s)))
                new = [e for e in hub.events(raw)
                       if c.execute("INSERT OR IGNORE INTO hub_events VALUES (?,?,?)", e).rowcount]
            hub_state.update(ok=True, error=None, checked=time.time())
            try:
                alerts.hub_reading(hub.judge(s), hub.describe(s), hub.WHY,
                                   [e for e in new if e[1] <= hub.FAULT_PRIORITY])
            except Exception as e:      # an alert problem must not mark the hub unreachable
                print("hub alerts:", e)
        except urllib.error.HTTPError as e:
            hub_state.update(ok=False, checked=time.time(), error="the hub said HTTP %d" % e.code)
        except Exception as e:  # unreachable, bad JSON, ...
            hub_state.update(ok=False, checked=time.time(), error=str(e))
        time.sleep(every)


@app.get("/api/hub")
def api_hub():
    now = int(time.time())
    hours = min(HUB_KEEP_DAYS * 24, max(1, int(request.args.get("hours", 24))))
    with db() as c:
        rows = [(ts, json.loads(d)) for ts, d in
                c.execute("SELECT ts, data FROM hub WHERE ts >= ? ORDER BY ts", (now - hours * 3600,))]
        last = c.execute("SELECT ts, data FROM hub ORDER BY ts DESC LIMIT 1").fetchone()
        evs = c.execute("SELECT ts, prio, text FROM hub_events ORDER BY ts DESC LIMIT 40").fetchall()
        faults = c.execute("SELECT COUNT(*) FROM hub_events WHERE prio <= ? AND ts >= ?",
                           (hub.FAULT_PRIORITY, now - hours * 3600)).fetchone()[0]
        kept = c.execute("SELECT COUNT(*), MIN(ts) FROM hub_events WHERE prio <= ?", (hub.FAULT_PRIORITY,)).fetchone()
    latest = None
    if last:
        latest = {"ts": last[0], **json.loads(last[1])}
        latest["verdict"] = hub.judge(latest)
        if rows:
            latest["uncorr_rise"] = hub.counter_rise(rows[0][1].get("ds_uncorr"), rows[-1][1].get("ds_uncorr"))
            latest["corr_rise"] = hub.counter_rise(rows[0][1].get("ds_corr"), rows[-1][1].get("ds_corr"))
    keep = ("us_pmax", "us_pmin", "ds_pmin", "ds_snr_min", "ofdm_mer")
    return jsonify(state=hub_state, limits=hub.LIMITS, latest=latest, hours=hours, faults=faults,
                   faults_kept=kept[0], faults_since=kept[1],
                   history=[[ts] + [d.get(k) for k in keep] for ts, d in rows], fields=keep,
                   events=[{"ts": t, "prio": p, "fault": p <= hub.FAULT_PRIORITY, "text": x} for t, p, x in evs])


# ---- Trends: overview charts (data shaped by trends.py) -------------------------------------
_trend_cache = {}    # days -> (made, response); recomputing on every phone refresh is wasteful
_speed_cache = {"made": 0, "results": [], "error": None}


def speed_results(since):
    """Completed speed tests from Speedtest Tracker's API, newest first, cached for 10 minutes.
    The API returns 25 per page, so walk back until the tests are older than `since`."""
    if time.time() - _speed_cache["made"] < 600:
        return _speed_cache["results"], _speed_cache["error"]
    out, err = [], None
    if not (SPEEDTEST_URL and SPEEDTEST_TOKEN):
        err = "SPEEDTEST_TOKEN not set"
    else:
        try:
            for page in range(1, 41):
                req = urllib.request.Request("%s/api/v1/results?sort=-created_at&page=%d" % (SPEEDTEST_URL.rstrip("/"), page),
                                             headers={"Authorization": "Bearer " + SPEEDTEST_TOKEN, "Accept": "application/json"})
                with urllib.request.urlopen(req, timeout=10) as r:
                    d = json.load(r)
                rows = d.get("data", [])
                out += rows
                last = (d.get("meta") or {}).get("last_page", page)
                oldest = rows[-1].get("created_at", "") if rows else ""
                if not rows or page >= last or oldest < time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(since)):
                    break
        except urllib.error.HTTPError as e:
            err = "Speedtest Tracker said HTTP %d (does the token have results:read?)" % e.code
        except Exception as e:
            err = str(e)
    _speed_cache.update(made=time.time(), results=out, error=err)
    return out, err


@app.get("/api/trends")
def api_trends():
    days = min(KEEP_DAYS, max(1, int(request.args.get("days", 7))))
    hit = _trend_cache.get(days)
    if hit and time.time() - hit[0] < 60:
        return jsonify(hit[1])
    now = int(time.time())
    bar_step, line_step = trends.steps_for(days)
    since = trends.bucket_start(now - (days - 1) * 86400, bar_step) if bar_step == trends.DAY else now - days * 86400
    bars = trends.buckets(since, now, bar_step)
    lines = trends.buckets(since, now, line_step)
    layer_of = {n: t.get("layer", "wan") for n, t in targets.items()}
    lan = [n for n, l in layer_of.items() if l == "lan"]
    with db() as c:
        loss = c.execute("SELECT ts, name FROM pings WHERE lost > 0 AND ts >= ?", (since,)).fetchall()
        faults = [r[0] for r in c.execute("SELECT ts FROM hub_events WHERE prio <= ? AND ts >= ?", (hub.FAULT_PRIORITY, since))]
        drops = c.execute("SELECT ts, board FROM lights_events WHERE kind = 'offline' AND ts >= ?", (since,)).fetchall()
        drops = [d for d in drops if board_wanted(d[1], lights_only())]
        lan_rows = c.execute("SELECT ts / ? * ?, name, SUM(sent), SUM(lost) FROM pings WHERE ts >= ? AND name IN (%s)"
                             " GROUP BY 1, 2" % ",".join("?" * len(lan)), [line_step, line_step, since] + lan).fetchall() if lan else []
        hub_rows = [(ts, json.loads(d)) for ts, d in c.execute("SELECT ts, data FROM hub WHERE ts >= ?", (since,))]
        notes = c.execute("SELECT ts, text FROM notes WHERE ts >= ? ORDER BY ts", (since,)).fetchall()
    hub_step = line_step if days <= 1 else bar_step if days > 7 else 3 * 3600
    hub_keys = trends.buckets(since, now, hub_step)
    results, speed_err = speed_results(since)
    out = {
        "days": days, "since": since, "now": now, "notes": notes,
        "drops": {"keys": bars, "step": bar_step, "series": trends.drop_counts(bars, bar_step, loss, layer_of, faults, [d[0] for d in drops])},
        "heat": trends.heatmap(drops),
        "deco": {"keys": lines, "series": trends.loss_lines(lines, lan_rows),
                 "labels": {n: targets[n].get("label", n) for n in lan}},
        "hub": {"keys": hub_keys, "series": trends.hub_series(hub_keys, hub_step, hub_rows), "limits": hub.LIMITS},
        "speed": {"points": trends.speed_points(results, since), "error": speed_err},
    }
    _trend_cache[days] = (time.time(), out)
    return jsonify(out)


def board_for(t):
    return (t.get("board") or t.get("label") or t["name"]).lower()


@app.get("/api/lights")
def api_lights():
    now = time.time()
    with db() as c:
        boards = []
        for (b,) in c.execute("SELECT DISTINCT board FROM lights WHERE ts > ?", (now - 86400,)).fetchall():
            if not board_wanted(b, lights_only()):
                continue
            ts, heard, signal, up, joins = c.execute(
                "SELECT ts, heard, signal, up, joins FROM lights WHERE board=? ORDER BY ts DESC LIMIT 1", (b,)).fetchone()
            boards.append({"board": b, "age_s": round(now - ts), "heard": heard, "signal": signal, "up": up, "joins": joins})
        # the server writes the log, so it is never in it: it is there when its log can be read
        server = lights_state.get("board")
        if server and lights_state["ok"] is not None and board_wanted(server, lights_only()):
            boards.append({"board": server, "server": True, "age_s": round(now - lights_state["checked"]),
                           "heard": 0 if lights_state["ok"] else None, "signal": None, "up": None, "joins": None})
        # the WiFi probes (Picos) are listed with the boards; they report signal only
        with lock:
            probes = [device_state(d, now) for d in devices.values()]
        boards += [{"board": p["label"], "probe": True, "state": p["state"], "age_s": p["age_s"],
                    "heard": None, "signal": p["rssi"], "up": None, "joins": None} for p in probes]
        evs = c.execute("SELECT ts, board, kind, text FROM lights_events WHERE kind != 'event' ORDER BY ts DESC LIMIT 1000").fetchall()
        evs = [e for e in evs if board_wanted(e[1], lights_only())][:30]
        wired = [n for n, t in targets.items() if t.get("layer") != "wifi"]
        out = []
        for ts, b, k, text in evs:
            lossy = []
            if wired:
                q = "SELECT DISTINCT name FROM pings WHERE lost>0 AND ts BETWEEN ? AND ? AND name IN (%s)" % ",".join("?" * len(wired))
                lossy = [r[0] for r in c.execute(q, [ts - 120, ts + 60] + wired).fetchall()]
            out.append({"ts": ts, "board": b, "kind": k, "text": text, "network_loss": lossy})
    return jsonify(state=lights_state, boards=sorted(boards, key=lambda x: x["board"]), events=out)


def alert_catalog():
    """Everything that can have its alerts switched on or off."""
    items = [("check:" + n, "%s (%s)" % (t.get("label", n), t["host"]), "Checks: " + t.get("layer", "wan").upper())
             for n, t in targets.items()]
    items += [("check:" + n, d["label"], "Checks: WIFI") for n, d in devices.items()]
    with db() as c:
        boards = [r[0] for r in c.execute("SELECT DISTINCT board FROM lights ORDER BY board").fetchall()]
    boards = [b for b in boards if board_wanted(b, lights_only())]
    items += [("board:" + b, b, "Lights boards") for b in boards]
    return items


@app.get("/api/alerts")
def api_alerts():
    return jsonify(alerts.summary(alert_catalog()))


@app.post("/api/alerts/prefs")
def api_alerts_prefs():
    bad = need_token()
    if bad:
        return bad
    changes = (request.get_json(silent=True) or {}).get("changes", {})
    allowed = {o["key"] for o in alerts.options(alert_catalog())}
    if not isinstance(changes, dict) or not set(changes) <= allowed:
        return jsonify(error="unknown alert option"), 400
    alerts.set_prefs(changes)
    return jsonify(alerts.summary(alert_catalog()))


@app.post("/api/alerts/mute")
def api_alerts_mute():
    bad = need_token()
    if bad:
        return bad
    b = request.get_json(silent=True) or {}
    if b.get("until"):
        if not valid_hm(b["until"]):
            return jsonify(error="until must be HH:MM"), 400
        alerts.mute(until_clock=b["until"])
    else:
        alerts.mute(minutes=max(0, min(int(b.get("minutes", 0)), 10080)))
    return jsonify(alerts.summary(alert_catalog()))


@app.post("/api/alerts/schedule")
def api_alerts_schedule():
    bad = need_token()
    if bad:
        return bad
    b = request.get_json(silent=True) or {}
    days = b.get("days", [])
    if not (valid_hm(b.get("start")) and valid_hm(b.get("end"))):
        return jsonify(error="times must be HH:MM"), 400
    if not isinstance(days, list) or not all(isinstance(d, int) and 0 <= d <= 6 for d in days):
        return jsonify(error="days must be numbers 0-6"), 400
    alerts.set_schedule(b.get("enabled"), b["start"], b["end"], days)
    return jsonify(alerts.summary(alert_catalog()))


@app.post("/api/alerts/test")
def api_alerts_test():
    bad = need_token()
    if bad:
        return bad
    return jsonify(result=alerts.send_test())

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
    hours = min(KEEP_DAYS * 24, max(1, int(request.args.get("hours", 24))))
    since = int(time.time()) - hours * 3600
    step = max(60, hours * 3600 // CHART_POINTS // 60 * 60)   # 60 s = the stored minute rows as they are
    with db() as c:
        # Same shape at every range: [ts, sent, lost, avg, max]; long ranges are summed/averaged per step.
        pings = c.execute("SELECT ts / ? * ?, SUM(sent), SUM(lost), SUM(avg * (sent - lost)) / NULLIF(SUM(sent - lost), 0), MAX(mx)"
                          " FROM pings WHERE name=? AND ts>=? GROUP BY 1 ORDER BY 1",
                          (step, step, name, since)).fetchall()
        beats = c.execute("SELECT ts, rssi FROM beats WHERE name=? AND ts>=? ORDER BY ts",
                          (name, since)).fetchall()
        notes = c.execute("SELECT ts, text FROM notes WHERE ts>=? ORDER BY ts", (since,)).fetchall()
        board = board_for(targets[name]) if name in targets else (devices[name]["label"].lower() if name in devices else None)
        names = [r[0] for r in c.execute("SELECT DISTINCT board FROM lights WHERE ts >= ?", (since,)).fetchall()]
        mine = [n for n in names if n.lower() == board] if board else []
        lev = c.execute("SELECT ts, board, text FROM lights_events WHERE kind != 'event' AND ts>=? ORDER BY ts", (since,)).fetchall()
        lev = [e for e in lev if board_wanted(e[1], lights_only())]
        if targets.get(name, {}).get("layer") == "wifi" or name in devices:
            lev = [e for e in lev if e[1] in mine]  # a WiFi chart shows only its own board's events
        signal = [r for n in mine for r in c.execute(
            "SELECT ts / ? * ?, AVG(signal) FROM lights WHERE board=? AND ts>=? AND signal IS NOT NULL GROUP BY 1 ORDER BY 1",
            (step, step, n, since))]
        wired = name in targets and targets[name].get("layer") in ("wan", "hub")
        hubev = c.execute("SELECT ts, text FROM hub_events WHERE prio <= ? AND ts >= ? ORDER BY ts",
                          (hub.FAULT_PRIORITY, since)).fetchall() if wired else []
    return jsonify(pings=pings, beats=beats, notes=notes, lights=lev, signal=signal, hub=hubev)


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
    global cfg, alerts
    cfg = load_config()
    init_db()
    alerts = Alerts(db, NTFY_URL, NTFY_TOPIC, NTFY_TOKEN)
    for t in cfg.get("target", []):
        targets[t["name"]] = {**t, "recent": collections.deque(maxlen=RECENT)}
    for d in cfg.get("device", []):
        devices[d["name"]] = {"name": d["name"], "label": d.get("label", d["name"]),
                              "interval_s": d.get("interval_s", 20), "last": None, "rssi": None}
    for name in targets:
        threading.Thread(target=monitor, args=(name,), daemon=True).start()
    threading.Thread(target=prune, daemon=True).start()
    threading.Thread(target=lights_poll, daemon=True).start()
    threading.Thread(target=hub_poll, daemon=True).start()
    alerts.start(build_status)


start()

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 8080)), threaded=True)

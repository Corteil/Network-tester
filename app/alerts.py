"""Phone alerts for netmon-web, sent through ntfy (https://ntfy.sh or your own server).

- Alerts are grouped per layer, so a dead internet line sends one message, not three.
- If the internet is down the push cannot go out: alerts wait in a queue and are sent
  (with the time of the event) as soon as the connection is back.
- Alerts can be muted for a while, or silenced on a schedule (quiet hours). Alerts raised
  while quiet are kept, and sent as one summary message when the quiet period ends.
"""
import json
import threading
import time
import urllib.error
import urllib.request

ALERT_AFTER_S = 30     # a check must stay down this long before it is worth a message
WARMUP_S = 60          # after startup, wait for the first results before alerting
MAX_AGE_S = 86400      # give up on an unsent alert after a day
COOLDOWN_S = 300       # one "board offline" message per board per this long
HUB_FAULT_GAP_S = 1800  # line faults come in bursts: at most one message per this long, the rest wait
HUB_CONFIRM = 2         # a hub reading must be out of range this many polls in a row (no flapping)
# Alert choices stored as {key: bool}. Anything not stored is on, except these noisy extras.
DEFAULT_PREFS = {"kind:rejoin": False, "kind:restart": False}
KINDS = [("kind:recovery", "Messages when something comes back up", "Types of alert"),
         ("kind:offline", "Lights board offline / back online", "Types of alert"),
         ("kind:rejoin", "Lights board rejoined WiFi (can be noisy)", "Types of alert"),
         ("kind:restart", "Lights board restarted", "Types of alert"),
         ("layer:wan", "Internet (WAN) checks", "Layers"),
         ("layer:hub", "ISP hub checks", "Layers"),
         ("layer:lan", "Local network (LAN) checks", "Layers"),
         ("layer:wifi", "WiFi device checks", "Layers"),
         ("hub:faults", "Line faults in the hub's own log (Loss of Sync, time-outs)", "Virgin hub line"),
         ("hub:signal", "Signal out of range, and back in range", "Virgin hub line")]
DEFAULT_SCHEDULE = {"enabled": False, "start": "22:00", "end": "07:00", "days": [0, 1, 2, 3, 4, 5, 6]}


def hm(text):
    h, m = text.split(":")
    return int(h) * 60 + int(m)


def valid_hm(text):
    try:
        h, m = text.split(":")
        return len(text) == 5 and 0 <= int(h) < 24 and 0 <= int(m) < 60
    except (AttributeError, ValueError):
        return False


def in_window(tm, sched):
    """Is local time `tm` inside the schedule? A window past midnight belongs to the day it starts."""
    a, b = hm(sched["start"]), hm(sched["end"])
    if a == b:
        return False
    days, today, t = set(sched["days"]), tm.tm_wday, tm.tm_hour * 60 + tm.tm_min
    if a < b:
        return today in days and a <= t < b
    return (today in days and t >= a) or (((today - 1) % 7) in days and t < b)


def next_clock(text, now):
    """Epoch of the next time the local clock reads HH:MM."""
    tm = time.localtime(now)
    at = time.mktime((tm.tm_year, tm.tm_mon, tm.tm_mday, int(text[:2]), int(text[3:]), 0, 0, 0, -1))
    return at if at > now else at + 86400


HUB_NAMES = {"us_power": "Upstream power", "ds_power": "Downstream power", "ds_snr": "Downstream SNR",
             "ds_locked": "Channel lock"}


def span(sec):
    sec = int(sec)
    if sec < 90:
        return "%d s" % sec
    if sec < 5400:
        return "%d min" % round(sec / 60)
    return "%.1f h" % (sec / 3600)


class Alerts:
    def __init__(self, db, url, topic, token=""):
        self.db, self.url, self.topic, self.token = db, url.rstrip("/"), topic.strip(), token
        self.started = time.time()
        self.down = {}          # check name -> {"since", "alerted", "layer", "label"}
        self.offline = set()    # lights boards we have sent an "offline" message for
        self.last = {}
        self.hub_faults = []    # new line faults waiting for the next message
        self.hub_bad = {}       # hub reading -> polls in a row out of range
        with self.db() as c:
            c.execute("CREATE TABLE IF NOT EXISTS settings (k TEXT PRIMARY KEY, v TEXT)")
            c.execute("CREATE TABLE IF NOT EXISTS alerts (ts REAL, title TEXT, text TEXT, priority TEXT, tags TEXT, status TEXT)")

    # ---- settings -----------------------------------------------------------------
    def get(self, key, default=None):
        with self.db() as c:
            row = c.execute("SELECT v FROM settings WHERE k=?", (key,)).fetchone()
        return row[0] if row else default

    def put(self, key, value):
        with self.db() as c:
            c.execute("INSERT OR REPLACE INTO settings VALUES (?,?)", (key, str(value)))

    def prefs(self):
        try:
            return json.loads(self.get("prefs", "{}"))
        except ValueError:
            return {}

    def is_on(self, key):
        return bool(self.prefs().get(key, DEFAULT_PREFS.get(key, True)))

    def set_prefs(self, changes):
        prefs = self.prefs()
        prefs.update({k: bool(v) for k, v in changes.items()})
        self.put("prefs", json.dumps(prefs))

    def schedule(self):
        try:
            return dict(DEFAULT_SCHEDULE, **json.loads(self.get("schedule", "{}")))
        except ValueError:
            return dict(DEFAULT_SCHEDULE)

    def mode(self, now=None):
        """('muted', until) | ('quiet', None) | ('on', None)"""
        now = now or time.time()
        until = float(self.get("mute_until", 0))
        if until > now:
            return "muted", until
        s = self.schedule()
        if s["enabled"] and in_window(time.localtime(now), s):
            return "quiet", None
        return "on", None

    def mute(self, minutes=None, until_clock=None):
        now = time.time()
        if until_clock:
            until = next_clock(until_clock, now)
        elif minutes:
            until = now + minutes * 60
        else:
            until = 0
        self.put("mute_until", until)

    def set_schedule(self, enabled, start, end, days):
        self.put("schedule", json.dumps({"enabled": bool(enabled), "start": start, "end": end, "days": sorted(set(days))}))

    # ---- raising and sending -----------------------------------------------------------
    def raise_alert(self, title, text, priority="default", tags=""):
        status = "queued" if self.mode()[0] == "on" else "muted"
        with self.db() as c:
            c.execute("INSERT INTO alerts VALUES (?,?,?,?,?,?)", (time.time(), title, text, priority, tags, status))

    def _post(self, title, text, priority, tags):
        """'sent' | 'retry' (connection problem) | 'failed' (the server refused it)."""
        headers = {"Title": title.encode("ascii", "replace").decode(), "Priority": priority}
        if tags:
            headers["Tags"] = tags
        if self.token:
            headers["Authorization"] = "Bearer " + self.token
        req = urllib.request.Request("%s/%s" % (self.url, self.topic), data=text.encode("utf-8"), headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=10):
                return "sent"
        except urllib.error.HTTPError as e:
            return "retry" if e.code == 429 or e.code >= 500 else "failed"
        except Exception:  # no connection, DNS, timeout
            return "retry"

    def send_test(self):
        if not self.topic:
            return "NTFY_TOPIC is not set"
        r = self._post("Network monitor test", "Test alert from the home network dashboard.", "default", "bell")
        with self.db() as c:
            c.execute("INSERT INTO alerts VALUES (?,?,?,?,?,?)", (time.time(), "Test alert", "Sent by you", "default", "bell", r))
        return {"sent": "sent", "retry": "could not reach the ntfy server", "failed": "the ntfy server refused it (topic or token?)"}[r]

    def _mark(self, rowid, status):
        with self.db() as c:
            c.execute("UPDATE alerts SET status=? WHERE rowid=?", (status, rowid))

    def _digest(self):
        """Quiet time is over: one message for everything held back."""
        with self.db() as c:
            rows = c.execute("SELECT rowid, ts, title FROM alerts WHERE status='muted' ORDER BY ts").fetchall()
            if not rows:
                return
            lines = ["%s %s" % (time.strftime("%H:%M", time.localtime(ts)), t) for _, ts, t in rows[:8]]
            if len(rows) > 8:
                lines.append("... and %d more" % (len(rows) - 8))
            c.executemany("UPDATE alerts SET status='digested' WHERE rowid=?", [(r[0],) for r in rows])
            c.execute("INSERT INTO alerts VALUES (?,?,?,?,?,?)", (time.time(), "While you were away: %d alert%s" % (
                len(rows), "" if len(rows) == 1 else "s"), "\n".join(lines), "default", "bell", "queued"))

    def send_pending(self):
        if self.mode()[0] == "on":
            self._digest()
        with self.db() as c:
            rows = c.execute("SELECT rowid, ts, title, text, priority, tags FROM alerts WHERE status='queued' "
                             "ORDER BY ts LIMIT 5").fetchall()
        now = time.time()
        for rid, ts, title, text, priority, tags in rows:
            if now - ts > MAX_AGE_S:
                self._mark(rid, "expired")
            elif self.mode()[0] != "on":
                self._mark(rid, "muted")
            elif not self.topic:
                self._mark(rid, "logged")      # no phone set up: kept on the page only
            else:
                if now - ts > 60:
                    text += "\n(happened at %s)" % time.strftime("%H:%M", time.localtime(ts))
                r = self._post(title, text, priority, tags)
                if r == "retry":
                    return                     # internet down: keep the order, try again soon
                self._mark(rid, r)

    # ---- what to alert about -------------------------------------------------------------
    def check(self, st):
        """Called every few seconds with the dashboard status."""
        now = time.time()
        actual = {r["name"]: r for r in st["rows"] if r["state"] == "down"}
        down_now = {n: r for n, r in actual.items() if self.is_on("check:" + n) and self.is_on("layer:" + r["layer"])}
        for name, r in down_now.items():
            self.down.setdefault(name, {"since": now, "alerted": False, "layer": r["layer"], "label": r.get("label") or name})
        back = []
        for name in list(self.down):
            if name in down_now:
                continue
            e = self.down.pop(name)     # recovered, or alerts for it were switched off
            wanted = self.is_on("check:" + name) and self.is_on("layer:" + e["layer"]) and self.is_on("kind:recovery")
            if name not in actual and e["alerted"] and wanted:
                back.append(e | {"for": now - e["since"]})
        if now - self.started < WARMUP_S:
            return
        fresh = {}
        for e in self.down.values():
            if not e["alerted"] and now - e["since"] >= ALERT_AFTER_S:
                e["alerted"] = True
                fresh.setdefault(e["layer"], []).append(e)
        for layer, items in fresh.items():
            names = ", ".join(e["label"] for e in items)
            self.raise_alert("Network: %s down" % layer.upper(), "Down: %s.\n%s" % (names, st["diagnosis"]),
                             "high" if layer in ("wan", "hub", "lan") else "default", "rotating_light" if layer != "wifi" else "warning")
        gone = {}
        for e in back:
            gone.setdefault(e["layer"], []).append(e)
        for layer, items in gone.items():
            text = ", ".join("%s (down %s)" % (e["label"], span(e["for"])) for e in items)
            self.raise_alert("Network: %s back" % layer.upper(), "Back up: %s." % text, "default", "white_check_mark")

    def lights_event(self, ts, board, kind, text):
        if ts < self.started - 60:
            return                              # old log lines read at startup
        now = time.time()
        gate = {"offline": "kind:offline", "online": "kind:offline", "rejoin": "kind:rejoin", "restart": "kind:restart"}.get(kind)
        if gate is None or not self.is_on(gate) or not self.is_on("board:" + board):
            return
        if kind in ("rejoin", "restart"):
            if now - self.last.get(kind + ":" + board, 0) < COOLDOWN_S:
                return
            self.last[kind + ":" + board] = now
            self.raise_alert("Lights: %s %s" % (board, text.split(" (")[0]), "%s %s." % (board, text), "low", "bulb")
        elif kind == "offline":
            if now - self.last.get("off:" + board, 0) < COOLDOWN_S:
                return
            self.last["off:" + board] = now
            self.offline.add(board)
            self.raise_alert("Lights: %s offline" % board, "%s stopped answering the lights server." % board, "default", "bulb")
        elif kind == "online" and board in self.offline:
            self.offline.discard(board)
            self.raise_alert("Lights: %s back" % board, "%s is %s." % (board, text), "default", "white_check_mark")

    def hub_reading(self, verdict, describe, why, new_faults, now=None):
        """Called after each Virgin hub poll.
        verdict: {field: 'ok'|'warn'}; describe/why: {field: text}; new_faults: (ts, prio, text) first
        seen in this poll. Which readings have been reported out of range is kept in settings, so a
        restart neither repeats an alert nor forgets to say 'back in range'."""
        now = now or time.time()
        # Line faults. Only recent ones: on a fresh database the hub's whole old log is 'new'.
        if self.is_on("hub:faults"):
            self.hub_faults += [f for f in new_faults if f[0] >= now - 3600]
        else:
            self.hub_faults = []
        if self.hub_faults and now - self.last.get("hub_faults", 0) >= HUB_FAULT_GAP_S:
            fs = sorted(self.hub_faults)
            self.hub_faults, self.last["hub_faults"] = [], now
            lines = ["%s %s" % (time.strftime("%H:%M", time.localtime(ts)), text) for ts, _, text in fs[:6]]
            if len(fs) > 6:
                lines.append("... and %d more" % (len(fs) - 6))
            self.raise_alert("Virgin: %s" % ("line fault" if len(fs) == 1 else "%d line faults" % len(fs)),
                             "\n".join(lines) + "\nFrom the hub's own log: a problem on Virgin's cable, not in the "
                             "house. If they keep coming, report them to Virgin; the dashboard keeps the list.",
                             "default", "zap")
        # Signal readings.
        try:
            reported = set(json.loads(self.get("hub_reported", "[]")))
        except ValueError:
            reported = set()
        bad, good = [], []
        for field, v in verdict.items():
            if v == "warn":
                self.hub_bad[field] = self.hub_bad.get(field, 0) + 1
                if field not in reported and self.hub_bad[field] >= HUB_CONFIRM:
                    bad.append(field)
            else:
                self.hub_bad.pop(field, None)
                if field in reported:
                    good.append(field)
        if not self.is_on("hub:signal"):
            if reported:
                self.put("hub_reported", "[]")   # switched off: forget, so switching on reports afresh
            return
        if bad:
            self.raise_alert("Virgin: %s out of range" % ", ".join(HUB_NAMES.get(f, f) for f in bad),
                             "\n".join("%s %s" % (describe.get(f, f), why.get(f, "")) for f in bad), "default", "warning")
        if good and self.is_on("kind:recovery"):
            self.raise_alert("Virgin: %s back in range" % ", ".join(HUB_NAMES.get(f, f) for f in good),
                             "\n".join(describe.get(f, f) for f in good), "default", "white_check_mark")
        if bad or good:
            self.put("hub_reported", json.dumps(sorted((reported | set(bad)) - set(good))))

    # ---- threads and summary ----------------------------------------------------------------
    def start(self, get_status):
        def sender():
            while True:
                try:
                    self.send_pending()
                except Exception as e:
                    print("alert sender:", e)
                time.sleep(10)

        def watcher():
            while True:
                try:
                    self.check(get_status())
                except Exception as e:
                    print("alert watcher:", e)
                time.sleep(5)

        threading.Thread(target=sender, daemon=True).start()
        threading.Thread(target=watcher, daemon=True).start()

    def options(self, catalog):
        prefs = self.prefs()
        return [{"key": k, "label": label, "group": group, "on": bool(prefs.get(k, DEFAULT_PREFS.get(k, True)))}
                for k, label, group in KINDS + list(catalog)]

    def summary(self, catalog=()):
        mode, until = self.mode()
        with self.db() as c:
            recent = c.execute("SELECT ts, title, text, status FROM alerts ORDER BY ts DESC LIMIT 15").fetchall()
        return {"configured": bool(self.topic), "mode": mode, "mute_until": until, "schedule": self.schedule(),
                "recent": recent, "options": self.options(catalog)}

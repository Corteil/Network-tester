"""Run:  python3 -m unittest discover -s tests   (from the repo root)"""
import http.server
import os
import sqlite3
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "app"))
import alerts as A  # noqa: E402


class Ntfy(http.server.BaseHTTPRequestHandler):
    got = []

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length", 0))).decode()
        Ntfy.got.append((self.path, self.headers.get("Title"), self.headers.get("Priority"), body))
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"{}")

    def log_message(self, *a):
        pass


def tm(wday_name, hhmm):
    """A struct_time on a given weekday (2026-12-14 is a Monday) at HH:MM."""
    day = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"].index(wday_name)
    return time.strptime("2026-12-%02d %s" % (14 + day, hhmm), "%Y-%m-%d %H:%M")


class Schedule(unittest.TestCase):
    night = {"start": "22:00", "end": "07:00", "days": [0, 1, 2, 3, 4, 5, 6]}

    def test_overnight_window(self):
        self.assertTrue(A.in_window(tm("Mon", "23:30"), self.night))
        self.assertTrue(A.in_window(tm("Tue", "06:59"), self.night))
        self.assertFalse(A.in_window(tm("Tue", "07:00"), self.night))
        self.assertFalse(A.in_window(tm("Mon", "12:00"), self.night))

    def test_window_belongs_to_the_day_it_starts(self):
        weekdays = dict(self.night, days=[0, 1, 2, 3, 4])      # Mon-Fri nights
        self.assertTrue(A.in_window(tm("Sat", "03:00"), weekdays))   # Friday night's tail
        self.assertFalse(A.in_window(tm("Sat", "23:00"), weekdays))
        self.assertFalse(A.in_window(tm("Mon", "03:00"), weekdays))  # Sunday night: not included

    def test_daytime_window_and_empty(self):
        day = {"start": "09:00", "end": "17:00", "days": [0]}
        self.assertTrue(A.in_window(tm("Mon", "09:00"), day))
        self.assertFalse(A.in_window(tm("Mon", "17:00"), day))
        self.assertFalse(A.in_window(tm("Mon", "10:00"), dict(day, start="10:00", end="10:00")))


class Flow(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        path = os.path.join(self.dir.name, "t.db")
        self.db = lambda: sqlite3.connect(path, timeout=10)
        Ntfy.got.clear()
        self.srv = http.server.HTTPServer(("127.0.0.1", 0), Ntfy)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = "http://127.0.0.1:%d" % self.srv.server_port
        self.a = A.Alerts(self.db, self.url, "secret-topic")
        self.a.started -= 1000          # past the warm-up

    def tearDown(self):
        self.srv.shutdown()
        self.dir.cleanup()

    def status(self, **states):
        rows = [{"name": n, "label": n, "layer": lay, "state": st} for n, (lay, st) in states.items()]
        return {"rows": rows, "diagnosis": "Internet is down but the local network is fine."}

    def statuses(self):
        with self.db() as c:
            return [r[0] for r in c.execute("SELECT status FROM alerts ORDER BY ts, rowid")]

    def test_layer_alert_is_grouped_and_recovery_reports_duration(self):
        down = self.status(a=("wan", "down"), b=("wan", "down"), r=("lan", "ok"))
        self.a.check(down)                                  # first seen: too soon to alert
        self.assertEqual(self.statuses(), [])
        for e in self.a.down.values():
            e["since"] -= 120
        self.a.check(down)
        self.assertEqual(self.statuses(), ["queued"])       # one message for two WAN checks
        self.a.check(down)
        self.assertEqual(self.statuses(), ["queued"])       # and not repeated
        self.a.check(self.status(a=("wan", "ok"), b=("wan", "ok"), r=("lan", "ok")))
        self.assertEqual(self.statuses(), ["queued", "queued"])
        self.a.send_pending()
        self.assertEqual([g[1] for g in Ntfy.got], ["Network: WAN down", "Network: WAN back"])
        self.assertEqual(Ntfy.got[0][2], "high")
        self.assertIn("down 2 min", Ntfy.got[1][3])

    def test_short_blip_sends_nothing(self):
        self.a.check(self.status(a=("wan", "down")))
        self.a.check(self.status(a=("wan", "ok")))
        self.assertEqual(self.statuses(), [])

    def test_mute_holds_alerts_then_one_summary(self):
        self.a.mute(minutes=60)
        self.a.raise_alert("One", "x")
        self.a.raise_alert("Two", "y")
        self.a.send_pending()
        self.assertEqual(Ntfy.got, [])
        self.assertEqual(self.statuses(), ["muted", "muted"])
        self.a.mute(minutes=0)
        self.a.send_pending()
        self.a.send_pending()
        self.assertEqual(len(Ntfy.got), 1)
        self.assertIn("2 alerts", Ntfy.got[0][1])
        self.assertIn("One", Ntfy.got[0][3])
        self.assertEqual(self.statuses(), ["digested", "digested", "sent"])

    def test_quiet_hours(self):
        self.a.set_schedule(True, "00:00", "23:59", [0, 1, 2, 3, 4, 5, 6])
        self.assertEqual(self.a.mode()[0], "quiet")
        self.a.raise_alert("Night", "x")
        self.assertEqual(self.statuses(), ["muted"])
        self.a.set_schedule(False, "00:00", "23:59", [0])
        self.assertEqual(self.a.mode()[0], "on")

    def test_internet_down_keeps_alert_until_it_can_be_sent(self):
        working = self.a.url
        self.a.url = "http://127.0.0.1:1"                   # nothing listening
        self.a.raise_alert("Down", "x")
        self.a.send_pending()
        self.assertEqual(self.statuses(), ["queued"])
        self.a.url = working
        with self.db() as c:
            c.execute("UPDATE alerts SET ts = ts - 300")     # it happened a while ago
        self.a.send_pending()
        self.assertEqual(self.statuses(), ["sent"])
        self.assertIn("(happened at", Ntfy.got[0][3])

    def test_no_topic_logs_only(self):
        a = A.Alerts(self.db, self.url, "")
        a.raise_alert("Down", "x")
        a.send_pending()
        self.assertEqual(self.statuses()[-1], "logged")
        self.assertEqual(Ntfy.got, [])

    def test_lights_events(self):
        now = time.time()
        self.a.lights_event(now, "Plasma1", "offline", "went offline")
        self.a.lights_event(now, "Plasma1", "offline", "went offline")          # cooldown: ignored
        self.a.lights_event(now, "Plasma2", "online", "back online")           # never alerted offline: ignored
        self.a.lights_event(now - 5000, "Plasma3", "offline", "went offline")   # old log line: ignored
        self.a.lights_event(now, "Plasma1", "online", "back online after about 46 s")
        self.a.send_pending()
        self.assertEqual([g[1] for g in Ntfy.got], ["Lights: Plasma1 offline", "Lights: Plasma1 back"])

    def settle(self, st):
        self.a.check(st)
        for e in self.a.down.values():
            e["since"] -= 120
        self.a.check(st)

    def test_switched_off_check_and_layer_send_nothing(self):
        self.a.set_prefs({"check:a": False})
        self.settle(self.status(a=("wan", "down"), r=("lan", "down")))
        self.assertEqual([r for r in self.statuses()], ["queued"])      # only the LAN one
        self.a.send_pending()
        self.assertEqual([g[1] for g in Ntfy.got], ["Network: LAN down"])
        self.a.set_prefs({"layer:lan": False})
        Ntfy.got.clear()
        self.a.check(self.status(a=("wan", "ok"), r=("lan", "ok")))      # LAN recovers while switched off
        self.a.send_pending()
        self.assertEqual(Ntfy.got, [])

    def test_recovery_messages_can_be_switched_off(self):
        self.a.set_prefs({"kind:recovery": False})
        self.settle(self.status(a=("wan", "down")))
        self.a.check(self.status(a=("wan", "ok")))
        self.assertEqual(self.statuses(), ["queued"])                    # the down alert only

    def test_switching_off_while_down_is_silent(self):
        self.settle(self.status(a=("wan", "down")))
        self.a.set_prefs({"check:a": False})
        self.a.check(self.status(a=("wan", "down")))
        self.a.check(self.status(a=("wan", "ok")))
        self.assertEqual(self.statuses(), ["queued"])

    def test_lights_choices(self):
        now = time.time()
        self.a.lights_event(now, "Plasma1", "rejoin", "rejoined WiFi (1 time)")   # extras are off by default
        self.assertEqual(self.statuses(), [])
        self.a.set_prefs({"kind:rejoin": True})
        self.a.lights_event(now, "Plasma1", "rejoin", "rejoined WiFi (1 time)")
        self.a.lights_event(now, "Plasma1", "rejoin", "rejoined WiFi (1 time)")   # cooldown
        self.assertEqual(self.statuses(), ["queued"])
        self.a.set_prefs({"board:Plasma2": False})
        self.a.lights_event(now, "Plasma2", "offline", "went offline")
        self.assertEqual(self.statuses(), ["queued"])
        self.a.set_prefs({"kind:offline": False})
        self.a.lights_event(now, "Plasma3", "offline", "went offline")
        self.assertEqual(self.statuses(), ["queued"])

    def test_options_list(self):
        opts = {o["key"]: o["on"] for o in self.a.options([("check:a", "A", "Checks: WAN")])}
        self.assertTrue(opts["check:a"] and opts["kind:recovery"])
        self.assertFalse(opts["kind:rejoin"])

    def test_test_alert(self):
        self.assertEqual(self.a.send_test(), "sent")
        self.assertEqual(Ntfy.got[0][0], "/secret-topic")

    # ---- Virgin hub -------------------------------------------------------------------------
    DESC = {"us_power": "Upstream power 52.3 dBmV (fine 35 to 51).", "ds_snr": "Downstream SNR lowest 34.8 dB (fine above 33)."}
    WHY = {"us_power": "Cable problem."}

    def hub(self, verdict, faults=(), now=None):
        self.a.hub_reading(verdict, self.DESC, self.WHY, list(faults), now)

    def test_hub_faults_grouped_and_spaced(self):
        now = time.time()
        self.hub({}, [(now - 30, 3, "SYNC Timing Synchronization failure - Loss of Sync"),
                      (now - 20, 3, "No Ranging Response received - T3 time-out"),
                      (now - 7200, 3, "old fault from the hub's past log")], now)
        self.hub({}, [(now + 60, 3, "Loss of Sync")], now + 300)          # inside the gap: waits
        self.a.send_pending()
        self.assertEqual([g[1] for g in Ntfy.got], ["Virgin: 2 line faults"])
        self.assertIn("T3 time-out", Ntfy.got[0][3])
        self.assertNotIn("old fault", Ntfy.got[0][3])
        self.hub({}, [], now + A.HUB_FAULT_GAP_S + 1)                    # gap over: the waiting one goes
        self.a.send_pending()
        self.assertEqual(Ntfy.got[-1][1], "Virgin: line fault")

    def test_hub_signal_needs_two_readings_and_survives_restart(self):
        self.hub({"us_power": "warn", "ds_snr": "ok"})
        self.assertEqual(self.statuses(), [])                            # one reading: could be a blip
        self.hub({"us_power": "warn", "ds_snr": "ok"})
        self.hub({"us_power": "warn", "ds_snr": "ok"})                   # not repeated
        self.a.send_pending()
        self.assertEqual([g[1] for g in Ntfy.got], ["Virgin: Upstream power out of range"])
        self.assertIn("52.3 dBmV (fine 35 to 51). Cable problem.", Ntfy.got[0][3])
        restarted = A.Alerts(self.db, self.url, "secret-topic")          # restart: still remembered
        for _ in range(3):
            restarted.hub_reading({"us_power": "warn"}, self.DESC, self.WHY, [])
        restarted.hub_reading({"us_power": "ok"}, self.DESC, self.WHY, [])
        restarted.send_pending()
        self.assertEqual([g[1] for g in Ntfy.got], ["Virgin: Upstream power out of range",
                                                    "Virgin: Upstream power back in range"])

    def test_hub_alerts_can_be_switched_off(self):
        self.a.set_prefs({"hub:faults": False, "hub:signal": False})
        now = time.time()
        for _ in range(3):
            self.hub({"us_power": "warn"}, [(now, 3, "Loss of Sync")], now)
        self.assertEqual(self.statuses(), [])
        self.a.set_prefs({"hub:signal": True})                           # on again: reports afresh
        self.hub({"us_power": "warn"})
        self.hub({"us_power": "warn"})
        self.assertEqual(self.statuses(), ["queued"])


if __name__ == "__main__":
    unittest.main()

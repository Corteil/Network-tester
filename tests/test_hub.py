"""hub.py against a made-up reply shaped like a real Virgin Hub 3 one (no real addresses or MACs)."""
import json
import os
import sys
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))
import hub  # noqa: E402

DS = [["1", "139000000", "-3.7", "34.8", "QAM256", "Locked", "34.8", "5", "0"],
      ["2", "147000000", "-1.9", "40.9", "QAM256", "Locked", "40.9", "0", "2"],
      ["3", "155000000", "-5.3", "38.0", "QAM256", "Not Locked", "38.0", "0", "0"]]
US = [["1", "49600000", "47.77", "5120 KSym/sec", "64QAM", "US_TYPE_ATDMA", "0", "0", "0", "0"],
      ["2", "23600000", "52.27", "5120 KSym/sec", "64QAM", "US_TYPE_ATDMA", "0", "0", "0", "0"]]
LOG = [["Mon Dec 14 23:03:55 2026\n", "6", "US profile assignment change.  US Chan ID: 10;CM-MAC=aa:bb:cc:dd:ee:ff;CMTS-MAC=00:11:22:33:44:55;CM-VER=3.1;"],
       ["Mon Dec 14 22:19:37 2026\n", "3", "SYNC Timing Synchronization failure - Loss of Sync;CM-MAC=aa:bb:cc:dd:ee:ff;"],
       ["Thu Jan  1 00:01:10 1970\n", "3", "No Ranging Response received - T3 time-out;CM-MAC=aa:bb:cc:dd:ee:ff;"],
       ["not a date", "3", "garbled"]]
OFDM = [["41", "96", "4K", "1840", "QAM4096", "759", "Locked", "42", "-2.8", "247157888", "0"]]


def reply(ds=DS, us=US, log=LOG, ofdm=OFDM):
    raw = ["451000000", "23600000", "Locked", "Locked"] + [""] * 16
    return raw + [json.dumps(ds), json.dumps(us), json.dumps(log), json.dumps(ofdm), "[]"]


class Summary(unittest.TestCase):
    def test_ranges_counts_and_errors(self):
        s = hub.summary(reply())
        self.assertEqual((s["ds_n"], s["ds_locked"]), (3, 2))
        self.assertEqual((s["ds_pmin"], s["ds_pmax"]), (-5.3, -1.9))
        self.assertEqual((s["ds_snr_min"], s["ds_snr_max"]), (34.8, 40.9))
        self.assertEqual((s["ds_corr"], s["ds_uncorr"]), (5, 2))
        self.assertEqual((s["us_n"], s["us_pmin"], s["us_pmax"]), (2, 47.8, 52.3))
        self.assertEqual((s["ofdm_mer"], s["ofdm_power"]), (42.0, -2.8))

    def test_missing_or_odd_parts_go_blank(self):
        s = hub.summary(["only", "a", "few", "fields"])
        self.assertEqual(s["ds_n"], 0)
        self.assertIsNone(s["us_pmax"])
        self.assertIsNone(s["ofdm_mer"])
        self.assertEqual(hub.summary(None)["ds_n"], 0)
        bad = reply()
        bad[20] = "[[not json"
        self.assertEqual(hub.summary(bad)["ds_n"], 0)


class Events(unittest.TestCase):
    def test_parsed_sorted_and_private_parts_removed(self):
        ev = hub.events(reply())
        self.assertEqual(len(ev), 2)                          # 1970 and garbled dates dropped
        self.assertLess(ev[0][0], ev[1][0])                   # oldest first
        self.assertEqual(ev[0][1], 3)
        self.assertEqual(ev[0][2], "SYNC Timing Synchronization failure - Loss of Sync")
        self.assertEqual(ev[1][2], "US profile assignment change.  US Chan ID: 10")
        self.assertFalse(any("MAC" in e[2] for e in ev))
        self.assertEqual(time.localtime(ev[0][0])[3:5], (22, 19))   # read as local time, like the hub

    def test_fault_priority(self):
        faults = [e for e in hub.events(reply()) if e[1] <= hub.FAULT_PRIORITY]
        self.assertEqual(len(faults), 1)


class Judge(unittest.TestCase):
    def test_real_line_upstream_high(self):
        v = hub.judge(hub.summary(reply()))
        self.assertEqual(v["us_power"], "warn")               # 52.3 > 51
        self.assertEqual(v["ds_power"], "ok")
        self.assertEqual(v["ds_snr"], "ok")
        self.assertEqual(v["ds_locked"], "warn")              # one channel not locked

    def test_good_line(self):
        s = {"ds_n": 2, "ds_locked": 2, "ds_pmin": 0.0, "ds_pmax": 5.0, "ds_snr_min": 38.0, "us_pmin": 40.0, "us_pmax": 45.0}
        self.assertEqual(set(hub.judge(s).values()), {"ok"})

    def test_low_snr_and_power(self):
        s = {"ds_pmin": -8.0, "ds_pmax": 1.0, "ds_snr_min": 30.0}
        v = hub.judge(s)
        self.assertEqual((v["ds_power"], v["ds_snr"]), ("warn", "warn"))
        self.assertNotIn("us_power", v)


class Counters(unittest.TestCase):
    def test_rise_and_restart(self):
        self.assertEqual(hub.counter_rise(10, 15), 5)
        self.assertEqual(hub.counter_rise(1000, 3), 3)        # hub restarted: counters zeroed
        self.assertIsNone(hub.counter_rise(None, 3))


class Describe(unittest.TestCase):
    def test_describe_matches_judge(self):
        s = {"us_pmin": 47.8, "us_pmax": 52.3, "ds_pmin": -5.3, "ds_pmax": -5.3, "ds_snr_min": 34.8,
             "ds_n": 31, "ds_locked": 31}
        d = hub.describe(s)
        self.assertEqual(set(d), set(hub.judge(s)))
        self.assertEqual(d["us_power"], "Upstream power 47.8 to 52.3 dBmV (fine 35 to 51).")
        self.assertEqual(d["ds_power"], "Downstream power -5.3 dBmV (fine -6 to 10).")
        self.assertEqual(set(hub.WHY), set(d))


if __name__ == "__main__":
    unittest.main()

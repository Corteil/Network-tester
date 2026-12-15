import os
import sys
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))
import trends  # noqa: E402

T0 = int(time.mktime((2026, 12, 14, 0, 0, 0, 0, 0, -1)))   # local midnight
LAYER = {"cloudflare": "wan", "virgin-hub": "hub", "router": "lan", "deco-bedroom": "lan"}


class Buckets(unittest.TestCase):
    def test_days_are_local_midnights(self):
        keys = trends.buckets(T0 + 3600, T0 + 2 * 86400 + 60, trends.DAY)
        self.assertEqual(keys, [T0, T0 + 86400, T0 + 2 * 86400])

    def test_hours(self):
        self.assertEqual(trends.buckets(T0 + 10, T0 + 7200, 3600), [T0, T0 + 3600, T0 + 7200])

    def test_steps(self):
        self.assertEqual(trends.steps_for(1)[0], 3600)
        self.assertEqual(trends.steps_for(90), (trends.DAY, 6 * 3600))


class Drops(unittest.TestCase):
    def test_minute_counted_once_nearest_home(self):
        keys = [T0]
        loss = [(T0 + 60, "cloudflare"), (T0 + 60, "virgin-hub"), (T0 + 60, "router"),   # LAN fault cuts all
                (T0 + 120, "cloudflare"),                                               # internet only
                (T0 + 180, "cloudflare"), (T0 + 180, "virgin-hub")]                     # hub
        out = trends.drop_counts(keys, trends.DAY, loss, LAYER, [], [])
        self.assertEqual((out["home"][0], out["internet"][0], out["hub"][0]), (1, 1, 1))

    def test_fault_bursts_count_minutes_and_unknown_checks_ignored(self):
        out = trends.drop_counts([T0], trends.DAY, [(T0, "gone-target")], LAYER,
                                 [T0 + 61, T0 + 65, T0 + 70, T0 + 200], [T0 + 5, T0 + 9])
        self.assertEqual(out["line"][0], 2)
        self.assertEqual(out["wifi"][0], 2)
        self.assertEqual(out["internet"][0], 0)

    def test_outside_range_dropped(self):
        out = trends.drop_counts([T0], trends.DAY, [], LAYER, [T0 - 10], [T0 + 86400 + 5])
        self.assertEqual(out["line"], [0])
        self.assertEqual(out["wifi"], [0])


class Others(unittest.TestCase):
    def test_heatmap_by_local_hour(self):
        h = trends.heatmap([(T0 + 22 * 3600 + 5, "Kitchen"), (T0 + 22 * 3600 + 50, "Kitchen"), (T0 + 3600, "Bathroom")])
        self.assertEqual(list(h), ["Bathroom", "Kitchen"])
        self.assertEqual(h["Kitchen"][22], 2)
        self.assertEqual(h["Bathroom"][1], 1)

    def test_loss_lines(self):
        out = trends.loss_lines([T0, T0 + 3600], [(T0, "router", 60, 3), (T0 + 3600, "router", 0, 0)])
        self.assertEqual(out["router"], [5.0, None])

    def test_hub_keeps_worst(self):
        out = trends.hub_series([T0], trends.DAY, [(T0 + 1, {"us_pmax": 50.0, "ds_snr_min": 38.0}),
                                                   (T0 + 2, {"us_pmax": 52.3, "ds_snr_min": 34.8})])
        self.assertEqual(out["us_pmax"], [52.3])
        self.assertEqual(out["ds_snr_min"], [34.8])
        self.assertEqual(out["ofdm_mer"], [None])

    def test_speed_points(self):
        rows = [{"status": "completed", "created_at": "2026-12-14 22:40:29", "download_bits": 913094600,
                 "upload_bits": 104844520, "ping": 14.975},
                {"status": "failed", "created_at": "2026-12-14 23:00:00"},
                {"status": "completed", "created_at": "garbage"},
                {"status": "completed", "created_at": "2026-12-01 10:00:00", "download_bits": 1, "upload_bits": 1, "ping": 1}]
        pts = trends.speed_points(rows, T0)
        self.assertEqual(len(pts), 1)
        self.assertEqual(pts[0][1:], [913.1, 104.8, 15.0])


if __name__ == "__main__":
    unittest.main()

"""Which lights boards are logged: board_wanted() and ingest_line() from app.py, loaded without Flask."""
import ast
import os
import re
import sqlite3
import time
import unittest

SRC = os.path.join(os.path.dirname(__file__), "..", "app", "app.py")
WANT = {"board_wanted", "lights_only", "num", "add_event", "ingest_line"}
LINES = [
    "2027-01-01 20:00:00.000  health  Giraffe: last heard 1.0 s ago, signal -34, up 100 s, joined 1 times, memory 1",
    "2027-01-01 20:00:00.000  health  Dots: last heard 1.0 s ago, signal -77, up 100 s, joined 1 times, memory 1",
    "2027-01-01 20:01:00.000  event   Dots stopped answering",
    "2027-01-01 20:01:00.000  event   Giraffe stopped answering",
    "2027-01-01 20:02:00.000  event   Giraffe is answering again",
    "2027-01-01 20:03:00.000  event   CheerLights is now #ff0000",
]


def load(cfg):
    tree = ast.parse(open(SRC).read())
    keep = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in WANT or
            isinstance(n, ast.Assign) and getattr(n.targets[0], "id", "") in
            ("LINE_RE", "HEALTH_RE", "OFFLINE_RE", "ONLINE_RE", "GONE_S")]
    ns = {"re": re, "time": time, "cfg": cfg}
    exec(compile(ast.Module(keep, []), SRC, "exec"), ns)
    return ns


def read(cfg):
    ns, out = load(cfg), []
    c = sqlite3.connect(":memory:")
    c.execute("CREATE TABLE lights (ts INTEGER, board TEXT, heard REAL, signal REAL, up REAL, joins INTEGER, UNIQUE(ts, board))")
    c.execute("CREATE TABLE lights_events (ts INTEGER, board TEXT, kind TEXT, text TEXT, UNIQUE(ts, board, kind, text))")
    for line in LINES:
        ns["ingest_line"](c, line, out)
    boards = {r[0] for r in c.execute("SELECT board FROM lights")}
    texts = [r[0] for r in c.execute("SELECT text FROM lights_events WHERE kind='event' ORDER BY ts")]
    return boards, [(e[1], e[2]) for e in out], texts


class LightsOnly(unittest.TestCase):
    def test_only_named_boards(self):
        boards, events, texts = read({"lights": {"only": ["Unicorn", "giraffe"]}})
        self.assertEqual(boards, {"Giraffe"})
        self.assertEqual(events, [("Giraffe", "offline"), ("Giraffe", "online")])
        self.assertFalse(any("Dots" in t for t in texts))
        self.assertIn("CheerLights is now #ff0000", texts)

    def test_every_board_without_the_setting(self):
        boards, events, _ = read({"lights": {}})
        self.assertEqual(boards, {"Giraffe", "Dots"})
        self.assertEqual(len(events), 3)


if __name__ == "__main__":
    unittest.main()

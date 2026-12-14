"""diagnose() from app.py, loaded on its own so the test needs no Flask, targets file or threads."""
import ast
import os
import unittest

SRC = os.path.join(os.path.dirname(__file__), "..", "app", "app.py")


def load_diagnose():
    tree = ast.parse(open(SRC).read())
    fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "diagnose")
    ns = {}
    exec(compile(ast.Module([fn], []), SRC, "exec"), ns)
    return ns["diagnose"]


diagnose = load_diagnose()


class Diagnose(unittest.TestCase):
    def say(self, **layers):
        return diagnose(layers, [])

    def test_hub_reboot_blames_hub_not_lan(self):
        level, text = self.say(wan="down", hub="down", lan="ok", wifi="ok")
        self.assertEqual(level, "bad")
        self.assertIn("ISP hub", text)

    def test_hub_dropping_packets(self):
        level, text = self.say(wan="degraded", hub="degraded", lan="ok")
        self.assertEqual(level, "warn")
        self.assertIn("ISP hub", text)

    def test_everything_down_is_still_router(self):
        self.assertIn("Router or LAN", self.say(wan="down", hub="down", lan="down")[1])

    def test_line_fault_when_hub_answers(self):
        self.assertIn("ISP / Virgin line", self.say(wan="down", hub="ok", lan="ok")[1])

    def test_without_hub_targets_unchanged(self):
        self.assertIn("ISP / Virgin line", self.say(wan="down", lan="ok")[1])
        self.assertEqual(self.say(wan="ok", lan="ok", wifi="ok")[0], "good")


if __name__ == "__main__":
    unittest.main()

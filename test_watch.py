import unittest
from unittest.mock import patch
import watch


class WatchTests(unittest.TestCase):
    def test_partial_delivery_is_retried_without_duplicate(self):
        st = {}
        calls = []
        def send(text, channels):
            calls.extend(channels)
            return [c for c in channels if c == "VK"]
        watch.update_incident(st, "down", ["test"], 100, ["TG", "VK"], send)
        self.assertEqual(calls, [])
        watch.update_incident(st, "down", ["test"], 20000, ["TG", "VK"], send)
        self.assertEqual(set(calls), {"TG", "VK"})
        self.assertNotIn("TG", st["channels"])
        self.assertEqual(st["channels"]["VK"]["since"], 100)
        calls.clear()
        watch.update_incident(st, "down", ["test"], 20001, ["TG", "VK"], send)
        self.assertEqual(calls, ["TG"])

    def test_recovery_failure_is_retried(self):
        st = {"channels": {"TG": {"alerted": True, "since": 100}}, "since": 100}
        watch.update_incident(st, "ok", [], 200, ["TG"], lambda *_: [])
        self.assertIn("TG", st["channels"])
        watch.update_incident(st, "ok", [], 300, ["TG"], lambda *_: ["TG"])
        self.assertEqual(st["channels"], {})

    def test_no_false_recovery_without_delivered_alert(self):
        st = {}
        watch.update_incident(st, "down", [], 100, ["TG"], lambda *_: [])
        watch.update_incident(st, "down", [], 200, ["TG"], lambda *_: [])
        def unexpected(*args):
            self.fail("Recovery sent for undelivered alert")
        watch.update_incident(st, "ok", [], 300, ["TG"], unexpected)

    def test_api_confirmation(self):
        with patch.multiple(watch, TG_TOKEN="fake", TG_CHAT="fake", VK_TOKEN="fake", VK_PEER="fake"):
            with patch.object(watch, "http", side_effect=[(200, b'{"ok":false}'), (200, b'{"error":{}}')]):
                self.assertEqual(watch.notify("test"), [])
            with patch.object(watch, "http", side_effect=[(200, b'{"ok":true}'), (200, b'{"response":123}')]):
                self.assertEqual(watch.notify("test"), ["TG", "VK"])


if __name__ == "__main__":
    unittest.main()

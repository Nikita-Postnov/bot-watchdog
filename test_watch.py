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


class ProbeTests(unittest.TestCase):
    URL = "https://example.invalid/api/health/watch?key=" + "a" * 64

    def test_url_validation(self):
        for value, expected in (
            (self.URL, "URL_VALID"),
            ("[" + self.URL + "](" + self.URL + ")", "URL_MARKDOWN_OR_QUOTES"),
            (self.URL + "\n", "URL_WHITESPACE"),
            (self.URL.replace("https:", "http:"), "URL_HTTPS_REQUIRED"),
            (self.URL.replace("/watch?", "/wrong?"), "URL_PATH"),
            (self.URL + "&key=abc", "URL_KEY_PARAMETER"),
            (self.URL[:-1], "URL_KEY_FORMAT"),
            ("", "URL_EMPTY"),
        ):
            with self.subTest(expected=expected):
                self.assertEqual(watch.validate_watch_url(value), expected)

    def test_invalid_url_does_not_make_request(self):
        with patch.object(watch, "WATCH_URL", "[" + self.URL + "]"), patch.object(watch, "http") as http:
            status, reasons = watch.probe()
            self.assertEqual(status, "down")
            self.assertIn("URL_MARKDOWN_OR_QUOTES", reasons[0])
            http.assert_not_called()

    def test_success(self):
        with patch.object(watch, "WATCH_URL", self.URL), patch.object(watch, "http", return_value=(200, b'{"ok":true}')):
            self.assertEqual(watch.probe(), ("ok", []))

    def test_error_codes_and_no_secret_disclosure(self):
        import io
        import socket
        import ssl
        import urllib.error
        from contextlib import redirect_stdout

        for error, code in (
            (ValueError(self.URL), "REQUEST_VALUE_ERROR"),
            (urllib.error.HTTPError(self.URL, 404, "private", {}, None), "HTTP_404"),
            (urllib.error.URLError(socket.gaierror("private")), "DNS_ERROR"),
            (urllib.error.URLError(ssl.SSLError("private")), "TLS_ERROR"),
            (TimeoutError(self.URL), "TIMEOUT"),
        ):
            with self.subTest(code=code):
                stream = io.StringIO()
                with patch.object(watch, "WATCH_URL", self.URL), patch.object(watch, "http", side_effect=error), patch.object(watch.time, "sleep"), redirect_stdout(stream):
                    status, reasons = watch.probe()
                self.assertEqual(status, "down")
                self.assertIn(code, reasons[0])
                self.assertIn(code, stream.getvalue())
                self.assertNotIn(self.URL, stream.getvalue() + str(reasons))
                self.assertNotIn("a" * 64, stream.getvalue() + str(reasons))

    def test_invalid_response(self):
        for body, code in ((b'html', "RESPONSE_NOT_JSON"), (b'{"ok":"true"}', "RESPONSE_SCHEMA")):
            with patch.object(watch, "WATCH_URL", self.URL), patch.object(watch, "http", return_value=(200, body)), patch.object(watch.time, "sleep"):
                status, reasons = watch.probe()
                self.assertEqual(status, "down")
                self.assertIn(code, reasons[0])


if __name__ == "__main__":
    unittest.main()

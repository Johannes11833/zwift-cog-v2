"""Notifications: URL parsing, each service's request (against a local fake server), events."""

import asyncio
import base64
import json
import threading
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

from clickbridge import notify
from clickbridge.notify import EventWatcher, Notifier, NotifyError, parse_targets


class Recorder(BaseHTTPRequestHandler):
    requests: list  # set per test
    status = 200

    def log_message(self, *_args):
        pass

    def do_POST(self):  # noqa: N802
        body = self.rfile.read(int(self.headers["Content-Length"]))
        self.requests.append({"path": self.path, "headers": dict(self.headers), "body": body})
        payload = b'{"error": "nope"}' if self.status != 200 else b"{}"
        self.send_response(self.status)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


class ServicesTest(unittest.TestCase):
    def setUp(self):
        Recorder.requests, Recorder.status = [], 200
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Recorder)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.host = f"127.0.0.1:{self.server.server_address[1]}"
        base = f"http://{self.host}"
        patches = [mock.patch.object(notify, "TELEGRAM_API", base),
                   mock.patch.object(notify, "DISCORD_API", base + "/discord"),
                   mock.patch.object(notify, "PUSHOVER_API", base + "/pushover"),
                   mock.patch.object(notify, "NTFY_CLOUD", base)]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    def send(self, url, title="🔋 Right puck battery low", message="Right puck at 18 %.", level="warning"):
        [target] = parse_targets(url)
        target.send(title, message, level)
        return Recorder.requests

    def test_telegram_to_each_chat(self):
        reqs = self.send("tgram://123456:AbC-dEf/111/222", title="<b>&", message="x")
        self.assertEqual([r["path"] for r in reqs], ["/bot123456:AbC-dEf/sendMessage"] * 2)
        bodies = [json.loads(r["body"]) for r in reqs]
        self.assertEqual([b["chat_id"] for b in bodies], ["111", "222"])
        self.assertEqual(bodies[0]["text"], "<b>&lt;b&gt;&amp;</b>\nx")
        self.assertEqual(bodies[0]["parse_mode"], "HTML")

    def test_code_marks_per_service(self):
        message = "Run `zwift_login` & restart."
        [tg] = self.send("tgram://1:t/1", message=message)
        self.assertTrue(json.loads(tg["body"])["text"].endswith("Run <code>zwift_login</code> &amp; restart."))
        Recorder.requests.clear()
        [d] = self.send("discord://1/t", message=message)
        self.assertIn("`zwift_login`", json.loads(d["body"])["content"])
        Recorder.requests.clear()
        [n] = self.send("ntfy://topic", message=message)
        self.assertEqual(n["body"], b"Run zwift_login & restart.")
        Recorder.requests.clear()
        [g] = self.send(f"gotify://{self.host}/t", message=message)
        self.assertEqual(json.loads(g["body"])["extras"]["client::display"]["contentType"], "text/markdown")

    def test_ntfy_cloud_and_own_server(self):
        [cloud] = self.send("ntfy://my-topic")
        self.assertEqual(cloud["path"], "/my-topic")
        self.assertEqual(cloud["body"], "Right puck at 18 %.".encode())
        self.assertEqual(cloud["headers"]["Priority"], "4")
        title = cloud["headers"]["Title"]
        self.assertEqual(base64.b64decode(title[len("=?UTF-8?B?"):-2]).decode(), "🔋 Right puck battery low")

        Recorder.requests.clear()
        [own] = self.send(f"ntfy://tk_secret@{self.host}/alerts", level="failure")
        self.assertEqual(own["path"], "/alerts")
        self.assertEqual(own["headers"]["Authorization"], "Bearer tk_secret")
        self.assertEqual(own["headers"]["Priority"], "5")

    def test_gotify_with_path(self):
        [req] = self.send(f"gotify://{self.host}/gotify/AppToken", level="info")
        self.assertEqual(req["path"], "/gotify/message?token=AppToken")
        self.assertEqual(json.loads(req["body"])["priority"], 2)

    def test_discord_and_pushover(self):
        [d] = self.send("discord://42/whtoken")
        self.assertEqual(d["path"], "/discord/42/whtoken")
        self.assertTrue(json.loads(d["body"])["content"].startswith("**🔋"))
        Recorder.requests.clear()
        [p] = self.send("pover://userkey@apptoken", level="failure")
        form = dict(urllib.parse.parse_qsl(p["body"].decode()))
        self.assertEqual((form["user"], form["token"], form["priority"]), ("userkey", "apptoken", "1"))

    def test_json_webhook_matches_apprise_payload(self):
        [req] = self.send(f"json://user:pw@{self.host}/api/webhook/abc", level="info")
        self.assertEqual(req["path"], "/api/webhook/abc")
        self.assertEqual(req["headers"]["Authorization"], "Basic " + base64.b64encode(b"user:pw").decode())
        self.assertEqual(json.loads(req["body"]), {"version": "1.0", "title": "🔋 Right puck battery low",
                                                   "message": "Right puck at 18 %.", "type": "info"})

    def test_http_error_never_contains_the_url(self):
        Recorder.status = 401
        with self.assertRaises(NotifyError) as ctx:
            self.send("tgram://123456:SECRET/111")
        self.assertIn("HTTP 401", str(ctx.exception))
        self.assertNotIn("SECRET", str(ctx.exception))

    def test_notifier_retries_once_and_reports(self):
        Recorder.status = 500
        [target] = parse_targets(f"json://{self.host}/hook")
        [(_, error)] = asyncio.run(Notifier([target], retry_delay=0).send("t", "m"))
        self.assertIn("HTTP 500", error)
        self.assertEqual(len(Recorder.requests), 2)
        self.assertEqual(json.loads(Recorder.requests[0]["body"])["title"], "clickbridge · t")


class ParseTest(unittest.TestCase):
    def test_lists_comments_and_masking(self):
        targets = parse_targets("# mine\ntgram://123456:SECRET/1  ntfys://ntfy.example/topic\n")
        self.assertEqual([t.service for t in targets], ["Telegram", "ntfy"])
        self.assertEqual(targets[0].masked, "tgram://1234…")
        self.assertNotIn("SECRET", repr(targets[0]))
        self.assertEqual(Notifier(targets + targets).services, ["Telegram", "ntfy"])

    def test_rejects_unknown_and_incomplete(self):
        with self.assertRaisesRegex(ValueError, "unsupported"):
            parse_targets("slack://x")
        with self.assertRaisesRegex(ValueError, "incomplete"):
            parse_targets("tgram://123456:SECRET")
        with self.assertRaisesRegex(ValueError, "incomplete"):
            parse_targets("discord://42")


def status(left=None, right=None, zwift_state="signed_in", failures=0):
    def puck(battery):
        return {"state": "connected", "battery": battery} if battery is not None else {"state": "idle"}
    return {"pucks": {"left": puck(left), "right": puck(right)},
            "zwift": {"state": zwift_state, "failures": failures, "last_error": {"message": "offline"}}}


class EventWatcherTest(unittest.TestCase):
    def test_low_battery_once_until_replaced(self):
        w = EventWatcher(low_battery=20)
        self.assertEqual(w.check(status(left=80, right=50)), [])
        [event] = w.check(status(left=80, right=20))
        self.assertEqual(event.title, "🔋 Right puck battery low")
        self.assertIn("20 %", event.message)
        self.assertEqual(w.check(status(left=80, right=15)), [])  # already told
        self.assertEqual(w.check(status(left=80)), [])  # disconnected: no news
        self.assertEqual(w.check(status(left=80, right=25)), [])  # not replaced yet
        self.assertEqual(w.check(status(left=80, right=30)), [])  # new coin cell: re-armed
        self.assertEqual(len(w.check(status(left=80, right=19))), 1)

    def test_low_battery_off(self):
        self.assertEqual(EventWatcher(low_battery=0).check(status(right=5)), [])

    def test_sign_in_expired_once(self):
        w = EventWatcher()
        [event] = w.check(status(zwift_state="expired"))
        self.assertEqual((event.title, event.level), ("🔑 Zwift sign-in expired", "failure"))
        self.assertEqual(w.check(status(zwift_state="expired")), [])
        w.check(status())
        self.assertEqual(len(w.check(status(zwift_state="expired"))), 1)

    def test_unlock_failing_after_three_in_a_row(self):
        w = EventWatcher(unlock_failures=3)
        self.assertEqual(w.check(status(failures=2)), [])
        [event] = w.check(status(failures=3))
        self.assertIn("(offline)", event.message)
        self.assertEqual(w.check(status(failures=7)), [])
        w.check(status(failures=0))  # an unlock worked
        self.assertEqual(len(w.check(status(failures=3))), 1)


if __name__ == "__main__":
    unittest.main()

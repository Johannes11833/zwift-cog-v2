"""Zwift unlock client (against a fake Zwift) and the manager's unlock / idle-restart logic."""

import asyncio
import json
import os
import tempfile
import threading
import time
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

from clickbridge import ble
from clickbridge import zwift_protocol as zp
from clickbridge.zwift_unlock import SignInRejected, UnlockError, ZwiftUnlock


class FakeZwift(BaseHTTPRequestHandler):
    """Token endpoint (/token) and d-lock endpoint (/dlock)."""

    state: dict  # set per test

    def log_message(self, *_args):
        pass

    def _reply(self, status, body, ctype="application/json"):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):  # noqa: N802
        body = self.rfile.read(int(self.headers["Content-Length"]))
        st = self.state
        if self.path == "/token":
            form = dict(urllib.parse.parse_qsl(body.decode()))
            st["token_requests"].append(form)
            ok = (form.get("grant_type") == "password" and form.get("password") == "right") or (
                form.get("grant_type") == "refresh_token" and form.get("refresh_token") in st["valid_refresh"])
            if not ok:
                return self._reply(400 if form.get("grant_type") == "password" else 400,
                                   json.dumps({"error": "invalid_grant"}).encode())
            st["n"] += 1
            access, refresh = f"access{st['n']}", f"refresh{st['n']}"
            st["valid_access"].add(access)
            st["valid_refresh"].add(refresh)
            return self._reply(200, json.dumps({"access_token": access, "refresh_token": refresh,
                                                "expires_in": st["expires_in"]}).encode())
        if self.path == "/dlock":
            token = self.headers.get("Authorization", "").removeprefix("Bearer ")
            st["dlock_tokens"].append(token)
            if token not in st["valid_access"]:
                return self._reply(401, b"")
            return self._reply(200, b"SIGNED:" + body, "application/x-protobuf-lite")
        self._reply(404, b"")


class ZwiftUnlockClientTest(unittest.TestCase):
    def setUp(self):
        self.state = {"n": 0, "valid_access": set(), "valid_refresh": set(), "token_requests": [],
                      "dlock_tokens": [], "expires_in": 3600}
        handler = type("H", (FakeZwift,), {"state": self.state})
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{self.server.server_port}"
        self.dir = tempfile.TemporaryDirectory()
        self.token_file = Path(self.dir.name) / "sub" / "zwift-token.json"
        self.make = lambda: ZwiftUnlock(self.token_file, token_url=base + "/token", dlock_url=base + "/dlock")

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.dir.cleanup()

    def test_login_stores_only_tokens_privately_and_solves(self):
        client = self.make()
        asyncio.run(client.login("rider@example.com", "right"))
        saved = json.loads(self.token_file.read_text())
        self.assertEqual(saved["refresh_token"], "refresh1")
        self.assertNotIn("right", self.token_file.read_text(), "password must never be stored")
        self.assertEqual(os.stat(self.token_file).st_mode & 0o777, 0o600)

        fresh = self.make()  # a restarted bridge
        self.assertTrue(fresh.load())
        self.assertEqual(asyncio.run(fresh.solve(b"\x0a\x21chal")), b"SIGNED:\x0a\x21chal")

    def test_wrong_password_is_rejected(self):
        with self.assertRaises(SignInRejected):
            asyncio.run(self.make().login("rider@example.com", "wrong"))
        self.assertFalse(self.token_file.exists())

    def test_expired_access_token_is_refreshed_first(self):
        self.state["expires_in"] = 10  # inside the refresh leeway: refresh before use
        client = self.make()
        asyncio.run(client.login("rider@example.com", "right"))
        asyncio.run(client.solve(b"x"))
        self.assertEqual(self.state["token_requests"][-1]["grant_type"], "refresh_token")
        self.assertEqual(self.state["dlock_tokens"], ["access2"])
        self.assertEqual(json.loads(self.token_file.read_text())["refresh_token"], "refresh2", "rotation saved")

    def test_401_refreshes_once_and_retries(self):
        client = self.make()
        asyncio.run(client.login("rider@example.com", "right"))
        self.state["valid_access"].clear()  # server revoked the access token
        self.assertEqual(asyncio.run(client.solve(b"x")), b"SIGNED:x")
        self.assertEqual(self.state["dlock_tokens"], ["access1", "access2"])

    def test_revoked_session_needs_a_new_sign_in(self):
        client = self.make()
        asyncio.run(client.login("rider@example.com", "right"))
        self.state["valid_access"].clear()
        self.state["valid_refresh"].clear()
        with self.assertRaises(SignInRejected):
            asyncio.run(client.solve(b"x"))
        self.assertFalse(client.ready)
        requests = len(self.state["token_requests"])

        # Remembered across restarts: no new attempt until the next sign-in.
        restarted = self.make()
        self.assertTrue(restarted.load())
        self.assertTrue(restarted.rejected)
        self.assertFalse(restarted.ready)
        with self.assertRaises(SignInRejected):
            asyncio.run(restarted.solve(b"x"))
        self.assertEqual(len(self.state["token_requests"]), requests)

        asyncio.run(restarted.login("rider@example.com", "right"))
        after = self.make()
        self.assertTrue(after.load())
        self.assertFalse(after.rejected, "a new sign-in clears it")
        self.assertTrue(restarted.ready)

    def test_unreachable_zwift_is_a_plain_unlock_error(self):
        client = ZwiftUnlock(self.token_file, token_url="http://127.0.0.1:9/token", dlock_url="http://127.0.0.1:9/d")
        with self.assertRaises(UnlockError) as ctx:
            asyncio.run(client.login("a", "b"))
        self.assertNotIsInstance(ctx.exception, SignInRejected)


class FakeUnlock:
    def __init__(self, reply=b"SIGNED", error=None, ready=True):
        self.reply, self.error, self.ready = reply, error, ready
        self.challenges = []

    async def solve(self, payload):
        self.challenges.append(payload)
        if self.error:
            raise self.error
        return self.reply


def fake_puck(manager, side):
    device = SimpleNamespace(address=f"{side.value}:00", name="Zwift Click")
    puck = ble.ClickPuck(device, side, lambda *a: None, on_lock=manager._on_lock, on_challenge=manager._on_challenge)
    puck.written, puck.resets = [], 0

    async def write(data):
        puck.written.append(bytes(data))

    async def reset():
        puck.resetting = True
        puck.resets += 1

    puck.write, puck.reset = write, reset
    manager.pucks[side] = puck
    return puck


CHALLENGE = bytes.fromhex("ff 03 00 0a 21 03 5d 9d")


class ManagerUnlockTest(unittest.TestCase):
    def test_challenge_is_answered_with_zwifts_signature(self):
        async def run():
            unlock = FakeUnlock(reply=b"\x12\x34")
            manager = ble.ClickManager(lambda *a: None, {zp.Side.LEFT}, unlock=unlock)
            left = fake_puck(manager, zp.Side.LEFT)
            left._on_data(SimpleNamespace(uuid="00000002"), bytearray(CHALLENGE))
            await asyncio.sleep(0.05)
            self.assertEqual(unlock.challenges, [bytes.fromhex("0a 21 03 5d 9d")])
            self.assertEqual(left.written, [bytes.fromhex("ff 04 00 12 34")])
            self.assertIsNotNone(manager.last_unlock_at)
            self.assertIsNone(manager.last_unlock_error)

        asyncio.run(run())

    def test_without_sign_in_or_on_failure_nothing_is_written(self):
        async def run():
            for unlock in (None, FakeUnlock(ready=False), FakeUnlock(error=UnlockError("offline"))):
                manager = ble.ClickManager(lambda *a: None, {zp.Side.LEFT}, unlock=unlock)
                left = fake_puck(manager, zp.Side.LEFT)
                left._on_data(SimpleNamespace(uuid="00000002"), bytearray(CHALLENGE))
                await asyncio.sleep(0.05)
                self.assertEqual(left.written, [], unlock)
                if unlock is not None and unlock.error:
                    self.assertEqual(manager.last_unlock_error["message"], "offline")

        asyncio.run(run())


class RightIdleRestartTest(unittest.TestCase):
    def manager(self, sides):
        return ble.ClickManager(lambda *a: None, sides, right_idle_reset=0.3)

    def test_lone_idle_right_puck_is_restarted(self):
        async def run():
            m = self.manager({zp.Side.RIGHT})
            right = fake_puck(m, zp.Side.RIGHT)
            right.connected_at = time.monotonic()
            await asyncio.wait_for(m._watch_idle(right, tick=0.02), 2)
            self.assertEqual(right.resets, 1)

        asyncio.run(run())

    def test_not_restarted_while_left_puck_is_connected(self):
        async def run():
            m = self.manager({zp.Side.LEFT, zp.Side.RIGHT})
            fake_puck(m, zp.Side.LEFT)
            right = fake_puck(m, zp.Side.RIGHT)
            task = asyncio.create_task(m._watch_idle(right, tick=0.02))
            await asyncio.sleep(0.6)
            self.assertEqual(right.resets, 0)
            # The left puck going away (asleep, out of range) starts the clock...
            del m.pucks[zp.Side.LEFT]
            await asyncio.sleep(0.15)
            self.assertEqual(right.resets, 0, "not before right_idle_reset without the left puck")
            await asyncio.wait_for(task, 2)
            self.assertEqual(right.resets, 1)

        asyncio.run(run())

    def test_left_puck_restarting_counts_as_present(self):
        async def run():
            m = self.manager({zp.Side.LEFT, zp.Side.RIGHT})
            m._reset_started_at[zp.Side.LEFT] = time.monotonic()  # left is rebooting
            right = fake_puck(m, zp.Side.RIGHT)
            task = asyncio.create_task(m._watch_idle(right, tick=0.02))
            await asyncio.sleep(0.6)
            self.assertEqual(right.resets, 0)
            task.cancel()

        asyncio.run(run())

    def test_button_activity_and_held_buttons_postpone_the_restart(self):
        async def run():
            m = self.manager({zp.Side.RIGHT})
            right = fake_puck(m, zp.Side.RIGHT)
            task = asyncio.create_task(m._watch_idle(right, tick=0.02))
            for _ in range(4):  # a press every 0.2 s keeps it going
                await asyncio.sleep(0.2)
                right.last_button_frame_at = time.monotonic()
            self.assertEqual(right.resets, 0)
            right._pressed = frozenset({"plus"})  # held (e.g. a long press)
            await asyncio.sleep(0.6)
            self.assertEqual(right.resets, 0)
            right._pressed = frozenset()
            await asyncio.wait_for(task, 2)
            self.assertEqual(right.resets, 1)

        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()

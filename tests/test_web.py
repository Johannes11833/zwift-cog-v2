"""Status page: HTTP routes, the event stream, and the manager's status snapshot."""

import asyncio
import json
import logging
import unittest
from types import SimpleNamespace

from clickbridge import ble
from clickbridge import zwift_protocol as zp
from clickbridge.web import LogBuffer, WebServer


async def http_get(port: int, path: str, read_until: bytes | None = None) -> bytes:
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(f"GET {path} HTTP/1.1\r\nHost: x\r\n\r\n".encode())
    await writer.drain()
    try:
        if read_until is None:
            return await asyncio.wait_for(reader.read(), timeout=5)
        return await asyncio.wait_for(reader.readuntil(read_until), timeout=5)
    finally:
        writer.close()


class WebServerTest(unittest.TestCase):
    def run_server(self, scenario, status=lambda: {"ok": 1}):
        async def main():
            logs = LogBuffer()
            logs.bind(asyncio.get_running_loop())
            logger = logging.getLogger("test-web")
            logger.addHandler(logs)
            logger.setLevel(logging.INFO)
            logger.propagate = False
            server = WebServer(status, logs, host="127.0.0.1", port=0)
            await server.start()
            port = server._server.sockets[0].getsockname()[1]
            try:
                await scenario(port, logger)
            finally:
                logger.removeHandler(logs)
                await server.stop()

        asyncio.run(main())

    def test_routes(self):
        async def scenario(port, _logger):
            page = await http_get(port, "/")
            self.assertIn(b"200 OK", page.split(b"\r\n")[0])
            self.assertIn(b"<title>clickbridge</title>", page)
            api = await http_get(port, "/api/status")
            self.assertEqual(json.loads(api.split(b"\r\n\r\n", 1)[1]), {"ok": 1})
            for path, ctype in (("/logo.svg", b"image/svg+xml"), ("/apple-touch-icon.png", b"image/png"),
                                ("/manifest.webmanifest", b"application/manifest+json"), ("/sw.js", b"text/javascript"),
                                ("/icon-192.png", b"image/png"), ("/icon-512.png", b"image/png"),
                                ("/icon-maskable-512.png", b"image/png")):
                self.assertIn(b"Content-Type: " + ctype, await http_get(port, path))
            self.assertIn(b"404", (await http_get(port, "/nope")).split(b"\r\n")[0])

        self.run_server(scenario)

    def test_events_replay_history_then_stream(self):
        state = {"n": 0}

        async def scenario(port, logger):
            logger.info("before %d", 1)
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            writer.write(b"GET /events HTTP/1.1\r\n\r\n")

            async def event():
                block = (await asyncio.wait_for(reader.readuntil(b"\n\n"), timeout=5)).decode()
                lines = dict(line.split(": ", 1) for line in block.strip().split("\n") if not line.startswith(":"))
                return lines["event"], json.loads(lines["data"])

            headers = await reader.readuntil(b"\r\n\r\n")
            self.assertIn(b"X-Accel-Buffering: no", headers)
            self.assertEqual(await event(), ("status", {"n": 0}))
            name, entry = await event()
            self.assertEqual((name, entry["message"], entry["level"]), ("log", "before 1", "INFO"))
            logger.warning("after")
            name, entry = await event()
            self.assertEqual((name, entry["message"]), ("log", "after"))
            state["n"] = 1
            self.assertEqual(await event(), ("status", {"n": 1}))
            writer.close()

        self.run_server(scenario, status=lambda: dict(state))

    def test_log_history_is_bounded(self):
        logs = LogBuffer(history=3)
        logger = logging.getLogger("test-web-bounded")
        logger.addHandler(logs)
        logger.propagate = False
        for i in range(5):
            logger.warning("line %d", i)
        logger.removeHandler(logs)
        self.assertEqual([r["message"] for r in logs.records], ["line 2", "line 3", "line 4"])


class SnapshotTest(unittest.TestCase):
    def test_states(self):
        async def main():
            gate = asyncio.Event()
            manager = ble.ClickManager(lambda *a: None, {zp.Side.RIGHT}, gate=gate)
            snap = manager.snapshot()
            self.assertEqual(snap["connect_mode"], "app")
            self.assertEqual(snap["pucks"]["left"]["state"], "disabled")
            self.assertEqual(snap["pucks"]["right"]["state"], "idle")
            gate.set()
            self.assertEqual(manager.snapshot()["pucks"]["right"]["state"], "searching")

            device = SimpleNamespace(address="AA:00", name="Zwift Click")
            puck = ble.ClickPuck(device, zp.Side.RIGHT, lambda *a: None)
            puck.battery = 80
            manager.pucks[zp.Side.RIGHT] = puck
            right = manager.snapshot()["pucks"]["right"]
            self.assertEqual((right["state"], right["battery"], right["pressed"]), ("connected", 80, []))
            json.dumps(manager.snapshot())  # must be serializable for the page

            # The left puck reports a frame for right-side presses too; only its own presses count.
            left = ble.ClickPuck(SimpleNamespace(address="BB:00", name="Zwift Click"), zp.Side.LEFT, lambda *a: None)
            manager.pucks[zp.Side.LEFT] = left
            left._update_pressed(frozenset())
            self.assertIsNone(manager.snapshot()["pucks"]["left"]["last_press"])
            left._update_pressed(frozenset({"minus"}))
            left._update_pressed(frozenset())
            self.assertEqual(manager.snapshot()["pucks"]["left"]["last_press"], 0)

        asyncio.run(main())


if __name__ == "__main__":
    unittest.main()


class StatusExtrasTest(unittest.TestCase):
    def test_zwift_state(self):
        from clickbridge.__main__ import zwift_state

        self.assertEqual(zwift_state(None), "not_used")
        self.assertEqual(zwift_state(SimpleNamespace(rejected=True, ready=False)), "expired")
        self.assertEqual(zwift_state(SimpleNamespace(rejected=False, ready=True)), "signed_in")
        self.assertEqual(zwift_state(SimpleNamespace(rejected=False, ready=False)), "not_signed_in")

    def test_status_snapshot_includes_mapping_and_zwift(self):
        from clickbridge.__main__ import status_snapshot
        from clickbridge.mapping import build_map

        async def main():
            manager = ble.ClickManager(lambda *a: None, {zp.Side.LEFT, zp.Side.RIGHT})
            server = SimpleNamespace(snapshot=lambda: {"apps": []})
            snap = status_snapshot("1.0.0", 0.0, server, manager, None, build_map("z=40:03"))
            self.assertEqual(snap["mapping"]["plus"], [{"id": 1, "value": 1, "name": "Shift Up"}])
            self.assertEqual(snap["mapping"]["z"], [{"id": 0x40, "value": 3, "name": "Camera View"}])
            self.assertEqual(snap["zwift"], {"last_unlock": None, "last_error": None, "failures": 0, "state": "not_used"})
            self.assertEqual(snap["notify"], [])
            json.dumps(snap)

        asyncio.run(main())

"""ClickManager connect modes, with BLE faked out (no adapter or pucks needed)."""

import asyncio
import unittest
from types import SimpleNamespace
from unittest import mock

from clickbridge import ble
from clickbridge import zwift_protocol as zp


def fake_scan_result():
    right = SimpleNamespace(address="AA:00", name="Zwift Click")
    left = SimpleNamespace(address="BB:00", name="Zwift Click")
    return {
        right.address: (right, SimpleNamespace(manufacturer_data={zp.ZWIFT_MANUFACTURER_ID: b"\x0a"})),
        left.address: (left, SimpleNamespace(manufacturer_data={zp.ZWIFT_MANUFACTURER_ID: b"\x0b"})),
    }


class ConnectModeTest(unittest.TestCase):
    def run_scenario(self, scenario):
        scans = []

        async def find_device_by_filter(match, timeout=None):
            scans.append(1)
            for device, adv in fake_scan_result().values():
                if match(device, adv):
                    return device
            return None

        async def connect(self_puck):
            pass

        async def disconnect(self_puck):
            self_puck.closing = True
            self_puck._disconnected.set()

        async def no_stale(*_args, **_kwargs):
            return 0

        async def main():
            with mock.patch.object(ble.BleakScanner, "find_device_by_filter", side_effect=find_device_by_filter), \
                    mock.patch.object(ble.ClickPuck, "connect", connect), \
                    mock.patch.object(ble.ClickPuck, "disconnect", disconnect), \
                    mock.patch.object(ble, "disconnect_stale_clicks", no_stale):
                await scenario(scans)

        asyncio.run(main())

    def test_always_mode_connects_without_app(self):
        async def scenario(scans):
            manager = ble.ClickManager(lambda *a: None, {zp.Side.LEFT, zp.Side.RIGHT}, scan_seconds=0)
            task = asyncio.create_task(manager.run())
            await asyncio.sleep(0.1)
            self.assertEqual(set(manager.pucks), {zp.Side.LEFT, zp.Side.RIGHT})
            task.cancel()

        self.run_scenario(scenario)

    def test_app_mode_connects_only_while_app_present(self):
        async def scenario(scans):
            gate = asyncio.Event()
            changes = []
            manager = ble.ClickManager(
                lambda *a: None, {zp.Side.LEFT, zp.Side.RIGHT}, scan_seconds=0,
                gate=gate, release_delay=0.3, on_pucks_changed=lambda: changes.append(len(manager.pucks)),
            )
            task = asyncio.create_task(manager.run())

            await asyncio.sleep(0.2)
            self.assertEqual(scans, [], "must not scan while no app is connected")
            self.assertEqual(manager.pucks, {})

            gate.set()  # MyWhoosh connects
            await asyncio.sleep(0.2)
            self.assertEqual(set(manager.pucks), {zp.Side.LEFT, zp.Side.RIGHT})

            gate.clear()  # MyWhoosh goes away briefly...
            await asyncio.sleep(0.1)
            gate.set()  # ...and comes back within the grace period
            await asyncio.sleep(0.6)
            self.assertEqual(set(manager.pucks), {zp.Side.LEFT, zp.Side.RIGHT}, "brief reconnect keeps pucks")

            gate.clear()  # MyWhoosh closed for good
            await asyncio.sleep(0.8)
            self.assertEqual(manager.pucks, {}, "pucks released after the grace period")
            self.assertEqual(changes[-1], 0, "status update sent after release")

            scans_before = len(scans)
            await asyncio.sleep(0.3)
            self.assertEqual(len(scans), scans_before, "no scanning while idle")
            task.cancel()

        self.run_scenario(scenario)


class LeftResetTest(unittest.TestCase):
    """The left puck is rebooted when it reports 'locked'; the right one never."""

    def make(self, side, manager):
        device = SimpleNamespace(address="AA:00" if side is zp.Side.RIGHT else "BB:00", name="Zwift Click")
        puck = ble.ClickPuck(device, side, lambda *a: None, on_lock=manager._on_lock)
        puck.resets = 0

        async def reset():
            puck.resetting = True
            puck.resets += 1

        puck.reset = reset
        manager.pucks[side] = puck
        return puck

    def lock_frame(self, locked):
        return bytes.fromhex("ff 05 00 ea 05 05 0a 01 41 10 0" + ("1" if locked else "0"))

    def test_left_puck_is_reset_on_lock_and_right_is_not(self):
        async def run():
            manager = ble.ClickManager(lambda *a: None, {zp.Side.LEFT, zp.Side.RIGHT})
            left, right = self.make(zp.Side.LEFT, manager), self.make(zp.Side.RIGHT, manager)
            left._on_data(SimpleNamespace(uuid="00000002"), bytearray(self.lock_frame(False)))
            await asyncio.sleep(0.05)
            self.assertEqual(left.resets, 0, "unlocked: no reset")
            left._on_data(SimpleNamespace(uuid="00000002"), bytearray(self.lock_frame(True)))
            right._on_data(SimpleNamespace(uuid="00000002"), bytearray(self.lock_frame(True)))
            await asyncio.sleep(0.05)
            self.assertEqual(left.resets, 1)
            self.assertEqual(right.resets, 0)
            self.assertIn(zp.Side.LEFT, manager._reset_started_at, "downtime is measured until reconnect")

        asyncio.run(run())

    def test_reset_waits_for_held_button(self):
        async def run():
            manager = ble.ClickManager(lambda *a: None, {zp.Side.LEFT})
            left = self.make(zp.Side.LEFT, manager)
            left._pressed = frozenset({"nav_left"})  # rider is holding steer
            left._on_data(SimpleNamespace(uuid="00000002"), bytearray(self.lock_frame(True)))
            await asyncio.sleep(0.25)
            self.assertEqual(left.resets, 0, "must not reboot mid-press")
            left._pressed = frozenset()
            await asyncio.sleep(0.25)
            self.assertEqual(left.resets, 1)

        asyncio.run(run())

    def test_reset_can_be_disabled(self):
        async def run():
            manager = ble.ClickManager(lambda *a: None, {zp.Side.LEFT}, left_reset=False)
            left = self.make(zp.Side.LEFT, manager)
            left._on_data(SimpleNamespace(uuid="00000002"), bytearray(self.lock_frame(True)))
            await asyncio.sleep(0.05)
            self.assertEqual(left.resets, 0)

        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()

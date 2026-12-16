import asyncio
import unittest

from clickbridge import zwift_protocol as zp
from clickbridge.mapping import build_map
from clickbridge.obc import ObcServer, encode_button_state, encode_device_status


def varint(n: int) -> bytes:
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        out.append(b | (0x80 if n else 0))
        if not n:
            return bytes(out)


def button_frame(*pressed: str) -> bytes:
    button_map = 0xFFFFFFFF
    for name in pressed:
        button_map &= ~zp.BUTTON_BITS[name]
    return bytes([zp.OP_CONTROLLER_NOTIFICATION, 0x08]) + varint(button_map)


class ZwiftProtocolTest(unittest.TestCase):
    def test_released_frame_from_bikecontrol(self):
        # kZwiftControllerReleasedState in BikeControl, prefixed with the opcode
        frame = zp.parse_frame(bytes([0x23, 0x08, 0xFF, 0xFF, 0xFF, 0xFF, 0x0F]))
        self.assertEqual(frame, zp.ButtonFrame(0xFFFFFFFF))
        self.assertEqual(frame.pressed(zp.Side.RIGHT), frozenset())

    def test_pressed_buttons_filtered_by_side(self):
        frame = zp.parse_frame(button_frame("plus", "a", "minus"))
        self.assertEqual(frame.pressed(zp.Side.RIGHT), {"plus", "a"})
        self.assertEqual(frame.pressed(zp.Side.LEFT), {"minus"})

    def test_frame_with_analog_field_is_skipped_correctly(self):
        analog = bytes([0x1A, 0x04, 0x08, 0x00, 0x10, 0x00])  # field 3, length-delimited
        frame = zp.parse_frame(button_frame("y") + analog)
        self.assertEqual(frame.pressed(zp.Side.RIGHT), {"y"})

    def test_battery(self):
        self.assertEqual(zp.parse_frame(bytes([0x19, 0x08, 0x00, 0x10, 0x55])), zp.BatteryFrame(85))

    def test_handshake_answer(self):
        frame = zp.parse_frame(b"RideOn\x02\x03" + bytes(range(4)))
        self.assertIsInstance(frame, zp.HandshakeFrame)

    def test_side_from_advertisement(self):
        self.assertEqual(zp.side_from_manufacturer_data({0x094A: b"\x0a\x01"}), zp.Side.RIGHT)
        self.assertEqual(zp.side_from_manufacturer_data({0x094A: b"\x0b"}), zp.Side.LEFT)
        self.assertIsNone(zp.side_from_manufacturer_data({0x094A: b"\x09"}))
        self.assertIsNone(zp.side_from_manufacturer_data({0x004C: b"\x0a"}))

    def test_lock_state_frames_captured_from_left_puck(self):
        serial = "38 38 35 34 36 42 30 39 38 33 38 38"
        locked = bytes.fromhex(f"ff 05 00 ea 05 18 0a 0c {serial} 10 01 18 0f 20 08 28 09 30 09")
        unlocked = bytes.fromhex(f"ff 05 00 ea 05 18 0a 0c {serial} 10 00 18 0f 20 08 28 09 30 09")
        locked_later = bytes.fromhex(f"ff 05 00 ea 05 19 0a 0c {serial} 10 01 18 84 07 20 08 28 09 30 09")
        self.assertEqual(zp.parse_frame(locked), zp.LockStateFrame(True, "88546B098388"))
        self.assertEqual(zp.parse_frame(unlocked), zp.LockStateFrame(False, "88546B098388"))
        self.assertEqual(zp.parse_frame(locked_later), zp.LockStateFrame(True, "88546B098388"))
        # The "fa" variant carries no lock flag; the unlock challenge isn't a lock state either.
        other = bytes.fromhex(f"ff 05 00 fa 05 18 0a 0c {serial} 20 64 28 64 30 a7 16 38 be 15")
        self.assertIsInstance(zp.parse_frame(other), zp.OtherFrame)
        self.assertIsInstance(zp.parse_frame(bytes.fromhex("ff 03 00 0a 21 03 5d 9d")), zp.OtherFrame)

    def test_truncated_frame_raises(self):
        with self.assertRaises(ValueError):
            zp.parse_frame(bytes([0x23, 0x08, 0xFF]))


class ObcTest(unittest.TestCase):
    def test_encoding_matches_spec_examples(self):
        self.assertEqual(encode_button_state([(0x01, 1)]), bytes([0x01, 0x01, 0x01]))
        self.assertEqual(encode_button_state([(0x01, 1), (0x02, 0)]), bytes([0x01, 0x01, 0x01, 0x02, 0x00]))
        self.assertEqual(encode_device_status(85, True), bytes([0x02, 0x55, 0x01]))
        self.assertEqual(encode_device_status(None, True), bytes([0x02, 0xFF, 0x01]))

    def test_mapping_override(self):
        m = build_map("plus=01,30; z=")
        self.assertEqual(m["plus"], [0x01, 0x30])
        self.assertEqual(m["z"], [])
        self.assertEqual(build_map(right_side_only=True)["b"], [0x02])
        with self.assertRaises(ValueError):
            build_map("nope=01")

    def test_tcp_roundtrip(self):
        async def run():
            server = ObcServer("test", "127.0.0.1", port=0)
            # TCP only (skip mDNS) for the unit test
            server._server = await asyncio.start_server(server._handle_client, "127.0.0.1", 0)
            port = server._server.sockets[0].getsockname()[1]
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            app_id = b"mywhoosh"
            writer.write(bytes([0x04, 0x01, len(app_id)]) + app_id + b"\x051.0.0\x02\x01\x02")
            self.assertEqual(await reader.readexactly(3), bytes([0x02, 0xFF, 0x01]))  # status on connect
            await asyncio.sleep(0.05)
            server.send_buttons([(0x01, 1)])
            self.assertEqual(await reader.readexactly(3), bytes([0x01, 0x01, 0x01]))
            writer.close()
            server._server.close()

        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()

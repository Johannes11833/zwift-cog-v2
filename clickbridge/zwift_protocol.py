"""Zwift Click v2 wire protocol: constants and frame parsing (no BLE code here).

Sources: the public parts of BikeControl (github.com/jonasbark/swiftcontrol,
lib/bluetooth/devices/zwift/) and the zwiftplay reverse-engineering notes
(github.com/ajchellew/zwiftplay).

A Click v2 consists of two independent BLE peripherals ("pucks"):
  * right puck: A, B, Y, Z and "+" (shift up)
  * left puck:  up/down/left/right and "-" (shift down)
They advertise Zwift's company id 0x094A; the first byte of the manufacturer
data says which puck it is.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Iterator

ZWIFT_MANUFACTURER_ID = 0x094A

# Device type byte (first byte of the manufacturer data).
TYPE_CLICK_V1 = 0x09
TYPE_CLICK_V2_RIGHT = 0x0A
TYPE_CLICK_V2_LEFT = 0x0B

# GATT layout. Newer firmware exposes the characteristics under the 0xFC82
# service, older ones under the 128-bit Zwift service; the characteristic UUIDs
# are the same either way.
SERVICE_UUIDS = (
    "0000fc82-0000-1000-8000-00805f9b34fb",
    "00000001-19ca-4651-86e5-fa29dcdd09d1",
)
ASYNC_CHAR_UUID = "00000002-19ca-4651-86e5-fa29dcdd09d1"  # notify: button/battery frames
SYNC_RX_CHAR_UUID = "00000003-19ca-4651-86e5-fa29dcdd09d1"  # write: commands to the puck
SYNC_TX_CHAR_UUID = "00000004-19ca-4651-86e5-fa29dcdd09d1"  # indicate: command responses
# Standard BLE Battery Level (service 0x180F). The right puck reports its
# battery only here; the left one also sends Zwift battery frames (0x19).
BATTERY_LEVEL_CHAR_UUID = "00002a19-0000-1000-8000-00805f9b34fb"

RIDE_ON = b"RideOn"
# Handshake written to SYNC_RX. Click v2 answers with "RideOn" + 0x02 0x03 + payload.
HANDSHAKE_CLICK_V2 = RIDE_ON + bytes([0x02, 0x03])

# First byte of every frame the puck sends ("Zp" opcodes).
OP_BATTERY_NOTIF = 0x19
OP_CONTROLLER_NOTIFICATION = 0x23
OP_LOG_DATA = 0x2A
OP_GET_RESPONSE = 0x3C
OP_STATUS_RESPONSE = 0x3E
OP_RIDE_ON = 0x52  # == ord("R"), i.e. the "RideOn..." handshake answer
OP_EMPTY = 0x15
OP_BATTERY_STATUS = 0x1A
OP_LOST_CONTROL = 0xFE
OP_VENDOR_MESSAGE = 0xFF

OPCODE_NAMES = {
    OP_BATTERY_NOTIF: "BATTERY_NOTIF",
    OP_CONTROLLER_NOTIFICATION: "CONTROLLER_NOTIFICATION",
    OP_LOG_DATA: "LOG_DATA",
    OP_GET_RESPONSE: "GET_RESPONSE",
    OP_STATUS_RESPONSE: "STATUS_RESPONSE",
    OP_RIDE_ON: "RIDE_ON",
    OP_EMPTY: "EMPTY",
    OP_BATTERY_STATUS: "BATTERY_STATUS",
    OP_LOST_CONTROL: "LOST_CONTROL",
    OP_VENDOR_MESSAGE: "VENDOR_MESSAGE",
}


class Side(str, Enum):
    LEFT = "left"
    RIGHT = "right"


# Bits of RideKeyPadStatus.ButtonMap. Active-low: a cleared bit means pressed.
BUTTON_BITS = {
    "nav_left": 0x00001,
    "nav_up": 0x00002,
    "nav_right": 0x00004,
    "nav_down": 0x00008,
    "a": 0x00010,
    "b": 0x00020,
    "y": 0x00040,
    "z": 0x00080,
    "minus": 0x00100,  # "shift up left" in Zwift's naming; the "-" button
    "plus": 0x01000,  # "shift up right" in Zwift's naming; the "+" button
}

SIDE_BUTTONS = {
    Side.LEFT: ("nav_up", "nav_down", "nav_left", "nav_right", "minus"),
    Side.RIGHT: ("a", "b", "y", "z", "plus"),
}


def side_from_manufacturer_data(manufacturer_data: dict[int, bytes]) -> Side | None:
    payload = manufacturer_data.get(ZWIFT_MANUFACTURER_ID)
    if not payload:
        return None
    return {TYPE_CLICK_V2_RIGHT: Side.RIGHT, TYPE_CLICK_V2_LEFT: Side.LEFT}.get(payload[0])


# --- minimal protobuf reader (the frames are tiny; no need for generated code) ---


def _read_varint(buf: bytes, i: int) -> tuple[int, int]:
    result = shift = 0
    while True:
        if i >= len(buf):
            raise ValueError("truncated varint")
        b = buf[i]
        i += 1
        result |= (b & 0x7F) << shift
        if not b & 0x80:
            return result, i
        shift += 7
        if shift > 63:
            raise ValueError("varint too long")


def proto_fields(buf: bytes) -> Iterator[tuple[int, int, int | bytes]]:
    """Yield (field_number, wire_type, value) for each field in a protobuf message."""
    i = 0
    while i < len(buf):
        key, i = _read_varint(buf, i)
        field, wire_type = key >> 3, key & 7
        if wire_type == 0:
            value, i = _read_varint(buf, i)
        elif wire_type == 1:
            value, i = bytes(buf[i : i + 8]), i + 8
        elif wire_type == 2:
            length, i = _read_varint(buf, i)
            value, i = bytes(buf[i : i + length]), i + length
        elif wire_type == 5:
            value, i = bytes(buf[i : i + 4]), i + 4
        else:
            raise ValueError(f"unsupported wire type {wire_type}")
        if i > len(buf):
            raise ValueError("truncated field")
        yield field, wire_type, value


# --- frame parsing ---


@dataclass(frozen=True)
class ButtonFrame:
    button_map: int

    def pressed(self, side: Side) -> frozenset[str]:
        return frozenset(n for n in SIDE_BUTTONS[side] if not self.button_map & BUTTON_BITS[n])


@dataclass(frozen=True)
class BatteryFrame:
    percent: int


@dataclass(frozen=True)
class HandshakeFrame:
    payload: bytes


@dataclass(frozen=True)
class LockStateFrame:
    """Left puck's lock state (Zwift's "unlock" mechanism).

    Observed as  ff 05 00 ea 05 <len> <protobuf>  with field 1 = serial
    (string) and field 2 = 1 while the puck is locked (button presses are
    suppressed) or 0 while it reports buttons. A locked puck becomes usable
    again for ~50 s after a RESET. Reverse engineered from our own captures;
    not documented anywhere.
    """

    locked: bool
    serial: str


@dataclass(frozen=True)
class ChallengeFrame:
    """The left puck's unlock challenge:  ff 03 00 <payload>.

    Zwift's d-lock service signs the payload (with the rider's Zwift sign-in);
    the puck accepts the answer as  ff 04 00 <reply>  and keeps reporting
    buttons. See zwift_unlock.py.
    """

    payload: bytes


@dataclass(frozen=True)
class OtherFrame:
    opcode: int
    payload: bytes


Frame = ButtonFrame | BatteryFrame | HandshakeFrame | LockStateFrame | ChallengeFrame | OtherFrame

LOCK_STATE_PREFIX = bytes([0xFF, 0x05, 0x00, 0xEA, 0x05])
# Command written to SYNC_RX: reboot the puck (Zp opcode RESET, no payload).
RESET_COMMAND = bytes([0x18])
UNLOCK_CHALLENGE_PREFIX = bytes([0xFF, 0x03, 0x00])
UNLOCK_REPLY_PREFIX = bytes([0xFF, 0x04, 0x00])


def parse_frame(data: bytes) -> Frame | None:
    if not data:
        return None
    if data.startswith(RIDE_ON):
        return HandshakeFrame(bytes(data[len(RIDE_ON) :]))
    if data.startswith(LOCK_STATE_PREFIX) and len(data) > len(LOCK_STATE_PREFIX):
        length = data[len(LOCK_STATE_PREFIX)]
        body = bytes(data[len(LOCK_STATE_PREFIX) + 1 : len(LOCK_STATE_PREFIX) + 1 + length])
        locked = serial = None
        for field, wire_type, value in proto_fields(body):
            if field == 1 and wire_type == 2:
                serial = value.decode(errors="replace")
            elif field == 2 and wire_type == 0:
                locked = bool(value)
        if locked is not None:
            return LockStateFrame(locked, serial or "")
        return OtherFrame(data[0], bytes(data[1:]))
    if data.startswith(UNLOCK_CHALLENGE_PREFIX) and len(data) > len(UNLOCK_CHALLENGE_PREFIX):
        return ChallengeFrame(bytes(data[len(UNLOCK_CHALLENGE_PREFIX) :]))
    opcode, payload = data[0], bytes(data[1:])
    if opcode == OP_CONTROLLER_NOTIFICATION:
        # RideKeyPadStatus { uint32 ButtonMap = 1; repeated AnalogPaddle = 3; }
        for field, wire_type, value in proto_fields(payload):
            if field == 1 and wire_type == 0:
                return ButtonFrame(int(value))
        return OtherFrame(opcode, payload)  # no button map: nothing to act on
    if opcode == OP_BATTERY_NOTIF:
        # BatteryNotification { ChargingState newChgState = 1; uint32 newPercLevel = 2; }
        for field, wire_type, value in proto_fields(payload):
            if field == 2 and wire_type == 0:
                return BatteryFrame(int(value))
        return OtherFrame(opcode, payload)
    return OtherFrame(opcode, payload)

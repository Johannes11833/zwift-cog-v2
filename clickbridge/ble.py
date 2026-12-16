"""BLE connection handling for Zwift Click v2 pucks (via BlueZ/D-Bus through bleak)."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Callable

from bleak import BleakClient, BleakScanner
from bleak.backends.characteristic import BleakGATTCharacteristic
from bleak.backends.device import BLEDevice
from bleak.exc import BleakError
from dbus_fast import BusType, Message, MessageType
from dbus_fast.aio import MessageBus

from . import zwift_protocol as zp

log = logging.getLogger("ble")


async def disconnect_stale_clicks(sides: set[zp.Side], keep: set[str]) -> int:
    """Disconnect Click pucks that BlueZ still holds connected for nobody.

    If a previous run was killed (debugger stop, SIGKILL, crash), BlueZ keeps the
    link open. A connected puck stops advertising, so a scan never finds it
    again until the link is dropped. Returns the number of pucks disconnected.
    """
    bus = await MessageBus(bus_type=BusType.SYSTEM).connect()
    try:
        reply = await bus.call(Message(
            destination="org.bluez", path="/",
            interface="org.freedesktop.DBus.ObjectManager", member="GetManagedObjects",
        ))
        if reply.message_type == MessageType.ERROR:
            raise BleakError(f"BlueZ GetManagedObjects failed: {reply.body}")
        count = 0
        for path, ifaces in reply.body[0].items():
            dev = ifaces.get("org.bluez.Device1")
            if not dev or not dev["Connected"].value or dev["Address"].value in keep:
                continue
            md = dev.get("ManufacturerData")
            side = zp.side_from_manufacturer_data({k: bytes(v.value) for k, v in md.value.items()}) if md else None
            if side not in sides:
                continue
            log.info("%s puck %s: dropping stale connection left over from a previous run",
                     side.value, dev["Address"].value)
            await bus.call(Message(destination="org.bluez", path=path,
                                   interface="org.bluez.Device1", member="Disconnect"))
            count += 1
        return count
    finally:
        bus.disconnect()

# (side, now_pressed, newly_pressed, newly_released)
ButtonCallback = Callable[[zp.Side, frozenset[str], frozenset[str], frozenset[str]], None]


class ClickPuck:
    """One connected Click v2 puck. Created per connection attempt."""

    def __init__(self, device: BLEDevice, side: zp.Side, on_buttons: ButtonCallback):
        self.device = device
        self.side = side
        self.on_buttons = on_buttons
        self.battery: int | None = None
        self.handshake_ok = False
        self.frames_received = 0
        self.closing = False
        self.last_button_frame_at: float | None = None
        self._pressed: frozenset[str] = frozenset()
        self._disconnected = asyncio.Event()
        self._handshake_event = asyncio.Event()
        self._client: BleakClient | None = None

    @property
    def label(self) -> str:
        return f"{self.side.value} puck {self.device.address}"

    async def connect(self) -> None:
        loop = asyncio.get_running_loop()
        self._client = BleakClient(
            self.device,
            disconnected_callback=lambda _c: loop.call_soon_threadsafe(self._disconnected.set),
            timeout=20,
        )
        log.info("%s: connecting...", self.label)
        await self._client.connect()
        try:
            await self._setup()
        except Exception:
            await self.disconnect()
            raise

    async def _setup(self) -> None:
        client = self._client
        assert client is not None
        service = next((s for uuid in zp.SERVICE_UUIDS if (s := client.services.get_service(uuid))), None)
        if service is None:
            found = ", ".join(s.uuid for s in client.services)
            raise BleakError(f"Zwift service not found (firmware locked/too new?). Services: {found}")

        chars = {c.uuid.lower(): c for c in service.characteristics}
        missing = [u for u in (zp.ASYNC_CHAR_UUID, zp.SYNC_RX_CHAR_UUID, zp.SYNC_TX_CHAR_UUID) if u not in chars]
        if missing:
            raise BleakError(f"characteristics missing in {service.uuid}: {missing}")
        log.debug("%s: using service %s", self.label, service.uuid)

        await client.start_notify(chars[zp.ASYNC_CHAR_UUID], self._on_data)
        await client.start_notify(chars[zp.SYNC_TX_CHAR_UUID], self._on_data)

        rx = chars[zp.SYNC_RX_CHAR_UUID]
        await client.write_gatt_char(rx, zp.HANDSHAKE_CLICK_V2, response="write-without-response" not in rx.properties)
        try:
            await asyncio.wait_for(self._handshake_event.wait(), timeout=5)
            log.info("%s: connected, handshake accepted", self.label)
        except asyncio.TimeoutError:
            log.warning("%s: connected, but no RideOn answer to the handshake (will still listen)", self.label)

    def _on_data(self, char: BleakGATTCharacteristic, data: bytearray) -> None:
        self.frames_received += 1
        log.debug("%s: rx %s %s", self.label, char.uuid[4:8], data.hex(" "))
        try:
            frame = zp.parse_frame(bytes(data))
        except ValueError as e:
            log.warning("%s: unparseable frame %s (%s)", self.label, data.hex(" "), e)
            return

        if isinstance(frame, zp.HandshakeFrame):
            self.handshake_ok = True
            self._handshake_event.set()
        elif isinstance(frame, zp.ButtonFrame):
            self.last_button_frame_at = time.monotonic()
            self._update_pressed(frame.pressed(self.side))
        elif isinstance(frame, zp.BatteryFrame):
            if frame.percent != self.battery:
                log.info("%s: battery %d%%", self.label, frame.percent)
            self.battery = frame.percent

    def _update_pressed(self, now: frozenset[str]) -> None:
        # The puck repeats identical frames; only act on changes.
        if now == self._pressed:
            return
        pressed, released = now - self._pressed, self._pressed - now
        self._pressed = now
        self.on_buttons(self.side, now, pressed, released)

    async def wait_disconnected(self) -> None:
        await self._disconnected.wait()
        # Never leave a button "held" on the app side.
        self._update_pressed(frozenset())

    async def disconnect(self) -> None:
        self.closing = True  # we hung up on purpose; not a connection loss
        if self._client is not None:
            try:
                await self._client.disconnect()
            except Exception as e:  # noqa: BLE001 - best effort
                log.debug("%s: disconnect error: %s", self.label, e)
        self._disconnected.set()


class ClickManager:
    """Scans for Click v2 pucks, keeps them connected and reconnects on loss.

    With a ``gate`` (an event set while a trainer app is connected), pucks are
    only connected while the gate is set, and released ``release_delay``
    seconds after it clears, so they can sleep like they do between Zwift
    rides. Without a gate, pucks are kept connected all the time.
    """

    def __init__(
        self,
        on_buttons: ButtonCallback,
        sides: set[zp.Side],
        scan_seconds: float = 5.0,
        gate: asyncio.Event | None = None,
        release_delay: float = 30.0,
        on_pucks_changed: Callable[[], None] = lambda: None,
    ):
        self.on_buttons = on_buttons
        self.sides = sides
        self.scan_seconds = scan_seconds
        self.gate = gate
        self.release_delay = release_delay
        self.on_pucks_changed = on_pucks_changed
        self.pucks: dict[zp.Side, ClickPuck] = {}
        self._seen_other_zwift: set[str] = set()
        self._last_missing_logged: set[zp.Side] = set()

    @property
    def battery(self) -> int | None:
        levels = [p.battery for p in self.pucks.values() if p.battery is not None]
        return min(levels) if levels else None

    async def run(self) -> None:
        sides = ", ".join(sorted(s.value for s in self.sides))
        if self.gate is None:
            log.info("connect mode 'always': keeping Click v2 pucks connected (%s)", sides)
        else:
            log.info("connect mode 'app': connecting Click v2 pucks (%s) only while an app is connected", sides)
        while True:
            if self.gate is not None and not self.gate.is_set():
                await self._wait_for_app()
                continue
            missing = self.sides - self.pucks.keys()
            if not missing:
                await asyncio.sleep(1)
                continue
            await self._scan_and_connect(missing)

    async def _wait_for_app(self) -> None:
        """No app connected: release the pucks (after a grace period) and idle."""
        assert self.gate is not None
        if self.pucks:
            # Grace period, so a brief app reconnect doesn't drop the pucks.
            loop = asyncio.get_running_loop()
            deadline = loop.time() + self.release_delay
            while loop.time() < deadline and self.pucks:
                if self.gate.is_set():
                    return
                await asyncio.sleep(0.5)
            if self.pucks:
                log.info("no app connected for %.0fs; disconnecting pucks so they can sleep", self.release_delay)
                await self.close()
            return
        log.info("no app connected; waiting for MyWhoosh before connecting the pucks")
        await self.gate.wait()
        log.info("app connected; connecting pucks (press a button on each puck to wake it)")
        self._last_missing_logged = set()

    async def _scan_and_connect(self, missing: set[zp.Side]) -> None:
        try:
            owned = {p.device.address for p in self.pucks.values()}
            if await disconnect_stale_clicks(missing, keep=owned):
                await asyncio.sleep(1)  # give the pucks a moment to start advertising again
        except Exception as e:  # noqa: BLE001 - never let cleanup block scanning
            log.debug("stale connection check failed: %s", e)
        try:
            found = await BleakScanner.discover(timeout=self.scan_seconds, return_adv=True)
        except Exception as e:  # noqa: BLE001 - adapter off, D-Bus hiccup, ...
            log.error("scan failed: %s (is Bluetooth powered on?)", e)
            await asyncio.sleep(5)
            return

        for device, adv in found.values():
            if self.gate is not None and not self.gate.is_set():
                return  # app went away during the scan
            side = zp.side_from_manufacturer_data(adv.manufacturer_data)
            if side is None:
                self._note_other_zwift(device, adv.manufacturer_data)
                continue
            if side not in missing:
                continue
            puck = ClickPuck(device, side, self.on_buttons)
            try:
                await puck.connect()  # connect one at a time; BlueZ dislikes parallel connects
            except Exception as e:  # noqa: BLE001
                log.warning("%s: connect failed: %s", puck.label, e)
                continue
            self.pucks[side] = puck
            missing.discard(side)
            asyncio.create_task(self._watch(puck))
            self.on_pucks_changed()

        # Pucks sleep when idle, so with 24/7 operation this is the normal
        # state; only log when the set of missing pucks changes.
        if missing != self._last_missing_logged:
            self._last_missing_logged = set(missing)
            if missing:
                log.info(
                    "waiting for: %s (press a button on the puck to wake it up)",
                    ", ".join(sorted(s.value for s in missing)),
                )

    async def _watch(self, puck: ClickPuck) -> None:
        await puck.wait_disconnected()
        if puck.closing:
            log.info("%s: disconnected", puck.label)
        else:
            log.warning("%s: disconnected after %d frames; will reconnect", puck.label, puck.frames_received)
        if self.pucks.get(puck.side) is puck:
            del self.pucks[puck.side]
            self.on_pucks_changed()

    def _note_other_zwift(self, device: BLEDevice, manufacturer_data: dict[int, bytes]) -> None:
        payload = manufacturer_data.get(zp.ZWIFT_MANUFACTURER_ID)
        if payload and device.address not in self._seen_other_zwift:
            self._seen_other_zwift.add(device.address)
            log.info("ignoring Zwift device %s (%s), type byte 0x%02x is not a Click v2",
                     device.address, device.name, payload[0])

    async def close(self) -> None:
        for side, puck in list(self.pucks.items()):
            await puck.disconnect()
            if self.pucks.get(side) is puck:
                del self.pucks[side]
        self.on_pucks_changed()

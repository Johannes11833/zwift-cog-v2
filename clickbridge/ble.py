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
from .zwift_unlock import SignInRejected, UnlockError, ZwiftUnlock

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
# (puck, locked)
LockCallback = Callable[["ClickPuck", bool], None]
# (puck, challenge payload)
ChallengeCallback = Callable[["ClickPuck", bytes], None]


class ClickPuck:
    """One connected Click v2 puck. Created per connection attempt."""

    def __init__(
        self,
        device: BLEDevice,
        side: zp.Side,
        on_buttons: ButtonCallback,
        on_lock: LockCallback | None = None,
        on_challenge: ChallengeCallback | None = None,
    ):
        self.device = device
        self.side = side
        self.on_buttons = on_buttons
        self.on_lock = on_lock
        self.on_challenge = on_challenge
        self.connected_at = time.monotonic()
        self.locked: bool | None = None  # from the puck's lock-state message; None until reported
        self.resetting = False
        self.unlocked_via_zwift = False
        self.battery: int | None = None
        # Prefer the standard Battery Level characteristic when present: the
        # left puck's Zwift battery frames disagree with it (100% vs 90%).
        self._standard_battery = False
        self.handshake_ok = False
        self.frames_received = 0
        self.closing = False
        self.last_button_frame_at: float | None = None
        # The left puck also sends button frames when a right button is pressed
        # (with none of its own buttons set), so frames don't mean "pressed here".
        self.last_press_at: float | None = None
        self._pressed: frozenset[str] = frozenset()
        self._disconnected = asyncio.Event()
        self._handshake_event = asyncio.Event()
        self._client: BleakClient | None = None
        self._rx: BleakGATTCharacteristic | None = None

    @property
    def label(self) -> str:
        return f"{self.side.value} puck {self.device.address}"

    async def connect(self) -> None:
        loop = asyncio.get_running_loop()
        self._client = BleakClient(
            self.device,
            disconnected_callback=lambda _c: loop.call_soon_threadsafe(self._disconnected.set),
            timeout=10,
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

        await self._setup_standard_battery(client)

        self._rx = rx = chars[zp.SYNC_RX_CHAR_UUID]
        await client.write_gatt_char(rx, zp.HANDSHAKE_CLICK_V2, response="write-without-response" not in rx.properties)
        try:
            await asyncio.wait_for(self._handshake_event.wait(), timeout=5)
            self.connected_at = time.monotonic()
            log.info("%s: connected, handshake accepted", self.label)
        except asyncio.TimeoutError:
            log.warning("%s: connected, but no RideOn answer to the handshake (will still listen)", self.label)

    async def _setup_standard_battery(self, client: BleakClient) -> None:
        """Read and follow the standard Battery Level characteristic, if present."""
        char = client.services.get_characteristic(zp.BATTERY_LEVEL_CHAR_UUID)
        if char is None:
            return
        try:
            self._set_battery((await client.read_gatt_char(char))[0])
            self._standard_battery = True
            if "notify" in char.properties:
                await client.start_notify(char, lambda _c, data: data and self._set_battery(data[0]))
        except Exception as e:  # noqa: BLE001 - battery is nice to have, never fatal
            log.debug("%s: standard battery level unavailable: %s", self.label, e)

    def _set_battery(self, percent: int) -> None:
        if percent != self.battery:
            log.info("%s: battery %d%%", self.label, percent)
        self.battery = percent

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
            if not self._standard_battery:
                self._set_battery(frame.percent)
        elif isinstance(frame, zp.ChallengeFrame):
            if self.on_challenge:
                self.on_challenge(self, frame.payload)
        elif isinstance(frame, zp.LockStateFrame):
            if frame.locked != self.locked:
                log.info("%s: firmware reports %s", self.label,
                         "LOCKED (buttons suppressed)" if frame.locked else "unlocked (buttons active)")
                self.locked = frame.locked
                if self.on_lock:
                    self.on_lock(self, frame.locked)

    @property
    def pressed(self) -> frozenset[str]:
        return self._pressed

    @property
    def idle_since(self) -> float:
        """When the puck last showed button activity (or connected)."""
        return max(self.connected_at, self.last_button_frame_at or 0.0)

    async def write(self, data: bytes) -> None:
        assert self._client is not None and self._rx is not None
        await self._client.write_gatt_char(self._rx, data, response=False)

    async def reset(self) -> None:
        """Reboot the puck. It drops the link right away and advertises again ~1 s later."""
        self.resetting = True
        await self.write(zp.RESET_COMMAND)

    def _update_pressed(self, now: frozenset[str]) -> None:
        # The puck repeats identical frames; only act on changes.
        if now == self._pressed:
            return
        pressed, released = now - self._pressed, self._pressed - now
        if pressed:
            self.last_press_at = time.monotonic()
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
        left_reset: bool = True,
        min_reset_interval: float = 10.0,
        unlock: ZwiftUnlock | None = None,
        right_idle_reset: float = 50.0,
    ):
        self.on_buttons = on_buttons
        # Workaround for Zwift's lock on the left puck: reboot it whenever it
        # reports "locked"; it then reports buttons again for ~50 s.
        self.left_reset = left_reset
        self.min_reset_interval = min_reset_interval
        self.sides = sides
        self.scan_seconds = scan_seconds
        self.gate = gate
        self.release_delay = release_delay
        self.on_pucks_changed = on_pucks_changed
        self.pucks: dict[zp.Side, ClickPuck] = {}
        self._seen_other_zwift: set[str] = set()
        self._last_missing_logged: set[zp.Side] = set()
        self._last_reset_at: dict[zp.Side, float] = {}
        self._reset_started_at: dict[zp.Side, float] = {}  # pending: reset sent, not reconnected yet
        self._resets_without_unlock: dict[zp.Side, int] = {}
        # After a reset, don't look for that puck until it has really rebooted:
        # reconnecting too early hits the old link (slow connect, a stray
        # "disconnected" event for the new link).
        self.reconnect_delay = 1.5
        self._hold_until: dict[zp.Side, float] = {}
        # Answer the left puck's unlock challenge via Zwift (None: not signed in).
        self.unlock = unlock
        self._solves: dict[zp.Side, asyncio.Task] = {}
        self.last_unlock_at: float | None = None  # unix time of the last successful unlock
        self.last_unlock_error: dict | None = None  # {"time": unix time, "message": ...}
        self.unlock_failures = 0  # in a row; reset by a successful unlock
        # A right puck without its left partner falls asleep ~65 s after its last
        # button; restart it after this many idle seconds instead (0: off). With
        # the left puck connected it stays awake, so that case is left alone.
        self.right_idle_reset = right_idle_reset
        self._left_seen_at = 0.0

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
            now = time.monotonic()
            self._hold_until = {s: t for s, t in self._hold_until.items() if t > now}
            missing = {s for s in self.sides - self.pucks.keys() if self._hold_until.get(s, 0) <= now}
            if not missing:
                await asyncio.sleep(0.25 if self._hold_until else 1)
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
        # Stop scanning as soon as a wanted puck shows up (after a reset it is
        # back ~1 s later; a fixed-length scan would add seconds of downtime).
        sides_seen: dict[str, zp.Side] = {}

        def wanted(device: BLEDevice, adv) -> bool:  # noqa: ANN001
            side = zp.side_from_manufacturer_data(adv.manufacturer_data)
            if side is None:
                self._note_other_zwift(device, adv.manufacturer_data)
                return False
            sides_seen[device.address] = side
            return side in missing

        try:
            device = await BleakScanner.find_device_by_filter(wanted, timeout=self.scan_seconds)
        except Exception as e:  # noqa: BLE001 - adapter off, D-Bus hiccup, ...
            log.error("scan failed: %s (is Bluetooth powered on?)", e)
            await asyncio.sleep(5)
            return

        if device is not None and (self.gate is None or self.gate.is_set()):
            side = sides_seen[device.address]
            puck = ClickPuck(device, side, self.on_buttons, on_lock=self._on_lock, on_challenge=self._on_challenge)
            try:
                await puck.connect()
            except Exception as e:  # noqa: BLE001
                log.warning("%s: connect failed: %s", puck.label, e)
            else:
                self.pucks[side] = puck
                missing.discard(side)
                asyncio.create_task(self._watch(puck))
                if side is zp.Side.RIGHT and self.right_idle_reset > 0:
                    asyncio.create_task(self._watch_idle(puck))
                self.on_pucks_changed()
                if (started := self._reset_started_at.pop(side, None)) is not None:
                    log.info("%s: back after restart (%.1fs without buttons)", puck.label, time.monotonic() - started)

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
        if puck.resetting:
            log.debug("%s: rebooting", puck.label)
        elif puck.closing:
            log.info("%s: disconnected", puck.label)
        else:
            log.warning("%s: disconnected after %d frames; will reconnect", puck.label, puck.frames_received)
        if self.pucks.get(puck.side) is puck:
            del self.pucks[puck.side]
            self.on_pucks_changed()

    def _on_lock(self, puck: ClickPuck, locked: bool) -> None:
        if not locked:
            self._resets_without_unlock[puck.side] = 0
            return
        if self.left_reset and puck.side is zp.Side.LEFT and not puck.resetting:
            asyncio.create_task(self._reset_puck(puck))
        elif puck.side is zp.Side.LEFT:
            log.warning("%s: locked; its buttons won't work (LEFT_PUCK_RESET is off)", puck.label)

    async def _reset_puck(self, puck: ClickPuck) -> None:
        """Restart the left puck after it reported 'locked'."""
        side = puck.side
        # Back off if resets stop helping (e.g. a firmware change), instead of
        # rebooting the puck in a tight loop.
        failures = self._resets_without_unlock.get(side, 0)
        interval = self.min_reset_interval if failures < 3 else 60.0
        if failures == 3:
            log.warning("%s: restarts don't unlock it any more; retrying only once a minute", puck.label)
        wait = self._last_reset_at.get(side, -1e9) + interval - time.monotonic()
        if wait > 0:
            await asyncio.sleep(wait)
        if await self._restart(puck, "locked by firmware; restarting it to re-enable its buttons"):
            self._resets_without_unlock[side] = failures + 1

    async def _restart(self, puck: ClickPuck, why: str) -> bool:
        """Reboot a puck (it reconnects a few seconds later). Returns False if skipped."""
        side = puck.side
        # Don't cut off a press in progress (e.g. holding steer); give up waiting after 3 s.
        for _ in range(30):
            if not puck.pressed:
                break
            await asyncio.sleep(0.1)
        if puck.closing or puck.resetting or self.pucks.get(side) is not puck:
            return False
        log.info("%s: %s", puck.label, why)
        self._last_reset_at[side] = self._reset_started_at[side] = time.monotonic()
        self._hold_until[side] = time.monotonic() + self.reconnect_delay
        try:
            await puck.reset()
        except Exception as e:  # noqa: BLE001
            log.warning("%s: restart command failed (%s); disconnecting instead", puck.label, e)
            await puck.disconnect()
        return True

    async def _watch_idle(self, puck: ClickPuck, tick: float = 1.0) -> None:
        """Restart a right puck that is alone and idle, before it falls asleep."""
        while self.pucks.get(puck.side) is puck and not puck.resetting and not puck.closing:
            now = time.monotonic()
            # The left puck keeps the right one awake; it counts as present while
            # it is connected or restarting.
            if zp.Side.LEFT in self.pucks or zp.Side.LEFT in self._reset_started_at:
                self._left_seen_at = now
            idle = now - max(puck.idle_since, self._left_seen_at)
            if idle >= self.right_idle_reset and not puck.pressed:
                await self._restart(puck, f"no button for {idle:.0f}s and no left puck; "
                                          "restarting it before it falls asleep")
                return
            await asyncio.sleep(tick)

    def _on_challenge(self, puck: ClickPuck, payload: bytes) -> None:
        if self.unlock is None or not self.unlock.ready:
            log.debug("%s: unlock challenge ignored (not signed in to Zwift)", puck.label)
            return
        # The puck may repeat its challenge; only the newest one gets answered.
        if (task := self._solves.get(puck.side)) and not task.done():
            task.cancel()
        self._solves[puck.side] = asyncio.create_task(self._answer_challenge(puck, payload))

    async def _answer_challenge(self, puck: ClickPuck, payload: bytes) -> None:
        assert self.unlock is not None
        try:
            reply = await asyncio.wait_for(self.unlock.solve(payload), timeout=10)
        except SignInRejected as e:
            self.last_unlock_error = {"time": time.time(), "message": str(e)}
            self.unlock_failures += 1
            log.warning("%s: %s; run `python -m clickbridge.zwift_login` again "
                        "(falling back to restarting the puck)", puck.label, e)
            return
        except (UnlockError, asyncio.TimeoutError) as e:
            self.last_unlock_error = {"time": time.time(), "message": str(e) or "timeout"}
            self.unlock_failures += 1
            log.warning("%s: Zwift unlock failed: %s (falling back to restarting the puck)",
                        puck.label, e or "timeout")
            return
        if puck.closing or puck.resetting or self.pucks.get(puck.side) is not puck:
            return
        try:
            await puck.write(zp.UNLOCK_REPLY_PREFIX + reply)
        except Exception as e:  # noqa: BLE001
            log.warning("%s: could not send the unlock answer: %s", puck.label, e)
            return
        puck.unlocked_via_zwift = True
        self.last_unlock_at = time.time()
        self.unlock_failures = 0
        log.info("%s: unlocked via Zwift", puck.label)

    def snapshot(self) -> dict:
        """Current state of both pucks, for the status page."""
        now = time.monotonic()
        waiting = self.gate is None or self.gate.is_set()
        pucks = {}
        for side in zp.Side:
            puck = self.pucks.get(side)
            if puck is not None:
                state = "restarting" if puck.resetting else "connected"
            elif side not in self.sides:
                state = "disabled"
            elif side in self._reset_started_at:
                state = "restarting"
            else:
                state = "searching" if waiting else "idle"
            pucks[side.value] = {
                "state": state,
                "buttons": list(zp.SIDE_BUTTONS[side]),
                **({
                    "address": puck.device.address,
                    "battery": puck.battery,
                    "locked": puck.locked,
                    "unlocked_via_zwift": puck.unlocked_via_zwift,
                    "pressed": sorted(puck.pressed),
                    "connected_for": round(now - puck.connected_at),
                    "last_press": None if puck.last_press_at is None else round(now - puck.last_press_at),
                } if puck is not None else {}),
            }
        return {
            "connect_mode": "always" if self.gate is None else "app",
            "zwift_unlock": self.unlock is not None and self.unlock.ready,
            "zwift": {"last_unlock": self.last_unlock_at, "last_error": self.last_unlock_error,
                      "failures": self.unlock_failures},
            "left_reset": self.left_reset,
            "right_idle_reset": self.right_idle_reset,
            "pucks": pucks,
        }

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

"""OpenBikeControl network endpoint (mDNS + TCP), which MyWhoosh supports natively.

Spec: https://github.com/OpenBikeControl/openbikecontrol-protocol (MDNS.md, PROTOCOL.md)

We are the "device": we advertise `_openbikecontrol._tcp`, MyWhoosh connects
to our TCP port and receives binary button-state messages.
"""

from __future__ import annotations

import asyncio
import logging
import socket
from typing import Callable, Iterable

from zeroconf import IPVersion, ServiceInfo
from zeroconf.asyncio import AsyncZeroconf

log = logging.getLogger("obc")

SERVICE_TYPE = "_openbikecontrol._tcp.local."
OBC_SERVICE_UUID = "d273f680-d548-419d-b9d1-fa0472345229"
DEFAULT_PORT = 36867

MSG_BUTTON_STATE = 0x01
MSG_DEVICE_STATUS = 0x02
MSG_HAPTIC = 0x03
MSG_APP_INFO = 0x04
MSG_KEEPALIVE = 0x00  # app -> us; undocumented, sent by MyWhoosh

BUTTON_NAMES = {
    0x01: "Shift Up", 0x02: "Shift Down", 0x03: "Gear Set",
    0x10: "Up", 0x11: "Down", 0x12: "Left", 0x13: "Right", 0x14: "Select", 0x15: "Back",
    0x16: "Menu", 0x17: "Home", 0x18: "Steer Left", 0x19: "Steer Right", 0x1A: "Brake",
    0x20: "Emote", 0x21: "Push to Talk", 0x24: "Screenshot",
    0x30: "Increase Difficulty", 0x31: "Decrease Difficulty", 0x32: "Skip Interval",
    0x33: "Pause", 0x34: "Resume", 0x35: "Lap", 0x37: "U-Turn",
    0x40: "Camera View", 0x44: "HUD Toggle", 0x45: "Map Toggle",
    0x50: "Power-up 1", 0x51: "Power-up 2", 0x52: "Power-up 3",
}


def button_name(button_id: int) -> str:
    return f"{BUTTON_NAMES.get(button_id, 'Unknown')} (0x{button_id:02X})"


def encode_button_state(states: Iterable[tuple[int, int]]) -> bytes:
    out = bytearray([MSG_BUTTON_STATE])
    for button_id, state in states:
        out += bytes([button_id, state])
    return bytes(out)


def encode_device_status(battery: int | None, connected: bool) -> bytes:
    return bytes([MSG_DEVICE_STATUS, 0xFF if battery is None else max(0, min(100, battery)), 1 if connected else 0])


def default_advertise_ip() -> str:
    """IP of the interface with the default route (no packet is sent)."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.connect(("192.0.2.1", 9))  # TEST-NET address; UDP connect only picks a route
        return s.getsockname()[0]


class ObcServer:
    def __init__(
        self,
        name: str,
        advertise_ip: str,
        port: int = DEFAULT_PORT,
        status: Callable[[], tuple[int | None, bool]] = lambda: (None, True),
        app_timeout: float = 30.0,
    ):
        self.name = name
        self.advertise_ip = advertise_ip
        self.port = port
        self.status = status
        self.app_timeout = app_timeout
        self._clients: dict[asyncio.StreamWriter, str] = {}
        self._app_names: dict[str, str] = {}  # peer -> "MyWhoosh 5.7.0" once identified
        self._app_buttons: dict[str, list[int]] = {}  # peer -> button ids it supports (absent: all)
        # Set while at least one app (MyWhoosh, test client, ...) is connected.
        self.app_connected = asyncio.Event()
        self._server: asyncio.Server | None = None
        self._zc: AsyncZeroconf | None = None
        self._info: ServiceInfo | None = None
        self._tasks: list[asyncio.Task] = []

    @property
    def client_count(self) -> int:
        return len(self._clients)

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._handle_client, host="0.0.0.0", port=self.port)
        log.info("TCP server listening on port %d", self.port)

        host_label = "".join(c if c.isalnum() else "-" for c in f"{socket.gethostname()}-clickbridge").lower()
        self._info = ServiceInfo(
            SERVICE_TYPE,
            f"{self.name}.{SERVICE_TYPE}",
            addresses=[socket.inet_aton(self.advertise_ip)],
            port=self.port,
            server=f"{host_label}.local.",
            properties={
                "version": "1",
                "id": host_label,
                "name": self.name,
                "service-uuids": OBC_SERVICE_UUID,
                "manufacturer": "clickbridge",
                "model": "Zwift Click v2 bridge",
            },
        )
        # Bind mDNS only to the LAN interface so docker/VPN addresses are never
        # announced (MyWhoosh connects to the first address it resolves).
        self._zc = AsyncZeroconf(interfaces=[self.advertise_ip], ip_version=IPVersion.V4Only)
        await self._zc.async_register_service(self._info)
        log.info("mDNS: advertising '%s' (%s) at %s:%d", self.name, SERVICE_TYPE, self.advertise_ip, self.port)
        self._tasks.append(asyncio.create_task(self._status_loop()))

    async def stop(self) -> None:
        for t in self._tasks:
            t.cancel()
        if self._zc and self._info:
            await self._zc.async_unregister_service(self._info)
            await self._zc.async_close()
        for w in list(self._clients):
            w.close()
        if self._server:
            self._server.close()

    def snapshot(self) -> dict:
        """Connected apps and how we're advertised, for the status page."""
        return {
            "name": self.name,
            "address": f"{self.advertise_ip}:{self.port}",
            "apps": [{"peer": p, "name": self._app_names.get(p), "buttons": self._app_buttons.get(p)}
                     for p in self._clients.values()],
        }

    def send_buttons(self, states: list[tuple[int, int]]) -> None:
        if not states:
            return
        self._broadcast(encode_button_state(states))

    def send_status(self) -> None:
        battery, connected = self.status()
        self._broadcast(encode_device_status(battery, connected))

    def _broadcast(self, msg: bytes) -> None:
        for writer, peer in list(self._clients.items()):
            try:
                writer.write(msg)
            except Exception as e:  # noqa: BLE001
                log.warning("write to %s failed: %s", peer, e)

    async def _status_loop(self) -> None:
        while True:
            await asyncio.sleep(30)  # spec: every 30-60 s
            self.send_status()

    async def _handle_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        host, port = writer.get_extra_info("peername")[:2]
        peer = f"{host}:{port}"
        # Messages have no length prefix; send each one immediately instead of
        # letting Nagle's algorithm glue a press and its release together.
        sock = writer.get_extra_info("socket")
        if sock is not None:
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self._clients[writer] = peer
        self.app_connected.set()
        log.info("app connected from %s", peer)
        battery, connected = self.status()
        writer.write(encode_device_status(battery, connected))
        try:
            await self._read_loop(reader, peer)
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            self._clients.pop(writer, None)
            self._app_names.pop(peer, None)
            self._app_buttons.pop(peer, None)
            if not self._clients:
                self.app_connected.clear()
            writer.close()
            log.info("app %s disconnected", peer)

    async def _read_loop(self, reader: asyncio.StreamReader, peer: str) -> None:
        # Apps that send keep-alives (MyWhoosh: every 8 s) are dropped once they
        # go silent, so a tablet that sleeps or leaves the Wi-Fi without closing
        # the connection is noticed in seconds, not after ~15 min of TCP retries.
        # Apps that never sent one are not timed out.
        timeout: float | None = None
        while True:
            try:
                msg_type = (await asyncio.wait_for(reader.readexactly(1), timeout))[0]
            except asyncio.TimeoutError:
                log.warning("app %s silent for %.0fs; treating it as gone", peer, timeout)
                return
            if msg_type == MSG_KEEPALIVE:
                # Not in the spec; MyWhoosh sends 0x00 + one byte every 8 s.
                payload = await reader.readexactly(1)
                if timeout is None:
                    log.debug("app %s sends keep-alives (0x00 %s); will drop it after %.0fs of silence",
                              peer, payload.hex(), self.app_timeout)
                timeout = self.app_timeout
            elif msg_type == MSG_APP_INFO:
                _version = (await reader.readexactly(1))[0]
                app_id = (await reader.readexactly((await reader.readexactly(1))[0])).decode(errors="replace")
                app_ver = (await reader.readexactly((await reader.readexactly(1))[0])).decode(errors="replace")
                buttons = await reader.readexactly((await reader.readexactly(1))[0])
                supported = ", ".join(button_name(b) for b in buttons) or "all"
                self._app_names[peer] = f"{app_id} {app_ver}".strip()
                if buttons:
                    self._app_buttons[peer] = list(buttons)
                log.info("app %s identified as '%s' %s; supported buttons: %s", peer, app_id, app_ver, supported)
            elif msg_type == MSG_HAPTIC:
                pattern, duration, intensity = await reader.readexactly(3)
                log.debug("app %s haptic request pattern=%d duration=%d intensity=%d (not supported)",
                          peer, pattern, duration, intensity)
            else:
                # Unknown message length: we can't resync, so drop what's buffered.
                junk = await reader.read(1024)
                log.warning("app %s sent unknown message type 0x%02x: %s", peer, msg_type, junk.hex(" ") or "(no data)")

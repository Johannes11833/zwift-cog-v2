"""Stand-in for MyWhoosh: discover the bridge via mDNS, connect and print button events.

    python -m clickbridge.obc_client            # discover via mDNS
    python -m clickbridge.obc_client HOST PORT  # connect directly
"""

from __future__ import annotations

import asyncio
import socket
import sys

from zeroconf import ServiceStateChange
from zeroconf.asyncio import AsyncServiceBrowser, AsyncServiceInfo, AsyncZeroconf

from .obc import MSG_APP_INFO, MSG_BUTTON_STATE, MSG_DEVICE_STATUS, SERVICE_TYPE, button_name


async def discover(timeout: float = 10) -> tuple[str, int]:
    found: asyncio.Queue[str] = asyncio.Queue()
    zc = AsyncZeroconf()

    def on_change(zeroconf, service_type, name, state_change):  # noqa: ANN001
        if state_change is ServiceStateChange.Added:
            found.put_nowait(name)

    browser = AsyncServiceBrowser(zc.zeroconf, SERVICE_TYPE, handlers=[on_change])
    try:
        name = await asyncio.wait_for(found.get(), timeout)
        info = AsyncServiceInfo(SERVICE_TYPE, name)
        if not await info.async_request(zc.zeroconf, 3000):
            raise RuntimeError(f"could not resolve {name}")
        host = socket.inet_ntoa(info.addresses[0])
        props = {k.decode(): (v or b"").decode() for k, v in info.properties.items()}
        print(f"found '{name}' at {host}:{info.port} (server {info.server}) TXT={props}")
        return host, info.port
    finally:
        await browser.async_cancel()
        await zc.async_close()


async def main() -> None:
    host, port = (sys.argv[1], int(sys.argv[2])) if len(sys.argv) == 3 else await discover()
    reader, writer = await asyncio.open_connection(host, port)
    app_id, version = b"obc-test-client", b"0.1"
    writer.write(bytes([MSG_APP_INFO, 1, len(app_id)]) + app_id + bytes([len(version)]) + version + bytes([0]))
    print("connected; press buttons on the Click (Ctrl+C to quit)")
    while True:
        msg_type = (await reader.readexactly(1))[0]
        if msg_type == MSG_DEVICE_STATUS:
            battery, connected = await reader.readexactly(2)
            print(f"status: battery={'n/a' if battery == 0xFF else f'{battery}%'} connected={bool(connected)}")
        elif msg_type == MSG_BUTTON_STATE:
            # Messages are not length-prefixed; a button message is whatever
            # arrived in this chunk (good enough for a debug tool).
            rest = await reader.read(512)
            pairs = [(rest[i], rest[i + 1]) for i in range(0, len(rest) - 1, 2)]
            print("buttons:", ", ".join(f"{button_name(b)}={'down' if s else 'up'}" for b, s in pairs))
        else:
            print(f"unknown message 0x{msg_type:02x}: {(await reader.read(512)).hex(' ')}")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass

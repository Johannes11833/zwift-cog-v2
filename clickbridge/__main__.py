"""Zwift Click v2 -> MyWhoosh bridge (via the OpenBikeControl network protocol)."""

from __future__ import annotations

import asyncio
import logging
import os
import signal

from . import zwift_protocol as zp
from .ble import ClickManager
from .mapping import build_map
from .obc import ObcServer, button_name, default_advertise_ip

log = logging.getLogger("bridge")


def env_flag(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in ("1", "true", "yes", "on")


async def main() -> None:
    right_only = env_flag("RIGHT_SIDE_ONLY")
    sides = {zp.Side.RIGHT} if right_only else {zp.Side(s.strip()) for s in os.environ.get("CLICK_SIDES", "left,right").split(",")}
    mapping = build_map(os.environ.get("BUTTON_MAP", ""), right_side_only=right_only)

    manager: ClickManager | None = None
    server = ObcServer(
        name=os.environ.get("OBC_NAME", "Zwift Click v2"),
        advertise_ip=os.environ.get("ADVERTISE_IP") or default_advertise_ip(),
        port=int(os.environ.get("OBC_PORT", "36867")),
        status=lambda: (manager.battery if manager else None, bool(manager and manager.pucks)),
        app_timeout=float(os.environ.get("APP_TIMEOUT", "30")),
    )

    def on_buttons(side: zp.Side, now: frozenset[str], pressed: frozenset[str], released: frozenset[str]) -> None:
        states: list[tuple[int, int]] = []
        for button, state in [(b, 1) for b in sorted(pressed)] + [(b, 0) for b in sorted(released)]:
            actions = mapping.get(button, [])
            states += [(i, value if state else 0x00) for i, value in actions]
            log.info(
                "%-5s %-9s %-8s -> %s%s",
                side.value, button, "pressed" if state else "released",
                ", ".join(button_name(i) + (f" value 0x{v:02X}" if v != 0x01 and state else "") for i, v in actions)
                or "(unmapped)",
                "" if server.client_count else "  [no app connected]",
            )
        server.send_buttons(states)

    # "app": only hold the pucks while MyWhoosh (or any OBC app) is connected,
    # so they can sleep between rides. "always": keep them connected (debugging).
    connect_mode = os.environ.get("CONNECT_MODE", "app").strip().lower()
    if connect_mode not in ("app", "always"):
        raise SystemExit(f"CONNECT_MODE must be 'app' or 'always', not '{connect_mode}'")
    manager = ClickManager(
        on_buttons,
        sides,
        gate=server.app_connected if connect_mode == "app" else None,
        release_delay=float(os.environ.get("APP_DISCONNECT_GRACE", "30")),
        on_pucks_changed=server.send_status,
        # Reboot the left puck whenever Zwift's lock kicks in (~every 50 s).
        left_reset=os.environ.get("LEFT_PUCK_RESET", "true").strip().lower() not in ("0", "false", "no", "off"),
    )
    await server.start()

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)

    run_task = asyncio.create_task(manager.run())
    await stop.wait()
    log.info("shutting down")
    run_task.cancel()
    await manager.close()
    await server.stop()


if __name__ == "__main__":
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)-7s %(name)-6s %(message)s",
        datefmt="%H:%M:%S",
    )
    logging.getLogger("bleak").setLevel(logging.WARNING)
    asyncio.run(main())

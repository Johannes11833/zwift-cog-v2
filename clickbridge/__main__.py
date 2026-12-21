"""Zwift Click v2 -> MyWhoosh bridge (via the OpenBikeControl network protocol)."""

from __future__ import annotations

import asyncio
import logging
import os
import signal
import time
from pathlib import Path

from . import zwift_protocol as zp
from .ble import ClickManager
from .mapping import build_map
from .obc import BUTTON_NAMES, ObcServer, button_name, default_advertise_ip
from .notify import EventWatcher, Notifier, targets_from_env
from .web import LogBuffer, WebServer
from .zwift_unlock import ZwiftUnlock, token_file_from_env

log = logging.getLogger("bridge")


def env_flag(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in ("1", "true", "yes", "on")


def read_version() -> str | None:
    try:
        return (Path(__file__).resolve().parent.parent / "version.txt").read_text().strip()
    except OSError:
        return None


async def main(logs: LogBuffer | None = None) -> None:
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
    # Unlock the left puck through Zwift if signed in (python -m clickbridge.zwift_login).
    unlock: ZwiftUnlock | None = None
    signin: ZwiftUnlock | None = None  # also kept when expired, for the status page
    if zp.Side.LEFT in sides:
        signin = candidate = ZwiftUnlock(token_file_from_env())
        if candidate.load() and candidate.rejected:
            log.warning("the Zwift sign-in in %s has expired or was revoked: the left puck is kept working by "
                        "restarting it; run `python -m clickbridge.zwift_login` to unlock it again",
                        candidate.token_file)
        elif candidate.ready:
            unlock = candidate
            log.info("Zwift sign-in found (%s): the left puck is unlocked via Zwift", candidate.token_file)
        else:
            log.info("no Zwift sign-in (%s): the left puck is kept working by restarting it; "
                     "run `python -m clickbridge.zwift_login` to unlock it instead", candidate.token_file)
    manager = ClickManager(
        on_buttons,
        sides,
        gate=server.app_connected if connect_mode == "app" else None,
        release_delay=float(os.environ.get("APP_DISCONNECT_GRACE", "30")),
        on_pucks_changed=server.send_status,
        # Reboot the left puck whenever Zwift's lock kicks in (~every 50 s).
        left_reset=os.environ.get("LEFT_PUCK_RESET", "true").strip().lower() not in ("0", "false", "no", "off"),
        unlock=unlock,
        # A right puck without its left partner sleeps ~65 s after its last button.
        right_idle_reset=float(os.environ.get("RIGHT_IDLE_RESET", "50")),
    )
    await server.start()
    started, version = time.time(), read_version()

    # Notifications (NOTIFY_URLS, e.g. in .env): low battery, Zwift sign-in problems.
    try:
        notifier = Notifier(targets_from_env())
    except ValueError as e:
        raise SystemExit(f"notifications: {e}") from None
    notify_task: asyncio.Task | None = None
    if notifier.targets:
        low_battery = int(os.environ.get("LOW_BATTERY", "20"))
        log.info("notifications to %s (%s); low battery at %s", ", ".join(notifier.services),
                 ", ".join(t.masked for t in notifier.targets), f"{low_battery}%" if low_battery else "off")
        notify_task = asyncio.create_task(EventWatcher(low_battery=low_battery).run(
            lambda: status_snapshot(version, started, server, manager, signin, mapping, notifier), notifier))

    # Status page (live puck/app status and log); WEB_PORT=0 turns it off.
    web: WebServer | None = None
    web_port = int(os.environ.get("WEB_PORT", "8080"))
    if logs is not None and web_port:
        logs.bind(asyncio.get_running_loop())
        web = WebServer(
            status=lambda: status_snapshot(version, started, server, manager, signin, mapping, notifier),
            logs=logs,
            host=os.environ.get("WEB_HOST", "0.0.0.0"),
            port=web_port,
            lan_ip=server.advertise_ip,
        )
        try:
            await web.start()
        except OSError as e:
            log.error("status page disabled: cannot listen on port %d (%s); set WEB_PORT", web_port, e)
            web = None

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)

    run_task = asyncio.create_task(manager.run())
    await stop.wait()
    log.info("shutting down")
    run_task.cancel()
    if notify_task:
        notify_task.cancel()
    await manager.close()
    await server.stop()
    if web:
        await web.stop()


def zwift_state(signin: ZwiftUnlock | None) -> str:
    if signin is None:
        return "not_used"  # left puck not used
    if signin.rejected:
        return "expired"
    return "signed_in" if signin.ready else "not_signed_in"


def status_snapshot(version, started, server, manager, signin, mapping, notifier=None) -> dict:  # noqa: ANN001
    snap = {"version": version, "started": started, "bridge": server.snapshot(), **manager.snapshot()}
    snap["notify"] = notifier.services if notifier else []
    snap["zwift"]["state"] = zwift_state(signin)
    snap["mapping"] = {
        button: [{"id": i, "value": v, "name": BUTTON_NAMES.get(i, f"0x{i:02X}")} for i, v in actions]
        for button, actions in mapping.items()
    }
    return snap


if __name__ == "__main__":
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)-7s %(name)-6s %(message)s",
        datefmt="%H:%M:%S",
    )
    logging.getLogger("bleak").setLevel(logging.WARNING)
    logs = LogBuffer()
    logging.getLogger().addHandler(logs)
    asyncio.run(main(logs))

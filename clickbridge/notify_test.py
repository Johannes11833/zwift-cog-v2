"""Send a test notification to every configured target.

    set -a; . ./.env; set +a; python -m clickbridge.notify_test
    docker compose run --rm clickbridge python -m clickbridge.notify_test

--samples also sends an example of every notification the bridge can send.
"""

from __future__ import annotations

import asyncio
import logging
import sys

from .notify import EventWatcher, Notifier, targets_from_env


def samples() -> list:
    """One example of each event, produced by the real event logic."""
    watcher = EventWatcher(low_battery=20, unlock_failures=3)
    events = watcher.check(
        {
            "pucks": {
                "left": {"state": "connected", "battery": 80},
                "right": {"state": "connected", "battery": 18},
            },
            "zwift": {
                "state": "signed_in",
                "failures": 3,
                "last_error": {
                    "message": "cannot reach Zwift (Temporary failure in name resolution)"
                },
            },
        }
    )
    return events + watcher.check(
        {"pucks": {}, "zwift": {"state": "expired", "failures": 0}}
    )


def main() -> int:
    logging.basicConfig(level=logging.WARNING, format="%(message)s")
    try:
        targets = targets_from_env()
    except ValueError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    if not targets:
        print(
            "no notification targets: set NOTIFY_URLS (e.g. in .env)", file=sys.stderr
        )
        return 2
    notifier = Notifier(targets, retry_delay=0)
    results = asyncio.run(
        notifier.send(
            "✅ Test",
            "Notifications from clickbridge reach you here.",
            "info",
        )
    )
    if "--samples" in sys.argv[1:]:
        for event in samples():
            asyncio.run(
                notifier.send(f"{event.title} (sample)", event.message, event.level)
            )
    for target, error in results:
        print(
            f"{'ok    ' if error is None else 'FAILED'} {target.service:<9} {target.masked}"
            + (f"  ({error})" if error else "")
        )
    return 0 if all(error is None for _, error in results) else 1


if __name__ == "__main__":
    sys.exit(main())

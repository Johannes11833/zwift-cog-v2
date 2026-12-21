"""Notifications ("Apprise-lite"): Apprise-style URLs for a few services, sent with the standard library.

Configure with NOTIFY_URLS (space separated, e.g. in .env). Supported, with the
same syntax as Apprise:

    tgram://<bot_token>/<chat_id>[/<chat_id>...]   Telegram
    ntfy://<topic>                                 ntfy.sh
    ntfy://[user:pass@]<host>/<topic>              ntfy server (ntfys:// for HTTPS)
    gotify://<host>[/<path>]/<app_token>           Gotify (gotifys:// for HTTPS)
    discord://<webhook_id>/<webhook_token>         Discord webhook
    pover://<user_key>@<app_token>                 Pushover
    json://[user:pass@]<host>[/<path>]             any JSON webhook (jsons:// for HTTPS)
"""

from __future__ import annotations

import asyncio
import base64
import html
import json
import logging
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Callable

log = logging.getLogger("notify")

# Service endpoints (overridden in tests).
TELEGRAM_API = "https://api.telegram.org"
DISCORD_API = "https://discord.com/api/webhooks"
PUSHOVER_API = "https://api.pushover.net/1/messages.json"
NTFY_CLOUD = "https://ntfy.sh"

HTTP_TIMEOUT = 10
RETRY_DELAY = 5.0
LEVELS = ("info", "warning", "failure")


class NotifyError(Exception):
    """A notification could not be delivered (the message never contains secrets)."""


@dataclass(frozen=True)
class Target:
    scheme: str
    url: str = field(repr=False)  # the full URL, secrets included: never log it

    @property
    def service(self) -> str:
        return SERVICES[self.scheme][0]

    @property
    def masked(self) -> str:
        rest = self.url.split("://", 1)[1]
        return f"{self.scheme}://{rest[:4]}…"

    def send(self, title: str, message: str, level: str = "warning") -> None:
        SERVICES[self.scheme][1](self, title, message, level)


# -- parsing -----------------------------------------------------------------

def parse_targets(text: str) -> list[Target]:
    """Whitespace/newline separated URLs; lines starting with # are comments."""
    urls = [u for line in text.splitlines() if not line.strip().startswith("#") for u in line.split()]
    targets = []
    for url in urls:
        scheme = url.split("://", 1)[0].lower() if "://" in url else ""
        if scheme not in SERVICES:
            shown = f"{scheme}://…" if scheme else url[:8] + "…"
            raise ValueError(f"unsupported notification URL '{shown}'; supported: "
                             + ", ".join(f"{s}://" for s in SERVICES))
        target = Target(scheme, url)
        _parts(target)  # validate now, not on the first notification
        targets.append(target)
    return targets


def targets_from_env() -> list[Target]:
    return parse_targets(os.environ.get("NOTIFY_URLS", ""))


def _parts(target: Target) -> tuple[str, list[str]]:
    """'scheme://a/b/c?x' -> ('a', ['b', 'c']): authority and path segments, unparsed.

    Telegram tokens contain ':' and would trip urllib's port parsing, so split by hand.
    """
    rest = target.url.split("://", 1)[1].split("?", 1)[0].split("#", 1)[0]
    authority, *path = [urllib.parse.unquote(p) for p in rest.split("/")]
    path = [p for p in path if p]
    need = {"tgram": 1, "discord": 1, "gotify": 1, "gotifys": 1}.get(target.scheme, 0)
    if not authority or len(path) < need:
        raise ValueError(f"incomplete notification URL '{target.masked}' (see the README for the format)")
    return authority, path


def _split_auth(authority: str) -> tuple[str | None, str]:
    """'user:pass@host' -> ('user:pass', 'host')."""
    if "@" in authority:
        auth, host = authority.rsplit("@", 1)
        return auth, host
    return None, authority


def _auth_header(auth: str | None) -> dict[str, str]:
    if not auth:
        return {}
    if ":" not in auth:  # a bare token, e.g. ntfy access tokens (tk_...)
        return {"Authorization": f"Bearer {auth}"}
    return {"Authorization": "Basic " + base64.b64encode(auth.encode()).decode()}


# -- HTTP --------------------------------------------------------------------

def _post(url: str, body: bytes, headers: dict[str, str]) -> None:
    req = urllib.request.Request(url, data=body, headers={"User-Agent": "clickbridge", **headers}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as resp:
            resp.read(4096)
    except urllib.error.HTTPError as e:
        with e:
            detail = e.read(300).decode(errors="replace").strip()
        raise NotifyError(f"HTTP {e.code}" + (f": {detail}" if detail else "")) from None
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise NotifyError(f"cannot reach the service ({getattr(e, 'reason', e)})") from None


def _post_json(url: str, payload: dict, headers: dict[str, str] | None = None) -> None:
    _post(url, json.dumps(payload).encode(), {"Content-Type": "application/json", **(headers or {})})


# -- services ----------------------------------------------------------------
#
# Messages may mark commands with `backticks`: Telegram shows them as <code>
# (monospace, tap to copy), Discord and Gotify as Markdown code; the others,
# which have no code formatting, get the plain text.

_CODE = re.compile(r"`([^`]+)`")


def _plain(text: str) -> str:
    return _CODE.sub(r"\1", text)


def _telegram(t: Target, title: str, message: str, level: str) -> None:
    token, chats = _parts(t)
    body = _CODE.sub(r"<code>\1</code>", html.escape(message, quote=False))
    text = f"<b>{html.escape(title, quote=False)}</b>\n{body}"
    for chat in chats:
        _post_json(f"{TELEGRAM_API}/bot{token}/sendMessage",
                   {"chat_id": chat, "text": text, "parse_mode": "HTML", "disable_web_page_preview": True})


def _ntfy(t: Target, title: str, message: str, level: str) -> None:
    authority, path = _parts(t)
    auth, host = _split_auth(authority)
    if not path:  # ntfy://<topic>: the public ntfy.sh server
        base, topic = NTFY_CLOUD, host
    else:
        base, topic = f"{'https' if t.scheme == 'ntfys' else 'http'}://{host}", "/".join(path)
    # Headers are ASCII only; ntfy decodes RFC 2047 encoded words (emoji, umlauts).
    encoded_title = "=?UTF-8?B?" + base64.b64encode(title.encode()).decode() + "?="
    headers = {"Title": encoded_title,
               "Priority": {"info": "3", "warning": "4", "failure": "5"}[level], **_auth_header(auth)}
    _post(f"{base}/{urllib.parse.quote(topic)}", _plain(message).encode(), headers)


def _gotify(t: Target, title: str, message: str, level: str) -> None:
    authority, path = _parts(t)
    *base_path, token = path
    base = f"{'https' if t.scheme == 'gotifys' else 'http'}://{authority}" + "".join(f"/{p}" for p in base_path)
    _post_json(f"{base}/message?token={urllib.parse.quote(token)}",
               {"title": title, "message": message, "priority": {"info": 2, "warning": 5, "failure": 8}[level],
                "extras": {"client::display": {"contentType": "text/markdown"}}})


def _discord(t: Target, title: str, message: str, level: str) -> None:
    webhook_id, path = _parts(t)
    _post_json(f"{DISCORD_API}/{webhook_id}/{path[0]}", {"content": f"**{title}**\n{message}"})


def _pushover(t: Target, title: str, message: str, level: str) -> None:
    authority, _path = _parts(t)
    user, token = _split_auth(authority)
    if not user:
        raise NotifyError("Pushover URL needs pover://<user_key>@<app_token>")
    form = {"token": token, "user": user, "title": title, "message": _plain(message),
            "priority": "1" if level == "failure" else "0"}
    _post(PUSHOVER_API, urllib.parse.urlencode(form).encode(), {"Content-Type": "application/x-www-form-urlencoded"})


def _json(t: Target, title: str, message: str, level: str) -> None:
    authority, path = _parts(t)
    auth, host = _split_auth(authority)
    url = f"{'https' if t.scheme == 'jsons' else 'http'}://{host}" + "".join(f"/{p}" for p in path)
    # Same payload as Apprise's json:// so receivers work with either.
    _post_json(url, {"version": "1.0", "title": title, "message": _plain(message), "type": level},
               _auth_header(auth))


SERVICES: dict[str, tuple[str, Callable[[Target, str, str, str], None]]] = {
    "tgram": ("Telegram", _telegram),
    "ntfy": ("ntfy", _ntfy),
    "ntfys": ("ntfy", _ntfy),
    "gotify": ("Gotify", _gotify),
    "gotifys": ("Gotify", _gotify),
    "discord": ("Discord", _discord),
    "pover": ("Pushover", _pushover),
    "json": ("webhook", _json),
    "jsons": ("webhook", _json),
}


# -- sending -----------------------------------------------------------------

class Notifier:
    def __init__(self, targets: list[Target], retry_delay: float = RETRY_DELAY, source: str = "clickbridge"):
        self.targets = targets
        self.retry_delay = retry_delay
        # Prefixed to every title, so the messages stand out in a chat shared with other services.
        self.source = source

    @property
    def services(self) -> list[str]:
        return list(dict.fromkeys(t.service for t in self.targets))

    async def send(self, title: str, message: str, level: str = "warning") -> list[tuple[Target, str | None]]:
        """Send to every target (one retry each). Returns (target, error or None)."""
        assert level in LEVELS
        title = f"{self.source} · {title}" if self.source else title
        results = await asyncio.gather(*(self._send_one(t, title, message, level) for t in self.targets))
        return list(zip(self.targets, results))

    async def _send_one(self, target: Target, title: str, message: str, level: str) -> str | None:
        for attempt in (1, 2):
            try:
                await asyncio.to_thread(target.send, title, message, level)
            except NotifyError as e:
                if attempt == 1:
                    await asyncio.sleep(self.retry_delay)
                    continue
                log.warning("notification to %s failed: %s", target.masked, e)
                return str(e)
            log.info("notification sent to %s: %s", target.masked, title)
            return None
        return None  # unreachable


# -- events ------------------------------------------------------------------

@dataclass
class Event:
    title: str
    message: str
    level: str


class EventWatcher:
    """Turns status changes into notifications, once per problem.

    - low battery: a puck at or below ``low_battery`` %; again only after it was
      back above the threshold + 10 % (coin cell replaced)
    - Zwift sign-in expired (also at startup); again after it worked once more
    - Zwift unlock failing ``unlock_failures`` times in a row; again after a success
    """

    def __init__(self, low_battery: int = 20, unlock_failures: int = 3):
        self.low_battery = low_battery
        self.unlock_failures = unlock_failures
        self._low: set[str] = set()
        self._expired = False
        self._failing = False
        self._tasks: set[asyncio.Task] = set()

    def check(self, status: dict) -> list[Event]:
        events = []
        if self.low_battery > 0:
            for side, puck in status["pucks"].items():
                battery = puck.get("battery")
                if puck["state"] != "connected" or battery is None:
                    continue
                name = f"{side.capitalize()} puck"
                if battery <= self.low_battery and side not in self._low:
                    self._low.add(side)
                    events.append(Event(f"🔋 {name} battery low",
                                        f"{name} at {battery} %. Replace its coin cell before the next ride.", "warning"))
                elif battery >= self.low_battery + 10:
                    self._low.discard(side)

        zwift = status["zwift"]
        if zwift["state"] == "expired":
            if not self._expired:
                self._expired = True
                events.append(Event(
                    "🔑 Zwift sign-in expired",
                    "The left puck is kept working by restarting it. To unlock it again, "
                    "sign in and restart the bridge:\n"
                    "`docker compose run --rm clickbridge python -m clickbridge.zwift_login`",
                    "failure"))
        else:
            self._expired = False

        failures = zwift.get("failures", 0)
        if failures >= self.unlock_failures and zwift["state"] != "expired" and not self._failing:
            self._failing = True
            error = (zwift.get("last_error") or {}).get("message", "unknown error")
            events.append(Event("🔒 Zwift unlock failing",
                                f"The last {failures} unlock attempts failed ({error}). "
                                "The left puck is kept working by restarting it.", "warning"))
        elif failures == 0:
            self._failing = False
        return events

    async def run(self, status: Callable[[], dict], notifier: Notifier, interval: float = 5.0) -> None:
        while True:
            try:
                for event in self.check(status()):
                    task = asyncio.create_task(notifier.send(event.title, event.message, event.level))
                    self._tasks.add(task)
                    task.add_done_callback(self._tasks.discard)
            except Exception:  # noqa: BLE001 - notifications must never take the bridge down
                log.exception("notification check failed")
            await asyncio.sleep(interval)

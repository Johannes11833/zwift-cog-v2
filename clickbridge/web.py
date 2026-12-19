"""Status page: live puck/app status and the bridge's log, served over plain HTTP.

Read-only and dependency-free (asyncio streams). The page gets its updates via
Server-Sent Events on /events: a "status" event whenever the state changes and
a "log" event per log line, after replaying the most recent lines.
"""

from __future__ import annotations

import asyncio
import collections
import json
import logging
import threading
import time
from importlib import resources
from typing import Callable

log = logging.getLogger("web")

LOG_HISTORY = 500
STATUS_INTERVAL = 0.5  # how often the status is checked for changes
SSE_PING = 15.0
# path -> (file in static/, content type)
STATIC = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/logo.svg": ("logo.svg", "image/svg+xml"),
    "/apple-touch-icon.png": ("apple-touch-icon.png", "image/png"),
    # Installable web app (PWA)
    "/manifest.webmanifest": ("manifest.webmanifest", "application/manifest+json"),
    "/sw.js": ("sw.js", "text/javascript"),
    "/icon-192.png": ("icon-192.png", "image/png"),
    "/icon-512.png": ("icon-512.png", "image/png"),
    "/icon-maskable-512.png": ("icon-maskable-512.png", "image/png"),
}


class LogBuffer(logging.Handler):
    """Keeps the most recent log records and hands new ones to subscribers."""

    def __init__(self, history: int = LOG_HISTORY):
        super().__init__()
        self.records: collections.deque[dict] = collections.deque(maxlen=history)
        self._subscribers: set[asyncio.Queue] = set()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._loop_thread: int | None = None

    def bind(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop, self._loop_thread = loop, threading.get_ident()

    def emit(self, record: logging.LogRecord) -> None:
        try:
            entry = {
                "time": time.strftime("%H:%M:%S", time.localtime(record.created)),
                "level": record.levelname,
                "logger": record.name,
                "message": record.getMessage(),
            }
        except Exception:  # noqa: BLE001 - a broken log call must not break logging
            self.handleError(record)
            return
        if self._loop is None or threading.get_ident() == self._loop_thread:
            self._publish(entry)
        elif not self._loop.is_closed():
            self._loop.call_soon_threadsafe(self._publish, entry)

    def _publish(self, entry: dict) -> None:
        self.records.append(entry)
        for queue in self._subscribers:
            if queue.full():  # a stalled browser; it gets the newest lines only
                queue.get_nowait()
            queue.put_nowait(entry)

    def subscribe(self) -> tuple[list[dict], asyncio.Queue]:
        queue: asyncio.Queue = asyncio.Queue(maxsize=LOG_HISTORY)
        self._subscribers.add(queue)
        return list(self.records), queue

    def unsubscribe(self, queue: asyncio.Queue) -> None:
        self._subscribers.discard(queue)


class WebServer:
    def __init__(self, status: Callable[[], dict], logs: LogBuffer, host: str = "0.0.0.0", port: int = 8080,
                 lan_ip: str | None = None):
        self.status = status
        self.logs = logs
        self.host = host
        self.port = port
        self.lan_ip = lan_ip  # shown in the log instead of a wildcard address
        self._server: asyncio.Server | None = None
        self._streams: set[asyncio.Task] = set()

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._handle, host=self.host, port=self.port)
        shown = self.lan_ip if self.host in ("0.0.0.0", "::", "") and self.lan_ip else self.host
        log.info("status page on http://%s:%d", shown, self.port)

    async def stop(self) -> None:
        if self._server:
            self._server.close()
        for task in list(self._streams):
            task.cancel()

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            request = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=10)
            method, path, *_ = request.split(b"\r\n", 1)[0].decode("latin-1").split(" ")
            path = path.split("?", 1)[0]
            if method != "GET":
                await self._respond(writer, 405, "text/plain", b"method not allowed")
            elif path in STATIC:
                name, ctype = STATIC[path]
                await self._respond(writer, 200, ctype, resources.files(__package__).joinpath("static", name).read_bytes())
            elif path == "/api/status":
                await self._respond(writer, 200, "application/json", json.dumps(self.status()).encode())
            elif path == "/events":
                task = asyncio.current_task()
                assert task is not None
                self._streams.add(task)
                try:
                    await self._stream(writer)
                finally:
                    self._streams.discard(task)
            else:
                await self._respond(writer, 404, "text/plain", b"not found")
        except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, asyncio.TimeoutError,
                ConnectionError, ValueError):
            pass
        finally:
            writer.close()

    @staticmethod
    async def _respond(writer: asyncio.StreamWriter, code: int, ctype: str, body: bytes) -> None:
        reason = {200: "OK", 404: "Not Found", 405: "Method Not Allowed"}[code]
        writer.write(
            f"HTTP/1.1 {code} {reason}\r\nContent-Type: {ctype}\r\nContent-Length: {len(body)}\r\n"
            "Cache-Control: no-store\r\nConnection: close\r\n\r\n".encode() + body
        )
        await writer.drain()

    async def _stream(self, writer: asyncio.StreamWriter) -> None:
        # X-Accel-Buffering: nginx (e.g. Nginx Proxy Manager) would otherwise buffer the stream.
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n"
                     b"Cache-Control: no-store\r\nX-Accel-Buffering: no\r\nConnection: close\r\n\r\n")
        history, queue = self.logs.subscribe()
        try:
            last_status = json.dumps(self.status())
            self._event(writer, "status", last_status)
            for entry in history:
                self._event(writer, "log", json.dumps(entry))
            await writer.drain()
            last_write = time.monotonic()
            while True:
                try:
                    entry = await asyncio.wait_for(queue.get(), timeout=STATUS_INTERVAL)
                    self._event(writer, "log", json.dumps(entry))
                    while not queue.empty():
                        self._event(writer, "log", json.dumps(queue.get_nowait()))
                    last_write = time.monotonic()
                except asyncio.TimeoutError:
                    pass
                status = json.dumps(self.status())
                if status != last_status:
                    last_status = status
                    self._event(writer, "status", status)
                    last_write = time.monotonic()
                elif time.monotonic() - last_write > SSE_PING:
                    writer.write(b": ping\n\n")  # notices closed tabs; keeps proxies from timing out
                    last_write = time.monotonic()
                await writer.drain()
        finally:
            self.logs.unsubscribe(queue)

    @staticmethod
    def _event(writer: asyncio.StreamWriter, name: str, data: str) -> None:
        writer.write(f"event: {name}\ndata: {data}\n\n".encode())

"""Unlock the left Click v2 puck through Zwift's own d-lock service.

The left puck only reports buttons while it holds a time-limited unlock signed
by Zwift's servers. Right after connecting it sends a challenge
(``ff 03 00 <payload>``). The Zwift game forwards that payload to its d-lock
service and writes the signed answer back as ``ff 04 00 <reply>``. This module
does the same with the rider's own Zwift account: a one-time sign-in
(``python -m clickbridge.zwift_login``) stores a refresh token, never the
password, and every challenge is signed with a fresh access token.

This uses Zwift's unofficial API, the way the Zwift game does (as documented by
github.com/thomaschampagne/zwiftboard, MIT). It can change at any time; when it
fails, the bridge falls back to restarting the left puck.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass
from pathlib import Path

log = logging.getLogger("unlock")

TOKEN_URL = "https://secure.zwift.com/auth/realms/zwift/protocol/openid-connect/token"
DLOCK_URL = "https://us-or-rly101.zwift.com/api/d-lock-service/device/authenticate"
# The public OpenID client the Zwift game signs in with.
CLIENT_ID = "Zwift Game Client"
# Renew the access token this long before it expires.
REFRESH_LEEWAY = 60.0
HTTP_TIMEOUT = 15.0
# Only these OpenID errors mean the sign-in is gone for good; anything else
# (proxy errors, 5xx, no network) is temporary and keeps the stored session.
AUTH_ERRORS = {"invalid_grant", "invalid_client", "unauthorized_client"}

DEFAULT_TOKEN_FILE = "zwift-token.json"


def token_file_from_env() -> Path:
    return Path(os.environ.get("ZWIFT_TOKEN_FILE") or DEFAULT_TOKEN_FILE)


class UnlockError(Exception):
    """The challenge could not be signed (network, server, missing sign-in)."""


class SignInRejected(UnlockError):
    """Zwift rejected the credentials or the stored session: sign in again."""


@dataclass
class Tokens:
    access_token: str = ""
    refresh_token: str = ""
    expires_at: float = 0.0  # unix time
    # Zwift refused the refresh token: the session is dead until the next sign-in.
    # Stored, so a restart reports it instead of trying again.
    rejected: bool = False


class ZwiftUnlock:
    """Holds the Zwift session and answers unlock challenges."""

    def __init__(self, token_file: Path, token_url: str = TOKEN_URL, dlock_url: str = DLOCK_URL):
        self.token_file = Path(token_file)
        self.token_url = token_url
        self.dlock_url = dlock_url
        self._tokens = Tokens()
        self._lock = asyncio.Lock()

    # -- session storage -------------------------------------------------

    def load(self) -> bool:
        """Load the stored session. Returns False if there is none (see ``rejected``)."""
        try:
            data = json.loads(self.token_file.read_text())
        except FileNotFoundError:
            return False
        except (OSError, ValueError) as e:
            log.warning("Zwift sign-in file %s is unreadable (%s); sign in again", self.token_file, e)
            return False
        self._tokens = Tokens(**{k: data.get(k, v) for k, v in asdict(Tokens()).items()})
        return bool(self._tokens.refresh_token)

    @property
    def ready(self) -> bool:
        return bool(self._tokens.refresh_token) and not self._tokens.rejected

    @property
    def rejected(self) -> bool:
        """Zwift refused the stored session; run zwift_login again."""
        return self._tokens.rejected

    def _save(self) -> None:
        """Write the session atomically, readable by the owner only."""
        try:
            self.token_file.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=self.token_file.parent, prefix=f".{self.token_file.name}.")
            try:
                os.fchmod(fd, 0o600)
                with os.fdopen(fd, "w") as f:
                    json.dump(asdict(self._tokens), f, indent=2)
                os.replace(tmp, self.token_file)
            except BaseException:
                Path(tmp).unlink(missing_ok=True)
                raise
        except OSError as e:
            # The session still works for this run; only a restart would lose it.
            log.warning("could not save the Zwift session to %s (%s); it will be lost on restart",
                        self.token_file, e)

    # -- OpenID ----------------------------------------------------------

    async def login(self, email: str, password: str) -> None:
        """Sign in once. The password is only sent to Zwift, never stored or logged."""
        await self._token_request({"grant_type": "password", "client_id": CLIENT_ID,
                                   "username": email, "password": password})

    async def _refresh(self) -> None:
        log.debug("refreshing the Zwift session")
        try:
            await self._token_request({"grant_type": "refresh_token", "client_id": CLIENT_ID,
                                       "refresh_token": self._tokens.refresh_token})
        except SignInRejected:
            self._tokens.rejected = True
            self._save()
            raise

    async def _token_request(self, form: dict[str, str]) -> None:
        status, body = await asyncio.to_thread(
            _http_post, self.token_url, urllib.parse.urlencode(form).encode(),
            {"Content-Type": "application/x-www-form-urlencoded"},
        )
        try:
            reply = json.loads(body) if body else {}
        except ValueError:
            reply = {}
        if status != 200:
            code = reply.get("error", "") if isinstance(reply, dict) else ""
            if code in AUTH_ERRORS:
                raise SignInRejected(f"Zwift rejected the sign-in ({code})")
            raise UnlockError(f"Zwift sign-in failed: HTTP {status}" + (f" ({code})" if code else ""))
        if not reply.get("access_token"):
            raise UnlockError("Zwift sign-in returned no access token")
        refresh = reply.get("refresh_token") or self._tokens.refresh_token
        if not refresh:
            raise UnlockError("Zwift sign-in returned no refresh token")
        self._tokens = Tokens(reply["access_token"], refresh, time.time() + float(reply.get("expires_in", 0)))
        self._save()

    # -- d-lock ----------------------------------------------------------

    async def solve(self, challenge: bytes) -> bytes:
        """Return Zwift's signed answer to a puck's unlock challenge payload."""
        async with self._lock:  # one refresh at a time; tokens rotate on refresh
            if not self._tokens.refresh_token:
                raise UnlockError("not signed in to Zwift")
            if self._tokens.rejected:
                raise SignInRejected("the Zwift sign-in was rejected; sign in again")
            if time.time() + REFRESH_LEEWAY >= self._tokens.expires_at:
                await self._refresh()
            status, body = await self._authenticate(challenge)
            if status == 401:  # session rotated under us: refresh once and retry
                await self._refresh()
                status, body = await self._authenticate(challenge)
        if status != 200:
            raise UnlockError(f"Zwift unlock service: HTTP {status}")
        if not body:
            raise UnlockError("Zwift unlock service returned an empty answer")
        return body

    async def _authenticate(self, challenge: bytes) -> tuple[int, bytes]:
        return await asyncio.to_thread(
            _http_post, self.dlock_url, challenge,
            {"Authorization": f"Bearer {self._tokens.access_token}",
             "Content-Type": "application/x-protobuf-lite",
             "Accept": "application/x-protobuf-lite"},
        )


def _http_post(url: str, body: bytes, headers: dict[str, str]) -> tuple[int, bytes]:
    """POST and return (status, body). HTTP errors are returned, network errors raised."""
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as resp:
            return resp.status, resp.read(1 << 20)
    except urllib.error.HTTPError as e:
        with e:
            return e.code, e.read(1 << 20)
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise UnlockError(f"cannot reach Zwift ({getattr(e, 'reason', e)})") from e

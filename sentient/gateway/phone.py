"""The interface on the user's own phone, through a private-network proxy on this computer (``tailscale serve``).

The proxy connects from this computer, so without this a request from the network would look like a local one. With
``gateway.phone_login`` set, a proxied request passes only for that account, only to the interface's own routes, and
only with a token a phone got for a one-time code. The engine's own token is never accepted that way. A phone's token
is stored as a hash and ends with ``sentient phone --forget``.

The code is shown by ``sentient phone`` on this computer. Away from it the sign-in page asks for one, and it goes only
over a way that was proven before (gateway/trusted.py), never into the answer.
"""

from __future__ import annotations

import hashlib
import json
import posixpath
import secrets as pysecrets
import time
from pathlib import Path
from urllib.parse import parse_qsl, urlencode

from sentient import paths

CODE_SECONDS, CODE_TRIES, MAX_PHONES = 600, 5, 5
ASKS = 3  # codes the sign-in page may ask for in ``CODE_SECONDS``
OPEN = {("GET", "/api/health"), ("POST", "/api/phone/claim"), ("POST", "/api/phone/ask")}
# for programs on this computer, or proven by being on it
SHUT = ("/v1", "/hooks", "/node", "/ws/node", "/docs", "/redoc", "/openapi.json", "/api/nodes/upload", "/api/mcp", "/api/phone")


def file() -> Path:
    return paths.home() / "phones.json"


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class Phones:
    def __init__(self) -> None:
        self._code, self._until, self._tries = "", 0.0, 0
        self._seen: tuple[int, frozenset[str]] = (0, frozenset())
        self._asked: list[float] = []

    def new_code(self) -> str:
        self._code, self._until, self._tries = f"{pysecrets.randbelow(10**8):08d}", time.monotonic() + CODE_SECONDS, CODE_TRIES
        return self._code

    def asked(self) -> int | None:
        """How often the sign-in page asked lately, before this time. None: too often."""
        now = time.monotonic()
        self._asked = [t for t in self._asked if now - t < CODE_SECONDS]
        if len(self._asked) >= ASKS:
            return None
        self._asked.append(now)
        return len(self._asked) - 1

    def claim(self, code: str) -> str | None:
        """A token for the right code, once."""
        if not self._code or self._tries <= 0 or time.monotonic() > self._until:
            return None
        self._tries -= 1
        if not pysecrets.compare_digest(code.strip().encode(), self._code.encode()):
            return None
        self._code = ""
        token = pysecrets.token_urlsafe(32)
        self._write([*self._read(), _hash(token)][-MAX_PHONES:])
        return token

    def forget(self) -> int:
        known = self._read()
        file().unlink(missing_ok=True)
        return len(known)

    def knows(self, token: str) -> bool:
        return bool(token) and _hash(token) in self._known()

    def _known(self) -> frozenset[str]:
        try:
            stamp = file().stat().st_mtime_ns
        except FileNotFoundError:
            return frozenset()
        if stamp != self._seen[0]:
            self._seen = (stamp, frozenset(self._read()))
        return self._seen[1]

    def _read(self) -> list[str]:
        try:
            return list(json.loads(file().read_text(encoding="utf-8")))
        except FileNotFoundError:
            return []

    def _write(self, hashes: list[str]) -> None:
        file().touch(mode=0o600)
        file().write_text(json.dumps(hashes), encoding="utf-8")


def _shut(path: str) -> bool:
    return "//" in path or path not in (posixpath.normpath(path), "/") or any(path == p or path.startswith(p + "/") for p in SHUT)


class PhoneDoor:
    """ASGI middleware. Requests that came through no proxy pass untouched."""

    def __init__(self, app, phones: Phones, login, token) -> None:
        self.app, self.phones, self.login, self.token = app, phones, login, token

    async def __call__(self, scope, receive, send) -> None:
        login = self.login() if scope["type"] in ("http", "websocket") else ""
        headers = dict(scope.get("headers") or [])
        if not login or not (b"x-forwarded-for" in headers or b"tailscale-user-login" in headers):
            await self.app(scope, receive, send)
            return
        path, method = scope["path"], scope.get("method", "WS")
        if headers.get(b"tailscale-user-login", b"").decode("latin-1").lower() != login.lower():
            await self._refuse(scope, receive, send, 403)
            return
        if (method, path) in OPEN:
            await self.app(scope, receive, send)
            return
        if _shut(path):
            await self._refuse(scope, receive, send, 403)
            return
        if scope["type"] == "http" and not path.startswith("/api/") and method in ("GET", "HEAD"):
            await self.app(scope, receive, send)  # the interface's files, nothing of the user's
            return
        query = parse_qsl(scope.get("query_string", b"").decode("latin-1"), keep_blank_values=True)
        given = headers.get(b"authorization", b"").decode("latin-1").removeprefix("Bearer ").strip() or dict(query).get("token", "")
        if not self.phones.knows(given):
            await self._refuse(scope, receive, send, 401)
            return
        # behind the door it is one of the user's own windows: the routes see the engine's token
        kept = [(k, v) for k, v in scope["headers"] if k != b"authorization"]
        scope = scope | {
            "headers": [*kept, (b"authorization", f"Bearer {self.token()}".encode())],
            "query_string": urlencode([(k, v) for k, v in query if k != "token"]).encode(),
        }
        if scope["type"] == "http":
            await self.app(scope, receive, send)
            return
        closed = False

        async def guarded(message) -> None:
            nonlocal closed
            if closed:
                return
            if message["type"] == "websocket.send" and not self.phones.knows(given):
                closed, message = True, {"type": "websocket.close", "code": 4401}
            await send(message)

        async def heard():
            message = await receive()
            if message["type"] == "websocket.receive" and not self.phones.knows(given):
                await guarded({"type": "websocket.send"})
                return {"type": "websocket.disconnect", "code": 4401}
            return message

        await self.app(scope, heard, guarded)

    @staticmethod
    async def _refuse(scope, receive, send, status: int) -> None:
        if scope["type"] == "websocket":
            await receive()
            await send({"type": "websocket.close", "code": 4400 + status % 100})
            return
        body = json.dumps({"detail": "This phone isn't connected." if status == 401 else "Not open from here."}).encode()
        await send({"type": "http.response.start", "status": status, "headers": [(b"content-type", b"application/json")]})
        await send({"type": "http.response.body", "body": body})

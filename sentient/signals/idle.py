"""Whether somebody uses this computer, as its desktop says it.

Wayland desktops (KDE, Sway, Hyprland and others) tell a program when there was no input for a while and when somebody
is back (``ext_idle_notifier_v1``). That is all they tell: no key, no pointer, no window. Playing a film or holding a
call counts as use, because those keep the desktop from idling. Without a desktop, or when it stops answering, nobody
knows, and ``away`` is False."""

from __future__ import annotations

import asyncio
import logging
import os
import struct
import time
from collections.abc import AsyncIterator
from contextlib import suppress
from pathlib import Path

log = logging.getLogger(__name__)

DISPLAY, REGISTRY, READY, SEAT, NOTIFIER, NOTE = range(1, 7)  # the names this side gives the desktop's objects
ANSWERS_WITHIN, AGAIN_AFTER = 5, 60
LARGEST = 1 << 16


def _message(target: int, what: int, *parts: int | str) -> bytes:
    body = b""
    for p in parts:
        if isinstance(p, int):
            body += struct.pack("=I", p)
        else:
            text = p.encode() + b"\0"
            body += struct.pack("=I", len(text)) + text + b"\0" * (-len(text) % 4)
    return struct.pack("=IHH", target, what, 8 + len(body)) + body


async def _events(reader: asyncio.StreamReader) -> AsyncIterator[tuple[int, int, bytes]]:
    while True:
        target, what, size = struct.unpack("=IHH", await reader.readexactly(8))
        yield target, what, await reader.readexactly(max(0, size - 8))


def _sockets() -> list[Path]:
    """The desktops of this user. The service may have started before any of them, so its own environment says nothing."""
    folder = Path(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}")
    named = os.environ.get("WAYLAND_DISPLAY")
    return [folder / named] if named else sorted(p for p in folder.glob("wayland-*") if p.is_socket())


def plugged_in(supplies: Path = Path("/sys/class/power_supply")) -> bool:
    """False only when the computer says that it runs on its battery."""
    for s in supplies.glob("*"):
        with suppress(OSError):
            if (s / "type").read_text().strip() == "Mains":
                return (s / "online").read_text().strip() != "0"
    return True


class Idle:
    def __init__(self, minutes: int):
        self.minutes = minutes
        self.known, self.away = False, False
        self.changed = time.time()

    def _say(self, known: bool, away: bool) -> None:
        if (known, away) != (self.known, self.away):
            self.known, self.away, self.changed = known, away, time.time()

    async def listen(self) -> None:
        """Runs for as long as Sentient does."""
        while True:
            for socket in _sockets():
                try:
                    await self._desktop(socket)
                except (OSError, EOFError, TimeoutError, struct.error, LookupError) as exc:
                    log.info("the desktop doesn't say whether somebody is there: %s", type(exc).__name__)
                finally:
                    self._say(False, False)
            await asyncio.sleep(AGAIN_AFTER)

    async def _desktop(self, socket: Path) -> None:
        reader, writer = await asyncio.open_unix_connection(str(socket), limit=LARGEST)
        try:
            writer.write(_message(DISPLAY, 1, REGISTRY) + _message(DISPLAY, 0, READY))
            offered: dict[str, int] = {}
            events = _events(reader)
            async with asyncio.timeout(ANSWERS_WITHIN):
                async for target, what, body in events:
                    if target == REGISTRY and what == 0:
                        name, size = struct.unpack("=II", body[:8])
                        offered.setdefault(body[8:7 + size].decode(), name)
                    elif target == READY:
                        break
            for kind, mine in (("wl_seat", SEAT), ("ext_idle_notifier_v1", NOTIFIER)):
                writer.write(_message(REGISTRY, 0, offered[kind], kind, 1, mine))
            writer.write(_message(NOTIFIER, 1, NOTE, self.minutes * 60_000, SEAT))
            await writer.drain()
            self._say(True, False)
            async for target, what, _ in events:
                if target == NOTE:
                    self._say(True, what == 0)
                elif target == DISPLAY and what == 0:
                    raise LookupError("the desktop refused")
        finally:
            writer.close()

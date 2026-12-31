"""Ways to hand the user a sign-in code that were proven before: the phone paired in KDE Connect, then their ntfy topic.

A phone that lost its sign-in proves two things without anybody at the computer: the account of the private network, and
that it (or the phone beside it) holds one of these ways. Where none is left there is nothing to build on, and the code
has to be read at the computer.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from sentient.signals.texts import say

log = logging.getLogger(__name__)

KDE = "org.kde.kdeconnect"
WAIT_S = 10


async def _paired_phone(app: Any, code: str) -> bool:
    """Onto the clipboard of the phone the settings name. False: not named, not paired or out of reach."""
    device = app.config.handset.device
    if not device:
        return False
    from jeepney import DBusAddress, new_method_call  # Linux only
    from jeepney.io.asyncio import open_dbus_router

    path = f"/modules/kdeconnect/devices/{device}"

    async with open_dbus_router() as router:
        async def ask(where: str, interface: str, member: str, *args: str) -> tuple | None:
            call = new_method_call(DBusAddress(where, KDE, interface), member, "s" * len(args) or None, args)
            reply = await router.send_and_get_reply(call)
            return reply.body if reply.header.message_type.name == "method_return" else None

        if await ask(path, f"{KDE}.device", "isPaired") != (True,):
            return False
        here = await ask(path, "org.freedesktop.DBus.Properties", "Get", f"{KDE}.device", "isReachable")
        if not here or here[0][1] is not True or await ask(f"{path}/share", f"{KDE}.device.share", "shareText", code) is None:
            return False
        # the code itself stays off the lock screen
        await ask(f"{path}/ping", f"{KDE}.device.ping", "sendPing", say(app.config.assistant.language, "code_copied"))
    return True


async def _ntfy(app: Any, code: str) -> bool:
    return await tell(app, "code_is", code=code)


async def tell(app: Any, kind: str, **fields: Any) -> bool:
    """A plain notice over ntfy. False: not set up."""
    cfg = app.config.ntfy
    if not (cfg.enabled and cfg.topic):
        return False
    await app.ntfy._publish({"topic": cfg.topic, "title": app.config.assistant.name, "priority": 4,
                             "message": say(app.config.assistant.language, kind, **fields)})
    return True


WAYS: list[tuple[str, Callable[[Any, str], Awaitable[bool]]]] = [("kdeconnect", _paired_phone), ("ntfy", _ntfy)]


async def hand_over(app: Any, code: str, first: int = 0) -> str | None:
    """Send ``code`` the first way that works, beginning with the ``first``. Its name, or None."""
    for name, send in (WAYS[(first + i) % len(WAYS)] for i in range(len(WAYS))):
        try:
            async with asyncio.timeout(WAIT_S):
                if await send(app, code):
                    return name
        except Exception as exc:  # the next way may still work; the reason never carries the code
            log.warning("a sign-in code could not go over %s: %s", name, type(exc).__name__)
    return None

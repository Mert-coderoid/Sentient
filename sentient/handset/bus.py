"""The phone's notifications and calls, as KDE Connect passes them on over the session bus. Read only: it never answers,
dismisses or presses anything.

What KDE Connect 26.12 really does, from its source:
- An app is known by its package, which Android puts into the notification's id. The words are asked for only when the
  package is on the user's list, so those of a bank or a password manager never come here.
- A changed notification keeps its object, and only the object's own ``ready`` tells so: ``notificationUpdated`` is declared,
  but nothing sends it. Messengers change one notification per conversation, so most messages arrive that way.
- When phone and computer find each other again, the phone sends every notification still showing. What was cleared in
  between is gone.
- A call the user makes, and one they answer, reaches the computer but isn't announced on the bus."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator

from jeepney import DBusAddress, MatchRule, message_bus, new_method_call
from jeepney.io.asyncio import DBusRouter, Proxy

from sentient.handset.events import Call, Gone, NoPhone, Reach, Shared, Showing

BUS = "org.kde.kdeconnect"
ROOT = "/modules/kdeconnect/devices/"
DEVICE, NOTES, CALLS, SHARE = f"{BUS}.device", f"{BUS}.device.notifications", f"{BUS}.device.telephony", f"{BUS}.device.share"
NOTE = f"{NOTES}.notification"
LOOK_EVERY_S = 60


def package(key: str) -> str:
    """Android's key is ``user|package|id|tag|uid``."""
    parts = key.split("|")
    return parts[1] if len(parts) >= 5 else ""


class Phone:
    def __init__(self, router: DBusRouter, device: str, apps: list[str]):
        self.router, self.path, self.apps = router, ROOT + device, frozenset(apps)
        self._keys: dict[str, str] = {}  # KDE Connect's number of a notification -> Android's key

    @staticmethod
    async def only_one(router: DBusRouter) -> str:
        ask = new_method_call(DBusAddress("/modules/kdeconnect", BUS, f"{BUS}.daemon"), "devices", "bb", (False, True))
        reply = await router.send_and_get_reply(ask)
        found = reply.body[0] if reply.header.message_type.name == "method_return" else []
        if len(found) != 1:
            raise NoPhone("KDE Connect knows no phone." if not found else "KDE Connect knows several devices, so the settings must name the phone.")
        return found[0]

    async def _get(self, path: str, interface: str, name: str) -> object:
        ask = new_method_call(DBusAddress(path, BUS, "org.freedesktop.DBus.Properties"), "Get", "ss", (interface, name))
        reply = await self.router.send_and_get_reply(ask)
        return reply.body[0][1] if reply.header.message_type.name == "method_return" else None

    async def _here(self) -> Reach:
        return Reach(await self._get(self.path, DEVICE, "isReachable") is True)

    async def _showing(self, number: str) -> Showing | None:
        path = f"{self.path}/notifications/{number}"
        key = str(await self._get(path, NOTE, "internalId") or "")
        app = package(key)
        if app not in self.apps:
            return None
        self._keys[number] = key
        title, text, app_name = [str(await self._get(path, NOTE, name) or "") for name in ("title", "text", "appName")]
        chat, group = [await self._get(path, NOTE, name) is True for name in ("isConversation", "isGroupConversation")]
        return Showing(key, app, title, text, app_name, chat, group)

    async def listen(self) -> AsyncIterator[Showing | Gone | Call | Reach | Shared]:
        """What shows now, then everything that happens. Ends with an error when the bus or KDE Connect goes away."""
        queue: asyncio.Queue = asyncio.Queue(2000)
        owner = MatchRule(type="signal", interface="org.freedesktop.DBus", member="NameOwnerChanged")
        owner.add_arg_condition(0, BUS)
        rules = [owner, *(MatchRule(type="signal", interface=i, path_namespace=self.path) for i in (DEVICE, NOTES, NOTE, CALLS, SHARE))]
        filters = [self.router.filter(rule, queue=queue) for rule in rules]
        for rule, box in zip(rules, filters, strict=True):
            await Proxy(message_bus, self.router).AddMatch(rule)
            box.__enter__()
        try:
            yield await self._here()
            ask = new_method_call(DBusAddress(f"{self.path}/notifications", BUS, NOTES), "activeNotifications")
            reply = await self.router.send_and_get_reply(ask)
            for number in reply.body[0] if reply.header.message_type.name == "method_return" else []:
                if note := await self._showing(number):
                    yield note
            while True:
                try:
                    message = await asyncio.wait_for(queue.get(), LOOK_EVERY_S)
                except TimeoutError:
                    yield await self._here()  # fails when the connection is lost, which a silent queue can't tell
                    continue
                head = {k.name: v for k, v in message.header.fields.items()}
                member, body = head["member"], message.body
                if member == "NameOwnerChanged":
                    if not body[2]:
                        raise NoPhone("KDE Connect stopped.")
                elif member == "reachableChanged":
                    yield Reach(bool(body[0]))
                elif member == "notificationPosted" or (member == "ready" and head["interface"] == NOTE):
                    if note := await self._showing(body[0] if member == "notificationPosted" else head["path"].rsplit("/", 1)[1]):
                        yield note
                elif member == "notificationRemoved":
                    if key := self._keys.pop(body[0], ""):
                        yield Gone(key)
                elif member == "callReceived" and body[0] in ("callReceived", "missedCall"):
                    yield Call("missed" if body[0] == "missedCall" else "ringing", body[1], body[2])
                elif member == "shareReceived" and body:
                    yield Shared(str(body[0]))
        finally:
            for box in filters:
                box.__exit__(None, None, None)

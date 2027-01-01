"""The phone's notifications and calls, as KDE Connect passes them on over the session bus. Read only: it never answers,
dismisses or presses anything.

What KDE Connect 26.12 really does, from its source:
- An app is known by its package, which Android puts into the notification's id. The words are asked for only when the
  package is on the user's list, so those of a bank or a password manager never come here.
- A changed notification keeps its object, and only the object's own ``ready`` tells so: ``notificationUpdated`` is declared,
  but nothing sends it. Messengers change one notification per conversation, so most messages arrive that way.
- When phone and computer find each other again, the phone sends every notification still showing. What was cleared in
  between is gone.
- A call the user makes, and one they answer, reaches the computer but isn't announced on the bus. Versions after 26.12 do
  (change 9d6b7da9): ``talking`` and ``callEnded``.
- Short messages have a door of their own: the phone hands out whole conversations from its store, with the user's own and
  with what came while it was away. Chats of Google's RCS and of messengers aren't in that store."""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator

from jeepney import DBusAddress, MatchRule, message_bus, new_method_call
from jeepney.io.asyncio import DBusRouter, Proxy

from sentient.handset.events import Call, Gone, NoPhone, Other, Reach, Shared, Showing, Sms

BUS = "org.kde.kdeconnect"
ROOT = "/modules/kdeconnect/devices/"
DEVICE, NOTES, CALLS, SHARE = f"{BUS}.device", f"{BUS}.device.notifications", f"{BUS}.device.telephony", f"{BUS}.device.share"
NOTE, TEXTS, SMS = f"{NOTES}.notification", f"{DEVICE}.conversations", f"{DEVICE}.sms"
LOOK_EVERY_S = 60
TEXTS_EACH = 200  # messages of one conversation that are asked for
CALL_EVENTS = {"callReceived": "ringing", "missedCall": "missed", "talking": "talking", "callEnded": "ended"}


def package(key: str) -> str:
    """Android's key is ``user|package|id|tag|uid``."""
    parts = key.split("|")
    return parts[1] if len(parts) >= 5 else ""


class Phone:
    def __init__(self, router: DBusRouter, device: str, apps: list[str], texts_days: int = 0):
        self.router, self.path, self.apps, self.texts_days = router, ROOT + device, frozenset(apps), texts_days
        self._keys: dict[str, str] = {}  # KDE Connect's number of a notification -> Android's key
        self._asked: set[int] = set()    # conversations whose newest messages are on their way from the phone
        self._newest: dict[int, int] = {}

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

    async def _do(self, path: str, interface: str, name: str, signature: str = "", body: tuple = ()) -> None:
        await self.router.send_and_get_reply(new_method_call(DBusAddress(path, BUS, interface), name, signature, body))

    async def _ask_texts(self) -> None:
        """The newest message of each conversation. ``_text`` goes on with those that have something new."""
        if self.texts_days:
            await self._do(self.path, TEXTS, "requestAllConversationThreads")
            ask = new_method_call(DBusAddress(self.path, BUS, TEXTS), "activeConversations")
            reply = await self.router.send_and_get_reply(ask)
            for _, one in reply.body[0] if reply.header.message_type.name == "method_return" else []:
                await self._text(one)

    async def _text(self, one: tuple) -> Sms | None:
        """One message as KDE Connect gives it: event, text, addresses, date, type, read, thread, id, SIM, files."""
        _, text, addresses, date, kind, _, thread, number = one[:8]
        if date / 1000 < time.time() - self.texts_days * 86400 or len(addresses) != 1 or kind not in (1, 2):
            return None  # old, a group, or a draft
        if thread not in self._newest or date > self._newest[thread]:
            self._newest[thread] = date
            self._asked.add(thread)
            # KDE Connect only ever adds older ones to what it holds, so a gap left by a time out of reach is asked for here
            await self._do(f"{self.path}/sms", SMS, "requestConversation", "xxx", (thread, -1, TEXTS_EACH))
        return Sms(thread, number, str(addresses[0][0]), text, date / 1000, kind == 2)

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

    async def listen(self) -> AsyncIterator[Showing | Gone | Call | Reach | Shared | Sms | Other]:
        """What shows now, then everything that happens. Ends with an error when the bus or KDE Connect goes away."""
        queue: asyncio.Queue = asyncio.Queue(10_000)
        owner = MatchRule(type="signal", interface="org.freedesktop.DBus", member="NameOwnerChanged")
        owner.add_arg_condition(0, BUS)
        rules = [owner, *(MatchRule(type="signal", interface=i, path_namespace=self.path) for i in (DEVICE, NOTES, NOTE, CALLS, SHARE, *([TEXTS] if self.texts_days else [])))]
        filters = [self.router.filter(rule, queue=queue) for rule in rules]
        for rule, box in zip(rules, filters, strict=True):
            await Proxy(message_bus, self.router).AddMatch(rule)
            box.__enter__()
        try:
            yield await self._here()
            ask = new_method_call(DBusAddress(f"{self.path}/notifications", BUS, NOTES), "activeNotifications")
            reply = await self.router.send_and_get_reply(ask)
            for number in reply.body[0] if reply.header.message_type.name == "method_return" else []:
                yield await self._showing(number) or Other()
            await self._ask_texts()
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
                    if body[0]:
                        await self._ask_texts()
                elif member == "notificationPosted" or (member == "ready" and head["interface"] == NOTE):
                    yield await self._showing(body[0] if member == "notificationPosted" else head["path"].rsplit("/", 1)[1]) or Other()
                elif member == "notificationRemoved":
                    if key := self._keys.pop(body[0], ""):
                        yield Gone(key)
                elif member == "callReceived" and body[0] in CALL_EVENTS:
                    yield Call(CALL_EVENTS[body[0]], body[1], body[2])
                elif member in ("conversationCreated", "conversationUpdated"):
                    if text := await self._text(body[0][1]):
                        yield text
                elif member == "conversationLoaded" and body[0] in self._asked:
                    self._asked.discard(body[0])
                    await self._do(self.path, TEXTS, "requestConversation", "xii", (body[0], 0, TEXTS_EACH))
                elif member == "shareReceived" and body:
                    yield Shared(str(body[0]))
        finally:
            for box in filters:
                box.__exit__(None, None, None)

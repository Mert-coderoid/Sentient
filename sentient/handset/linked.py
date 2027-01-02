"""This computer as a linked device of the user's WhatsApp that only listens: what is said in chats with one person, also by
the user and while the chat is open on the phone. Nothing is ever sent, marked as read or downloaded, and no message is written
to disk here. The channel (``channels.whatsapp``) is another matter: it answers in the user's own chat.

What is WhatsApp's own stays in ``~/.sentient/whatsapp-reader``: the keys of the link. That folder is in no backup."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import shutil
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from sentient import paths
from sentient.handset.events import WHATSAPP, Sms

log = logging.getLogger(__name__)

PERSON = {"s.whatsapp.net", "lid"}  # a number, or WhatsApp's stand-in for one; groups, channels and status have others
SCAN_S = 180        # so long a code is offered
WAIT_S = (5, 300)   # before the next try after a break, doubling
STOPPED = {
    "logged_out": "WhatsApp ended the link. Link it again if you want to.",
    "replaced": "Another program uses this link.",
    "banned": "WhatsApp has blocked linked devices on this account for a while. Nothing is tried again by itself.",
    "outdated": "WhatsApp wants a newer version of the reader. Sentient needs an update.",
    "refused": "WhatsApp refused the connection.",
    "expired": "The code wasn't scanned in time.",
}


def folder() -> Path:
    return paths.home() / "whatsapp-reader"


def available() -> bool:
    from sentient.channels.whatsapp_web import available

    return available()


def _client(days: int) -> Any:
    from sentient.channels.whatsapp_web import _ensure_magic

    _ensure_magic()
    from neonize.aioze.client import NewAClient
    from neonize.proto.waCompanionReg.WAWebProtobufsCompanionReg_pb2 import DeviceProps

    for name in ("neonize", "whatsmeow", "Whatsmeow"):  # their lines carry numbers
        logging.getLogger(name).setLevel(logging.CRITICAL)
    props = DeviceProps(os="Sentient", platformType=DeviceProps.DESKTOP, requireFullSync=False)
    props.historySyncConfig.recentSyncDaysLimit = max(days, 1)
    return NewAClient(str(folder() / "session.sqlite3"), props=props)


class Linked:
    def __init__(self, take: Callable[[Sms], Awaitable[None]], learn: Callable[[], Awaitable[None]], client: Callable[[int], Any] = _client):
        self._take, self._learn, self._make = take, learn, client
        self._task: asyncio.Task | None = None
        self._client: Any = None
        self._people: dict[str, tuple[str, str]] = {}  # chat -> number and name on the phone
        self.state = "off"      # off | code | connecting | connected
        self.code: str | None = None
        self.stopped: str | None = None  # a key of STOPPED

    @property
    def listening(self) -> bool:
        return self.state == "connected"

    def start(self, linked: bool, days: int, ended: Callable[[str], Awaitable[None]], joined: Callable[[], Awaitable[None]]) -> None:
        """``days`` of earlier messages are taken when the phone sends them, which it does once, right after linking; 0: none."""
        self._linked, self._days, self._ended, self._joined = linked, days, ended, joined
        self.state, self.stopped, self.code = "connecting", None, None
        self._task = asyncio.create_task(self._run(), name="handset:whatsapp")

    async def stop(self) -> None:
        task, self._task = self._task, None
        if task:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        self.state, self.code = "off", None

    async def unlink(self) -> None:
        if self.listening:
            try:
                await asyncio.wait_for(self._client.logout(), 10)
            except Exception as exc:
                log.warning("WhatsApp wasn't told about the end of the link: %s", type(exc).__name__)
        await self.stop()
        self.forget()

    @staticmethod
    def forget() -> None:
        shutil.rmtree(folder(), ignore_errors=True)

    async def _run(self) -> None:
        wait = WAIT_S[0]
        while True:
            began = time.monotonic()
            try:
                why = await self._listen()
            except Exception as exc:
                why = None
                log.warning("WhatsApp can't be heard: %s", type(exc).__name__)  # never its words
            if not self._linked:
                why = why or "expired"
            if why:
                self.state, self.code, self.stopped = "off", None, why
                if why in ("logged_out", "expired") or not self._linked:
                    self.forget()
                await self._ended(why)
                return
            self.state = "connecting"
            wait = WAIT_S[0] if time.monotonic() - began > WAIT_S[1] else min(wait * 2, WAIT_S[1])
            await asyncio.sleep(wait)

    async def _listen(self) -> str | None:
        """Until the connection ends. Returns why it must not be tried again, if so."""
        await self._learn()  # the user's secrets, so that none of them is kept
        folder().mkdir(mode=0o700, parents=True, exist_ok=True)
        folder().chmod(0o700)
        client = self._client = self._make(self._days)
        came: asyncio.Queue[tuple[str, Any]] = asyncio.Queue()
        self._hear(client, came)
        over = await client.connect()
        over.add_done_callback(lambda _: came.put_nowait(("over", None)))
        try:
            until = None if self._linked else time.monotonic() + SCAN_S
            while True:
                left = None if until is None or self._linked else max(until - time.monotonic(), 0)
                try:
                    what, event = await asyncio.wait_for(came.get(), left)
                except TimeoutError:
                    return "expired"
                if what == "over":
                    if not over.cancelled() and over.exception():
                        raise over.exception()
                    return None
                if what in STOPPED:
                    return what
                if what == "code" and not self._linked:
                    self.state, self.code = "code", event.decode() if isinstance(event, bytes) else str(event)
                elif what == "connected":
                    self.state, self.code = "connected", None
                    if not self._linked:
                        self._linked = True
                        await self._joined()
                elif what == "disconnected":
                    self.state = "connecting"  # the library connects again by itself
                elif what in ("message", "history"):
                    try:
                        for sms in [s async for s in (self._said(event) if what == "message" else self._earlier(event))]:
                            await self._take(sms)
                    except Exception as exc:  # one that can't be read must not silence the others
                        log.warning("a message of WhatsApp can't be read: %s", type(exc).__name__)
        finally:
            self._client = None
            with contextlib.suppress(Exception):
                await client.stop()
            if not over.done():
                over.cancel()

    def _hear(self, client: Any, came: asyncio.Queue) -> None:
        from neonize.aioze import events as e

        def put(what: str) -> Callable[[Any, Any], Awaitable[None]]:
            async def handler(_client: Any, event: Any) -> None:
                came.put_nowait((what, event))  # in the order they came
            return handler

        client.event.qr(put("code"))
        heard = {e.ConnectedEv: "connected", e.DisconnectedEv: "disconnected", e.LoggedOutEv: "logged_out", e.StreamReplacedEv: "replaced",
                 e.TemporaryBanEv: "banned", e.ClientOutdatedEv: "outdated", e.ConnectFailureEv: "refused", e.MessageEv: "message"}
        if self._days:
            heard[e.HistorySyncEv] = "history"
        for event, what in heard.items():
            client.event(event)(put(what))

    # ------------------------------------------------------------------ messages
    async def _said(self, event: Any):
        source = event.Info.MessageSource
        other = source.RecipientAlt if source.IsFromMe else source.SenderAlt
        async for sms in self._one(event, source.Chat, other, event.Info.Timestamp / 1000, "" if source.IsFromMe else event.Info.Pushname):
            yield sms

    async def _earlier(self, event: Any):
        """What the phone sends of the time before the link."""
        from neonize.proto.Neonize_pb2 import Message, MessageInfo, MessageSource
        from neonize.utils.jid import build_jid

        since = time.time() - self._days * 86400
        for talk in event.Data.conversations:
            user, _, server = talk.ID.partition("@")
            if server not in PERSON:
                continue
            number = talk.pnJID.partition("@")[0]
            for m in (h.message for h in talk.messages):
                if m.messageTimestamp < since:
                    continue
                info = MessageInfo(ID=m.key.ID, MessageSource=MessageSource(IsFromMe=m.key.fromMe))
                other = build_jid(number) if number else None
                async for sms in self._one(Message(Info=info, Message=m.message), build_jid(user, server), other, m.messageTimestamp, talk.name or talk.displayName):
                    yield sms

    async def _one(self, event: Any, chat: Any, other: Any, at: float, name: str):
        from sentient.channels.whatsapp_web import to_message

        if chat.Server not in PERSON or chat.User in ("", "0"):  # 0 is WhatsApp itself
            return
        message = to_message(event)
        if message is None or not message.text.strip():
            return
        number, known = await self._person(chat, other)
        yield Sms(0, 0, number, message.text, at, message.from_me, app=WHATSAPP, key=message.id, name=known or name)

    async def _person(self, chat: Any, other: Any) -> tuple[str, str]:
        """The number behind a chat, and what the phone's contacts call it."""
        key = f"{chat.User}@{chat.Server}"
        if key in self._people:
            return self._people[key]
        jid = chat
        if chat.Server == "lid":
            if other is not None and other.User and other.Server == "s.whatsapp.net":
                jid = other
            else:
                with contextlib.suppress(Exception):
                    jid = await self._client.get_pn_from_lid(chat)
        name = ""
        with contextlib.suppress(Exception):
            name = (await self._client.contact.get_contact(jid)).FullName
        if jid.Server != "s.whatsapp.net" or not jid.User:
            return f"WhatsApp {chat.User}", name  # its number isn't known yet, so it isn't remembered
        if name:
            self._people[key] = f"+{jid.User}", name
        return f"+{jid.User}", name

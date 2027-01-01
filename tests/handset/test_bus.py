"""Reading KDE Connect, against a made-up one on a session bus of its own (never the user's). It does what KDE Connect
26.12 does: a changed notification keeps its number and only its own ``ready`` tells of it."""

import asyncio
import shutil
import subprocess
import time

import pytest

pytest.importorskip("jeepney")
from jeepney import DBusAddress, message_bus, new_error, new_method_return, new_signal
from jeepney.io.asyncio import DBusRouter, Proxy, open_dbus_connection, open_dbus_router

from sentient.handset.bus import (
    BUS,
    CALLS,
    DEVICE,
    NOTE,
    NOTES,
    ROOT,
    SHARE,
    SMS,
    TEXTS,
    Call,
    Gone,
    NoPhone,
    Other,
    Phone,
    Reach,
    Shared,
    Showing,
    Sms,
    package,
)

pytestmark = pytest.mark.skipif(not shutil.which("dbus-daemon"), reason="needs dbus-daemon")
PATH = f"{ROOT}abc"


def key(app: str, n: int = 1) -> str:
    return f"0|{app}|{n}|null|10001"


def note(app: str, title: str, text: str, n: int = 1, chat: bool = True) -> dict:
    return {"internalId": key(app, n), "title": title, "text": text, "appName": app, "isConversation": chat, "isGroupConversation": False}


@pytest.fixture
def bus():
    run = subprocess.Popen(["dbus-daemon", "--session", "--nofork", "--print-address=1"], stdout=subprocess.PIPE, text=True)
    yield run.stdout.readline().strip()
    run.terminate()
    run.wait()


class MadeUp:
    def __init__(self, conn, notes: dict[str, dict]):
        self.conn, self.notes, self.asked = conn, notes, []
        self.texts: dict[int, list[tuple]] = {}  # the phone's store; KDE Connect itself holds only what it was told

    async def serve(self):
        while True:
            m = await self.conn.receive()
            f = {k.name: v for k, v in m.header.fields.items()}
            if m.header.message_type.name != "method_call":
                continue
            if f["member"] == "activeNotifications":
                await self.conn.send(new_method_return(m, "as", (list(self.notes),)))
            elif f["member"] == "activeConversations":
                await self.conn.send(new_method_return(m, "av", ([],)))
            elif f["member"] == "requestAllConversationThreads":
                await self.conn.send(new_method_return(m))
                for all_of_it in self.texts.values():
                    await self.tell("", TEXTS, "conversationCreated", "v", (("(isa(s)xiixixa(xsss))", all_of_it[-1]),))
            elif f["member"] == "requestConversation" and f["interface"] == SMS:
                await self.conn.send(new_method_return(m))
                await self.tell("", TEXTS, "conversationLoaded", "xt", (m.body[0], len(self.texts[m.body[0]])))
            elif f["member"] == "requestConversation":
                await self.conn.send(new_method_return(m))
                for one in self.texts[m.body[0]]:
                    await self.tell("", TEXTS, "conversationUpdated", "v", (("(isa(s)xiixixa(xsss))", one),))
            elif f["member"] == "devices":
                await self.conn.send(new_method_return(m, "as", (["abc"],)))
            elif f["member"] == "Get" and m.body[0] == DEVICE:
                await self.conn.send(new_method_return(m, "v", (("b", True),)))
            elif f["member"] == "Get":
                n = self.notes[f["path"].rsplit("/", 1)[1]]
                self.asked.append((n["internalId"], m.body[1]))
                value = n[m.body[1]]
                await self.conn.send(new_method_return(m, "v", (("b" if isinstance(value, bool) else "s", value),)))
            else:
                await self.conn.send(new_error(m, "org.example.No"))

    async def tell(self, path: str, interface: str, member: str, signature: str = "", body: tuple = ()):
        await self.conn.send(new_signal(DBusAddress(PATH + path, interface=interface), member, signature, body))

    async def post(self, number: str, n: dict):
        self.notes[number] = n
        await self.tell("/notifications", NOTES, "notificationPosted", "s", (number,))

    async def change(self, number: str, n: dict):
        self.notes[number] = n
        await self.tell(f"/notifications/{number}", NOTE, "ready")


async def heard(address: str, showing: dict, act, texts: dict | None = None) -> tuple[list, MadeUp, BaseException | None]:
    conn = await open_dbus_connection(address)
    async with DBusRouter(conn) as r:  # to ask for the name; its own loop is stopped after
        await Proxy(message_bus, r).RequestName(BUS)
    fake, got = MadeUp(conn, showing), []
    fake.texts = texts or {}
    serving = asyncio.create_task(fake.serve())
    async with open_dbus_router(address) as router:
        async def listen():
            async for one in Phone(router, await Phone.only_one(router), ["chat.app"], 90 if texts else 0).listen():
                got.append(one)

        task = asyncio.create_task(listen())
        await asyncio.sleep(0.2)
        await act(fake)
        await asyncio.sleep(0.2)
        ended = task.exception() if task.done() else None
        for t in (task, serving):
            t.cancel()
        await asyncio.gather(task, serving, return_exceptions=True)
    await conn.close()
    return got, fake, ended


def test_the_app_is_its_package():
    assert package("0|com.whatsapp|1|tag|10234") == "com.whatsapp" and package("WhatsApp") == ""


async def test_only_apps_on_the_list_are_asked_for_their_words(bus):
    async def act(phone):
        await phone.post("2", note("bank.app", "Bank", "You paid 900"))
        await phone.post("3", note("chat.app", "Tom", "Can you call me?", 2))

    got, phone, _ = await heard(bus, {"1": note("chat.app", "Eva", "The offer is ready")}, act)
    assert got == [Reach(True), Showing(key("chat.app"), "chat.app", "Eva", "The offer is ready", "chat.app", True, False), Other(),
                   Showing(key("chat.app", 2), "chat.app", "Tom", "Can you call me?", "chat.app", True, False)]
    assert [name for k, name in phone.asked if k == key("bank.app")] == ["internalId"]


async def test_a_changed_notification_is_heard_and_so_is_its_end(bus):
    async def act(phone):
        await phone.change("1", note("chat.app", "Eva", "Hello<br/>Are you there?"))
        await phone.tell("/notifications", NOTES, "notificationRemoved", "s", ("1",))
        await phone.tell("/notifications", NOTES, "notificationRemoved", "s", ("77",))  # of an app that isn't on the list

    got, *_ = await heard(bus, {"1": note("chat.app", "Eva", "Hello")}, act)
    assert [g.text for g in got if isinstance(g, Showing)] == ["Hello", "Hello<br/>Are you there?"] and got[-1] == Gone(key("chat.app"))
    assert sum(isinstance(g, Gone) for g in got) == 1


async def test_calls_and_the_phone_going_away(bus):
    async def act(phone):
        await phone.tell("/telephony", CALLS, "callReceived", "sss", ("callReceived", "+4900000", "Eva"))
        await phone.tell("/telephony", CALLS, "callReceived", "sss", ("missedCall", "+4900000", "Eva"))
        await phone.tell("", DEVICE, "reachableChanged", "b", (False,))
        await phone.conn.close()  # KDE Connect stops

    got, _, ended = await heard(bus, {}, act)
    assert got == [Reach(True), Call("ringing", "+4900000", "Eva"), Call("missed", "+4900000", "Eva"), Reach(False)]
    assert isinstance(ended, NoPhone)


async def test_a_file_sent_from_the_phone_is_heard(bus):
    async def act(phone):
        await phone.tell("/share", SHARE, "shareReceived", "s", ("file:///home/mia/Downloads/scan%201.pdf",))
        await phone.conn.close()

    got, *_ = await heard(bus, {}, act)
    assert got[-1] == Shared("file:///home/mia/Downloads/scan%201.pdf")


def text(n: int, words: str, days: float, kind: int = 1, thread: int = 7, to: tuple = ("+4900000",)) -> tuple:
    return (1, words, [(a,) for a in to], int((time.time() - days * 86400) * 1000), kind, 1, thread, n, -1, [])


async def test_whole_conversations_come_from_the_phones_store_also_after_a_break(bus):
    store = {7: [text(1, "Long ago", 200), text(2, "Can you come?", 2), text(3, "Yes", 1, kind=2)],
             8: [text(4, "To you all", 1, thread=8, to=("+491", "+492"))], 9: [text(5, "Old", 300, thread=9)]}

    async def act(phone):
        await phone.tell("", DEVICE, "reachableChanged", "b", (False,))
        store[7].append(text(6, "Fine", 0))
        await phone.tell("", DEVICE, "reachableChanged", "b", (True,))

    got, *_ = await heard(bus, {}, act, store)
    told = [g for g in got if isinstance(g, Sms)]
    before = [g.text for g in got[:next(i for i, g in enumerate(got) if g == Reach(False))] if isinstance(g, Sms)]
    assert {"Can you come?", "Yes"} == set(before) and {g.text for g in told} == {"Can you come?", "Yes", "Fine"}
    assert {(g.text, g.mine, g.number, g.thread) for g in told if g.id == 3} == {("Yes", True, "+4900000", 7)}


async def test_the_store_isnt_touched_unless_it_was_asked_for(bus):
    async def act(phone):
        await phone.tell("", TEXTS, "conversationCreated", "v", (("(isa(s)xiixixa(xsss))", text(1, "Hello", 0)),))

    got, *_ = await heard(bus, {}, act)
    assert got == [Reach(True)]


async def test_a_call_that_is_answered_and_its_end_are_heard(bus):
    async def act(phone):
        for what in ("callReceived", "talking", "callEnded", "something new"):
            await phone.tell("/telephony", CALLS, "callReceived", "sss", (what, "+4900000", "Eva"))

    got, *_ = await heard(bus, {}, act)
    assert [g.what for g in got if isinstance(g, Call)] == ["ringing", "talking", "ended"]

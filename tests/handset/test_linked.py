"""WhatsApp as a linked device that only listens: a made-up client tells the events, WhatsApp itself is never reached."""

from __future__ import annotations

import asyncio
import stat
from datetime import UTC, datetime, timedelta

import pytest

from sentient.app import SentientApp
from sentient.channels.whatsapp_web import _ensure_magic, available
from sentient.handset import linked
from sentient.handset.events import WHATSAPP, Reach, Showing
from sentient.handset.service import LINKED
from tests.conftest import FakeProvider

if not available():
    pytest.skip("the optional 'whatsapp' extra (neonize) is not installed", allow_module_level=True)
_ensure_magic()

from neonize.aioze import events as e  # noqa: E402
from neonize.proto.Neonize_pb2 import JID, ContactInfo, HistorySync, MessageInfo, MessageSource  # noqa: E402
from neonize.proto.Neonize_pb2 import Message as Event  # noqa: E402
from neonize.proto.waE2E.WAWebProtobufsE2E_pb2 import ImageMessage, Message  # noqa: E402

EVA, LID = JID(User="491700000001", Server="s.whatsapp.net"), JID(User="88800011122", Server="lid")
GROUP, STATUS = JID(User="1203630", Server="g.us"), JID(User="status", Server="broadcast")
NOW = datetime.now(UTC)
HARMLESS = {"event", "connect", "stop", "logout", "contact", "get_pn_from_lid"}


class Phone:
    """Stands in for neonize's client. Whatever else is asked of it fails the test: nothing may be sent."""

    def __init__(self):
        self.asked: set[str] = set()
        self.handlers, self.outs, self.stops = {}, 0, 0
        self.names, self.numbers = {"491700000001": "Eva"}, {LID.User: EVA}
        self.event = self
        self.contact = self

    def __getattribute__(self, name):
        if name in HARMLESS:
            self.asked.add(name)
        return super().__getattribute__(name)

    def __getattr__(self, name):
        raise AssertionError(f"the reader used {name}")

    def qr(self, handler):
        self.handlers["qr"] = handler

    def __call__(self, kind):
        return lambda handler: self.handlers.__setitem__(kind, handler)

    async def connect(self):
        self.over = asyncio.get_running_loop().create_future()
        return self.over

    async def stop(self):
        self.stops += 1

    async def logout(self):
        self.outs += 1

    async def get_contact(self, jid):
        return ContactInfo(FullName=self.names.get(jid.User, ""))

    async def get_pn_from_lid(self, jid):
        return self.numbers[jid.User]

    async def tell(self, kind, event=None):
        if kind in self.handlers:
            await self.handlers[kind](self, event)
        for _ in range(60):
            await asyncio.sleep(0.001)


def said(text: str, n: str, chat: JID = EVA, mine: bool = False, at: datetime = NOW, other: JID | None = None, push: str = "", message: Message | None = None) -> Event:
    source = MessageSource(Chat=chat, Sender=chat, IsFromMe=mine)
    if other is not None:
        (source.RecipientAlt if mine else source.SenderAlt).CopyFrom(other)
    return Event(Info=MessageInfo(ID=n, Pushname=push, Timestamp=int(at.timestamp() * 1000), MessageSource=source), Message=message or Message(conversation=text))


@pytest.fixture
async def app(config, isolated_home):
    config.handset.enabled = config.handset.whatsapp = True
    config.handset.message_apps = [WHATSAPP]
    a = SentientApp(config, llm=FakeProvider(), db_path=isolated_home / "main.db", enable_background=False)
    await a.start()
    yield a
    await a.stop()


@pytest.fixture
async def phone(app) -> Phone:
    p = Phone()
    app.handset.whatsapp._make = lambda _days: p
    return p


async def link(app, phone, earlier: bool = False) -> None:
    await app.handset.link_whatsapp(earlier)
    await phone.tell("")
    await phone.tell("qr", b"2@made-up")
    await phone.tell(e.ConnectedEv)


async def now(app) -> dict:
    return (await app.handset.overview())["whatsapp"]


async def kept(app) -> dict[str, list[tuple[str, bool]]]:
    chats = (await app.handset.overview())["chats"]
    return {c["name"]: [(m["text"], m["mine"]) for m in await app.handset.chat(c["id"])] for c in chats}


async def test_linking_shows_a_code_and_then_reads_both_sides_without_sending_anything(app, phone):
    assert await now(app) == {"state": "off", "code": None, "problem": None}
    await app.handset.link_whatsapp(False)
    await phone.tell("")
    await phone.tell("qr", b"2@made-up")
    assert await now(app) == {"state": "code", "code": "2@made-up", "problem": None}
    await phone.tell(e.ConnectedEv)
    assert await now(app) == {"state": "connected", "code": None, "problem": None}
    await phone.tell(e.MessageEv, said("Can you come on Friday?", "A1", at=NOW - timedelta(minutes=2)))
    await phone.tell(e.MessageEv, said("Yes, at ten", "A2", mine=True, at=NOW - timedelta(minutes=1)))
    await phone.tell(e.MessageEv, said("Yes, at ten", "A2", mine=True, at=NOW - timedelta(minutes=1)))  # told twice
    assert await kept(app) == {"Eva": [("Can you come on Friday?", False), ("Yes, at ten", True)]}
    assert phone.asked <= HARMLESS - {"logout"} and e.HistorySyncEv not in phone.handlers
    assert stat.S_IMODE(linked.folder().stat().st_mode) == 0o700


async def test_groups_status_codes_passwords_and_pictures_are_never_kept(app, phone):
    await link(app, phone)
    await phone.tell(e.MessageEv, said("zirconium in a group", "G1", chat=GROUP))
    await phone.tell(e.MessageEv, said("zirconium as a status", "S1", chat=STATUS))
    await phone.tell(e.MessageEv, said("Your verification code is 482913", "C1"))
    await phone.tell(e.MessageEv, said("My password is zirconium77", "P1", mine=True))
    await phone.tell(e.MessageEv, said("", "I1", message=Message(imageMessage=ImageMessage(mimetype="image/jpeg"))))
    assert await kept(app) == {}
    dump = "\n".join([line async for line in app.handset.store.db.iterdump()])
    assert "zirconium" not in dump and "482913" not in dump


async def test_a_stand_in_number_is_the_same_person(app, phone):
    await link(app, phone)
    await phone.tell(e.MessageEv, said("One", "L1", chat=LID, other=EVA, at=NOW - timedelta(minutes=3)))
    await phone.tell(e.MessageEv, said("Two", "L2", chat=LID, mine=True, at=NOW - timedelta(minutes=2)))  # only the library knows the number
    await phone.tell(e.MessageEv, said("Three", "L3", at=NOW - timedelta(minutes=1)))
    assert await kept(app) == {"Eva": [("One", False), ("Two", True), ("Three", False)]}


async def test_somebody_who_is_no_contact_keeps_the_name_they_gave(app, phone):
    other = JID(User="491700000009", Server="s.whatsapp.net")
    await link(app, phone)
    await phone.tell(e.MessageEv, said("Hello", "N1", chat=other, push="Tom", at=NOW - timedelta(minutes=2)))
    await phone.tell(e.MessageEv, said("Who is it?", "N2", chat=other, mine=True, at=NOW - timedelta(minutes=1)))
    assert await kept(app) == {"Tom": [("Hello", False), ("Who is it?", True)]}


async def test_a_notification_says_nothing_new_while_the_device_listens(app, phone):
    await app.handset.take(Reach(True))
    await link(app, phone)
    await phone.tell(e.MessageEv, said("Are you there?", "B1"))
    await app.handset.take(Showing("0|w|1|t|1", WHATSAPP, "Eva", "Are you there?", "w", True, False))
    await app.handset.take(Showing("0|w|1|g|1", WHATSAPP, "Club", "Tom: Hi", "w", True, True))
    assert await kept(app) == {"Eva": [("Are you there?", False)]}


async def test_the_time_before_the_link_comes_only_when_asked_for_and_asks_for_nothing(app, phone):
    history = HistorySync()
    talk = history.Data.conversations.add(ID="491700000001@s.whatsapp.net")
    club = history.Data.conversations.add(ID="1203630@g.us")
    for chat, n, text, days in ((talk, "H2", "See you then", 2), (talk, "H1", "Can you send the plan?", 3), (talk, "H0", "Long ago", 200), (club, "H9", "In the club", 1)):
        m = chat.messages.add().message
        m.key.ID, m.key.fromMe, m.message.conversation, m.messageTimestamp = n, n == "H2", text, int((NOW - timedelta(days=days)).timestamp())
    await link(app, phone, earlier=True)
    await phone.tell(e.HistorySyncEv, history)
    assert await kept(app) == {"Eva": [("Can you send the plan?", False), ("See you then", True)]}
    assert await app.handset.letters(NOW - timedelta(days=14)) == []
    await phone.tell(e.MessageEv, said("And the key?", "H3", at=datetime.now(UTC) + timedelta(seconds=2)))
    [chat] = await app.handset.letters(NOW - timedelta(days=14))
    assert chat["whole"] and [m["text"] for m in chat["messages"]] == ["And the key?"]


@pytest.mark.parametrize(("event", "why"), [(e.TemporaryBanEv, "banned"), (e.LoggedOutEv, "logged_out"), (e.StreamReplacedEv, "replaced"), (e.ClientOutdatedEv, "outdated")])
async def test_when_whatsapp_ends_it_nothing_is_tried_again(app, phone, event, why):
    await link(app, phone)
    (linked.folder() / "session.sqlite3").write_text("keys")
    await phone.tell(event)
    assert await now(app) == {"state": "off", "code": None, "problem": linked.STOPPED[why]}
    assert app.handset.whatsapp._task.done() and await app.handset.store.get_meta(LINKED) == why
    assert linked.folder().exists() is (why != "logged_out")


async def test_a_break_is_tried_again_and_a_message_that_cannot_be_read_stops_nothing(app, phone, monkeypatch):
    monkeypatch.setattr(linked, "WAIT_S", (0, 300))
    await link(app, phone)
    await phone.tell(e.MessageEv, object())
    await phone.tell(e.MessageEv, said("Still here", "R1"))
    phone.over.set_exception(RuntimeError("the line is down"))
    await phone.tell("")
    assert (await now(app))["state"] == "connecting"
    await phone.tell(e.ConnectedEv)
    await phone.tell(e.MessageEv, said("And again", "R2", at=NOW + timedelta(seconds=1)))
    assert await kept(app) == {"Eva": [("Still here", False), ("And again", False)]}


async def test_a_code_nobody_scans_runs_out_and_leaves_nothing(app, phone, monkeypatch):
    monkeypatch.setattr(linked, "SCAN_S", 0.02)
    await app.handset.link_whatsapp(False)
    await asyncio.sleep(0.1)
    assert (await now(app))["problem"] == linked.STOPPED["expired"] and not linked.folder().exists()


async def test_ending_the_link_logs_out_and_forgets_the_keys(app, phone):
    await link(app, phone)
    await app.handset.unlink_whatsapp()
    assert phone.outs == 1 and not linked.folder().exists() and await now(app) == {"state": "off", "code": None, "problem": None}


async def test_a_start_listens_again_only_to_a_link_that_stands(app, phone, monkeypatch):
    begun = []
    monkeypatch.setattr(linked.Linked, "start", lambda self, linked, days, ended, joined: begun.append(linked))
    app.enable_background = True
    await app.handset.stop()
    await app.handset.start()
    assert begun == []
    await app.handset.store.set_meta(LINKED, "yes")
    await app.handset.stop()
    await app.handset.start()
    assert begun == [True]


async def test_switched_off_it_cannot_be_linked(app, phone):
    app.config.handset.whatsapp = False
    with pytest.raises(LookupError):
        await app.handset.link_whatsapp(False)
    assert await now(app) is None

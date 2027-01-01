"""The files in a mail: read once, on this computer, within limits, and nobody's word."""

from __future__ import annotations

import io
import json
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage

import pytest
from PIL import Image

from sentient.signals import attachments
from sentient.signals.judge import Message
from sentient.signals.readers import Conversation
from sentient.worklog.readers import Unavailable

NOW = datetime(2026, 9, 15, 12, 0, tzinfo=UTC)


def picture(width: int, height: int) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (width, height), "white").save(out, "PNG")
    return out.getvalue()


def letter(*files: tuple[str, bytes]) -> bytes:
    m = EmailMessage()
    m.set_content("See the file.")
    for name, data in files:
        m.add_attachment(data, maintype="application", subtype="octet-stream", filename=name)
    return m.as_bytes()


class Box:
    def __init__(self):
        self.mails: dict[int, bytes | None] = {}
        self.fetched: list[int] = []

    def whole(self, place, most):
        self.fetched.append(place[2])
        if place[2] not in self.mails:
            raise Unavailable("gone")
        return self.mails[place[2]]


@pytest.fixture
def box(app):
    app.config.signals.read_attachments = True
    app.signals._mailbox = Box()
    return app.signals._mailbox


def conversation(*numbers: int) -> Conversation:
    return Conversation("mail:t", "mail", "garden", True, [
        Message("Ann", False, (NOW - timedelta(hours=9 - n)).isoformat(), "Please look at the file.", "Mia", f"<{n}>", ("INBOX", 1, n)) for n in numbers])


async def report(app) -> dict:
    return (await app.signals.report(400))["files"]


async def test_a_file_is_read_once_whatever_mail_brings_it(app, box):
    note = b"The gate is 3 metres wide and the lime comes on Friday."
    box.mails = {1: letter(("plan.txt", note)), 2: letter(("copy.txt", note), ("logo.png", picture(120, 60)), ("a.zip", b"PK"))}
    c = conversation(1, 2)
    await attachments.attach(app, c, NOW)
    assert c.messages[0].attached == [("plan.txt", note.decode())] and c.messages[1].attached == [("copy.txt", note.decode())]
    again = conversation(1, 2)
    await attachments.attach(app, again, NOW)
    assert box.fetched == [2, 1] and again.messages[0].attached
    numbers = await report(app)
    assert (numbers["read"], numbers["known_already"], numbers["skipped"]) == (1, 1, {"logo": 1, "kind": 1})


async def test_the_limits_hold(app, box, monkeypatch):
    monkeypatch.setattr(attachments, "FILES_PER_DAY", 1)
    box.mails = {1: None, 2: letter(("a.txt", b"first words here"), ("b.txt", b"other words here")), 3: letter(("big.txt", b"x" * 50))}
    monkeypatch.setattr(attachments, "MAX_FILE", 40)
    await attachments.attach(app, conversation(1, 2, 3), NOW)
    numbers = await report(app)
    assert numbers["read"] == 1 and numbers["skipped"] == {"big": 1, "day_is_full": 1, "big_mail": 1}
    # what the day had no room for is read the next day
    await attachments.attach(app, conversation(2), NOW + timedelta(days=1))
    assert (await report(app))["read"] == 2


def test_a_file_that_takes_too_long_or_is_broken_gives_nothing(monkeypatch):
    assert attachments.words("a.pdf", b"no pdf") == ("", "unreadable")
    monkeypatch.setattr(attachments, "FILE_S", 0.001)
    assert attachments.words("a.txt", b"some words") == ("", "slow")
    assert attachments.unwanted("a.png", b"no picture") == "broken"


async def test_a_mail_that_cannot_be_fetched_is_read_without_its_files(app, box):
    c = conversation(7)
    await attachments.attach(app, c, NOW)
    assert c.messages[0].attached == [] and (await report(app))["mails_not_fetched"] == 1
    box.mails[7] = letter(("a.txt", b"now it is there"))
    await attachments.attach(app, c, NOW)
    assert c.messages[0].attached


async def test_secrets_in_a_file_are_not_kept(app, box):
    key = "sk-ant-api03-" + "a1B2" * 12
    box.mails = {1: letter(("a.txt", f"the key is {key}".encode()))}
    await attachments.attach(app, conversation(1), NOW)
    assert key[:20] not in json.dumps([dict(r) for r in await app.store.fetchall("SELECT * FROM signal_files")])


async def test_the_model_sees_the_file_and_no_duty_rests_on_it_alone(app, local, box):
    from sentient.signals.readers import Found

    box.mails = {1: letter(("a.txt", b"We will deliver the lime on Friday."))}
    local.open = [{"quote": "We will deliver the lime on Friday", "kind": "promise", "task": "deliver lime", "deadline": ""}]
    await app.signals._understand(Found(conversations=[conversation(1)]), set(), NOW)
    assert any("deliver the lime" in t and "a.txt" in t for t in local.texts)
    assert await app.store.fetchall("SELECT * FROM signals") == []


def test_a_long_file_is_read_up_to_the_limit_asked_for():
    data = ("many words in a line\n" * 3000).encode()
    assert len(attachments.words("a.txt", data)[0]) in range(19_990, 20_001)
    assert len(attachments.words("a.txt", data, 50_000)[0]) in range(49_990, 50_001)

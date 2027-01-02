"""Signals: what is noticed, whose duty it is, when it is over, what never reaches a model elsewhere, and how rarely
it speaks."""

from __future__ import annotations

import json
import os
import sqlite3
import time
from collections import Counter
from datetime import UTC, date, datetime, timedelta

import httpx
import pytest
import respx

from sentient.proactivity.service import SuggestionError
from sentient.signals import readers
from sentient.signals.dates import due_days, named_days
from sentient.signals.judge import CONVERSATION_CHARS, Message, NotJudged, fit
from sentient.signals.ledger import Ledger, references
from sentient.signals.readers import Conversation, Event, Found, Line, Mailbox, Note
from sentient.worklog.readers import Projects, Unavailable
from tests.signals.conftest import signal
from tests.signals.test_calendar import duty

NOW = datetime(2026, 9, 15, 12, tzinfo=UTC)  # a Tuesday
ME = "me@example.com"


def talk(*said: tuple[str, str, int], key="mail:t", **more) -> Conversation:
    """``(who, text, days ago)``, oldest first."""
    messages = [Message(who, who == "Mia", (NOW - timedelta(days=days)).isoformat(), text) for who, text, days in said]
    return Conversation(**{"key": key, "source": "mail", "project": "", "private": True, "messages": messages, "person": "Ann",
                           "address": "ann@acme.test", **more})


def asks(quote: str, kind: str = "request", task: str = "Send Ann the plan", deadline: str = "") -> dict:
    return {"quote": quote, "kind": kind, "task": task, "deadline": deadline}


def letters(*conversations: Conversation) -> list[Event]:
    return [Event(f"{c.key}:{n}", "mail", c.project, True, m.at, m.text, "told", c.address, m.mine, (c.address,))
            for c in conversations if c.source == "mail" for n, m in enumerate(c.messages)]


async def look(app, now=NOW, *, signals=(), over=None, **found) -> str | None:
    """One look at what the sources are said to hold."""
    everything = Found(signals=list(signals), over=over or {}, **found)
    if not everything.events:  # the mails themselves, as the real reader gives them
        everything.events = letters(*everything.conversations)

    async def read(_now):
        return everything, {}

    app.signals._read = read
    return (await app.signals.look(now))["told"]


async def rows(app, columns="*", where="1") -> list[dict]:
    return [dict(r) for r in await app.store.fetchall(f"SELECT {columns} FROM signals WHERE {where} ORDER BY first_seen, key")]


async def told(app) -> list[str]:
    return [r["description"] for r in await app.store.fetchall("SELECT description FROM proactive_suggestions ORDER BY created_at, rowid")]


# ---------------------------------------------------------------- days
@pytest.mark.parametrize(("line", "day"), [
    ("Frist bis 05.01.", date(2027, 1, 5)), ("Son tarih 3 Ocak 2027", date(2027, 1, 3)), ("deadline 2027-01-02", date(2027, 1, 2)),
    ("- Termin am 4. Januar 2027", date(2027, 1, 4)), ("invoice due 31.12.26", date(2026, 12, 31)),
    ("written on 2027-01-02", None), ("deadline 2026-12-01", None), ("deadline 2027-03-01", None), ("version 19.0.1. until", None),
    ("deadline 2027-01-02 cancelled", None), ("bis 31.02.2027", None),
])
def test_due_days(line, day):
    assert [d for d, _ in due_days(line, date(2026, 12, 30), 14)] == ([day] if day else [])


@pytest.mark.parametrize(("text", "day"), [
    ("Cuma günü döneceğim", "2027-01-01"), ("Ich melde mich am Freitag", "2027-01-01"), ("by Friday", "2027-01-01"),
    ("haftaya cuma", "2027-01-08"), ("bis morgen", "2026-12-31"), ("yarın gönderirim", "2026-12-31"), ("in 3 Tagen", "2027-01-02"),
    ("2 hafta içinde", "2027-01-13"), ("am Mittwoch", "2027-01-06"), ("bis 04.01.", "2027-01-04"), ("next week", "2027-01-08"),
    ("Guten Morgen", None), ("vor 3 Tagen", None), ("pazar araştırması", None),
    # Turkish leaves the last dot out: only what follows tells a day from a version, a price or a time
    ("05.01 saat 11:00'de görüşecek", "2027-01-05"), ("05.01'de gönderilecek", "2027-01-05"), ("Termin 05.01 10:00-11:00", "2027-01-05"),
    ("sürüm 05.01 çıktı", None), ("Python 3.12'de çalışıyor", None), ("saat 10.01'de başlar", None), ("05.13'te", None), ("v10.01'de", None),
])
def test_days_are_seen_from_the_day_they_were_written(text, day):
    assert list(named_days(text, date(2026, 12, 30))) == ([day] if day else [])  # a Wednesday


def test_texts_have_every_kind_in_both_languages():
    from sentient.signals import service, texts

    assert texts._EN.keys() == texts._TR.keys()
    for kind in service.FOUND_KINDS:
        assert f"tell_{kind}" in texts._EN or f"note_{kind}" in texts._EN


# ---------------------------------------------------------------- mail
def mail(sender: str, to: str, subject: str, day: datetime, own: str, refs: str = "", extra: str = "") -> bytes:
    return (f"From: {sender}\r\nTo: {to}\r\nSubject: {subject}\r\nDate: {day:%a, %d %b %Y %H:%M:%S} +0000\r\nMessage-ID: <{own}>\r\n"
            f"{f'References: {refs}' + chr(13) + chr(10) if refs else ''}{extra}").encode()


class Box(Mailbox):
    """A mailbox whose mails are given; the text of each is ``bodies[message id]``."""

    def __init__(self, mails: list[bytes], bodies: dict[str, str]):
        super().__init__("", "")
        self.mails, self.bodies = mails, bodies

    def threads(self, days, waiting=frozenset()):
        threads = readers._threads({("INBOX", 1, i): readers._headers(m, ME) for i, m in enumerate(self.mails)})
        for t in threads:
            for m in t["messages"]:
                m["body"] = self.bodies.get(m["message_id"].strip("<>"), "")
        return threads, ME


def test_a_whole_conversation_between_people_is_read():
    old = NOW - timedelta(days=6)
    long = "Danke. " * 400 + "Schickst du mir bitte den Plan?"
    found = readers.mail(lambda text: "acme" if "acme" in text else "", Box([
        mail("Ann <ann@acme.test>", ME, "Offer", old, "1"), mail(ME, "Ann <ann@acme.test>", "Re: Offer", old + timedelta(hours=1), "2", "<1>"),
        mail("Ann <ann@acme.test>", ME, "Re: Offer", old + timedelta(hours=2), "3", "<1> <2>"),
        mail("News <news@x.test>", ME, "Really?", old, "4", extra="List-Unsubscribe: <x>\r\n"),
    ], {"1": "Can you send the plan?", "2": "Cuma sana haber vereceğim.", "3": long, "4": "Buy?"}), 21, "Mia")
    [c] = found.conversations
    assert [(m.who, m.mine) for m in c.messages] == [("Ann", False), ("Mia", True), ("Ann", False)]
    assert c.messages[-1].text.endswith("den Plan?") and c.private and (c.project, c.address) == ("acme", "ann@acme.test")


def test_a_conversation_is_shortened_from_its_old_end():
    a, b, c = (Message(w, False, "2026-09-01", w * n) for w, n in (("a", 3000), ("b", 2000), ("c", 2000)))
    assert [m.text[0] for m in fit([a, b, c])] == ["b", "c"]
    [one] = fit([Message("a", False, "2026-09-01", "start" + "x" * 9000 + "the end")])
    assert one.text.startswith("start") and one.text.endswith("the end") and len(one.text) < CONVERSATION_CHARS + 20


def test_a_quoted_mail_is_not_the_new_text():
    raw = b"Content-Type: text/plain\r\n\r\nFine.\r\n\r\nAm 1. Mai 2026 um 10:00 schrieb Ann:\r\n> Can you pay by 2026-05-02?\r\n"
    assert readers._body(raw).strip() == "Fine."


# ---------------------------------------------------------------- whose duty
@pytest.mark.parametrize(("who", "text", "says", "kind", "owner"), [
    ("Mia", "Cuma günü döneceğim.", "promise", "promised", "me"),
    ("Mia", "Cuma sana haber vereceğim.", "promise", "promised", "me"),
    ("Mia", "Ich gebe Ihnen am Freitag eine Rückmeldung.", "promise", "promised", "me"),
    ("Ann", "Ich gebe Ihnen am Freitag eine Rückmeldung.", "promise", "promised_to_you", "them"),
    ("Ann", "Können Sie mir bis Freitag Bescheid geben?", "request", "waiting_on_you", "me"),
    ("Mia", "Bana cuma gününe kadar haber verir misin?", "request", "waiting_on_them", "them"),
])
async def test_the_writer_of_the_sentence_decides_whose_duty_it_is(app, local, who, text, says, kind, owner):
    local.open = [asks(text, says, deadline="2026-09-18")]
    await look(app, conversations=[talk((who, text, 0))])
    [row] = await rows(app)
    assert (row["kind"], row["owner"], row["due_at"]) == (kind, owner, "2026-09-18")
    assert row["next_check"][:10] == ("2026-09-17" if owner == "me" else "2026-09-19")


async def test_a_question_of_the_user_is_judged_too(app, local):
    await look(app, conversations=[talk(("Mia", "Thank you, all clear!", 6))])
    assert local.asked == ["summary"] and await rows(app) == [] and await told(app) == []


async def test_an_invented_sentence_or_day_is_nobodys_duty(app, local):
    local.open = [asks("Please send me the invoice today")]
    await look(app, conversations=[talk(("Ann", "Nice weather here.", 5))])
    assert await rows(app) == []
    local.open = [asks("Send me the plan", deadline="2026-09-30")]
    await look(app, conversations=[talk(("Ann", "Send me the plan please", 5), key="mail:u")])
    assert (await rows(app))[0]["due_at"] is None


async def test_two_duties_of_one_conversation_stay_apart(app, local):
    local.open = [asks("Send me the plan", task="Send the plan")]
    first = ("Ann", "Send me the plan please", 5)
    await look(app, conversations=[talk(first)])
    local.open = [asks("Which colour do you want", task="Pick a colour")]
    await look(app, conversations=[talk(first, ("Ann", "Which colour do you want?", 1))])
    assert {r["text"] for r in await rows(app, where="closed_at IS NULL")} == {"Send the plan", "Pick a colour"}
    local.open = [asks("Which colour do you want", task="Pick a colour")]
    await look(app, conversations=[talk(first, ("Ann", "Which colour do you want?", 1), ("Ann", "Hello?", 0))])
    assert len(await rows(app)) == 2


async def test_nothing_is_read_twice_and_the_day_has_a_limit(app, local):
    talks = [talk(("Ann", f"Note {i}", i), key=f"mail:{i}") for i in range(6)]
    await look(app, conversations=talks)
    await look(app, conversations=talks)
    await look(app, conversations=talks)
    assert len(local.asked) == 6 and "Note 0" in local.texts[0]  # four a look, the newest first
    app.config.signals.judgements_per_day = 6
    await look(app, conversations=[talk(("Ann", "Another", 0), key="mail:x")])
    assert len(local.asked) == 6


async def test_what_waits_at_night_leaves_questions_for_the_day(app, local):
    app.config.proactivity.quiet_hours, app.config.signals.judgements_per_day = "22:00-08:00", 12  # two of them are kept for checks
    talks = [talk(("Ann", f"Note {i}", i + 1), key=f"mail:{i}") for i in range(20)]
    for _ in range(4):
        await look(app, NOW.replace(hour=2), conversations=talks)
    assert len(local.asked) == 5
    for _ in range(4):
        await look(app, conversations=[talk(("Ann", "Can you come today?", 0), key="mail:new"), *talks])
    assert len(local.asked) == 10 and any("come today" in t for t in local.texts[5:])


# ---------------------------------------------------------------- when something is over
async def open_promise(app, local):
    local.open = [asks("I will send the plan", "promise")]
    await look(app, conversations=[talk(("Mia", "I will send the plan", 1))])
    assert len(await rows(app, where="closed_at IS NULL")) == 1


async def test_only_proof_closes_a_duty(app, local):
    await open_promise(app, local)
    await look(app)  # no longer listed
    local.open = []
    first = ("Mia", "I will send the plan", 1)
    await look(app, conversations=[talk(first, ("Ann", "Thanks for the coffee!", 0))])  # the model no longer lists it
    local.settled = "it was sent long ago"
    await look(app, conversations=[talk(first, ("Ann", "And another thing", 0))])  # a proof nobody wrote
    local.status = 500
    await look(app, conversations=[talk(first, ("Ann", "Hello", 0))])
    assert len(await rows(app, where="closed_at IS NULL")) == 1
    local.status, local.settled = 200, "here is the plan"
    await look(app, conversations=[talk(first, ("Mia", "Hi, here is the plan!", 0))])
    [row] = await rows(app)
    assert (row["closed_as"], row["proof"]) == ("done", "here is the plan")


async def test_a_source_that_is_silent_or_unreadable_closes_nothing(app):
    await look(app, signals=[signal("a")])
    await look(app)
    assert [r["closed_at"] for r in await rows(app)] == [None]
    await look(app, over={"a": ("done", "Odoo: done")})
    assert (await rows(app))[0]["closed_as"] == "done"
    assert (await app.store.fetchone("SELECT status FROM proactive_suggestions"))["status"] == "replaced"
    await look(app, signals=[signal("a")])
    assert (await rows(app))[0]["closed_at"] is None and len(await told(app)) == 1  # its source lists it again: open, but nothing new to say
    await look(app, signals=[signal("a", mark="2", project="shop")])
    assert [(r["closed_at"], r["project"]) for r in await rows(app)] == [(None, "shop")]


async def test_an_open_duty_is_never_thrown_away_for_its_age(app, local):
    await open_promise(app, local)
    await look(app, NOW + timedelta(days=200))
    assert len(await rows(app, where="closed_at IS NULL")) == 1


async def test_an_unwanted_notice_leaves_the_duty_open(app, local):
    local.open = [asks("Send me the plan")]
    assert await look(app, conversations=[talk(("Ann", "Send me the plan", 5))])
    row = await app.store.fetchone("SELECT notification_id FROM proactive_suggestions")
    await app.proactivity.rate(row["notification_id"], "useless")
    [duty] = await rows(app)
    assert duty["closed_at"] is None
    assert await look(app, NOW + timedelta(days=8)) is None  # but quiet
    assert await app.signals.close_duty(duty["key"], "dropped") and (await rows(app))[0]["closed_as"] == "dropped"
    assert await app.signals.reopen_duty(duty["key"])
    assert (await app.signals.report(1))["duties"]["closed_by_mistake"] == 0  # the user changed their mind


async def test_an_answered_session_no_longer_waits(app, local):
    local.open = [asks("Shall I delete the old files", task="Decide about the old files")]
    session = {"key": "session:1", "source": "claude_code", "private": False, "person": "Claude", "turns": True, "project": "garden"}
    asked = [("Mia", "Clean up", 1), ("Claude", "Shall I delete the old files?", 1)]
    await look(app, conversations=[talk(*asked, **session)])
    assert [r["kind"] for r in await rows(app, where="closed_at IS NULL")] == ["agent_waiting"]
    local.open = []
    await look(app, conversations=[talk(("Mia", "Yes", 0), ("Claude", "Deleted.", 0), **session)])
    assert (await rows(app))[0]["closed_as"] == "done"


# ---------------------------------------------------------------- what belongs together
async def test_the_same_customer_does_not_connect_two_matters(app, local):
    local.open = [asks("Send me the plan")]
    await look(app, conversations=[talk(("Ann", "Send me the plan", 2), project="acme")])
    before = (await rows(app))[0]["value"]
    other = Event("commit:1", "git", "acme", True, NOW.isoformat(), "fix(labels): print the barcode", "committed")
    await look(app, events=[other], signals=[signal("s", project="acme")])
    assert await app.store.fetchall("SELECT * FROM signal_evidence") == []
    assert (await rows(app, where="source = 'mail'"))[0]["value"] == before


async def test_a_commit_is_a_step_and_a_mail_to_the_person_is_the_end(app, local):
    local.open = [asks("Can you fix the plan export", task="fix the plan export")]
    await look(app, conversations=[talk(("Ann", "Can you fix the plan export", 2))])
    local.stage, local.settled = ("yes", "live"), "fix the plan export"
    commit = Event("commit:1", "git", "acme", True, (NOW - timedelta(hours=5)).isoformat(), "fix the plan export", "committed")
    await look(app, events=[commit])
    [step] = await app.store.fetchall("SELECT stage FROM signal_evidence")
    assert step["stage"] == "committed" and (await rows(app))[0]["closed_at"] is None
    stranger = Event("mail:x:1", "mail", "", True, NOW.isoformat(), "Did fix the plan export", "told", "bob@x.test")
    await look(app, events=[stranger])
    assert (await rows(app))[0]["closed_at"] is None
    letter = Event("mail:y:1", "mail", "", True, NOW.isoformat(), "Did fix the plan export", "told", "ann@acme.test")
    await look(app, events=[letter])
    assert (await rows(app))[0]["closed_as"] == "done"


async def test_a_duty_asked_again_in_other_words_stays_one(app, local):
    local.open = [asks("Can you send the garden plan", task="Send the garden plan")]
    first = ("Ann", "Can you send the garden plan?", 5)
    await look(app, conversations=[talk(first)])
    local.open = [asks("You wanted to send the garden plan", task="Send the garden plan")]
    await look(app, conversations=[talk(first, ("Ann", "You wanted to send the garden plan!", 0))])
    [row] = await rows(app)
    assert row["since"] == (NOW - timedelta(days=5)).isoformat()  # it waits since the first time


async def test_an_answer_in_a_new_conversation_ends_the_waiting(app, local):
    local.open = [asks("Can you send the garden plan", task="send the garden plan")]
    await look(app, conversations=[talk(("Mia", "Can you send the garden plan?", 5))])
    local.stage, local.settled = ("yes", "told"), "here is the garden plan"
    answer = "Hi, here is the garden plan"
    await look(app, events=[Event("mail:z:1", "mail", "", True, NOW.isoformat(), answer, "told", "ann@acme.test", mine=False)])
    assert (await rows(app))[0]["closed_as"] == "done"


async def test_a_private_event_never_supports_a_shared_duty(app, local):
    await write(app, local, "Fix the plan export for the garden", "todo")
    assert len(await rows(app)) == 1
    local.stage = ("yes", "tested")
    await look(app, NOW + timedelta(days=1), events=[Event("mail:y:1", "mail", "", True, (NOW + timedelta(days=1)).isoformat(),
                                                           "Fix the plan export for the garden", "told", "ann@acme.test")])
    assert await app.store.fetchall("SELECT * FROM signal_evidence") == []


@pytest.mark.parametrize(("number", "address", "project", "linked"), [
    ("#42", "chat-of-ann", "", False), ("#42", "chat-of-bob", "", True), ("#42", "chat-of-ann", "garden", False), ("4f2a9c1b", "chat-of-ann", "", True)])
async def test_a_number_says_something_only_where_it_was_given(app, local, number, address, project, linked):
    """Two talks without a project both speak of #42: that is one matter only between the same two people. A commit is one everywhere."""
    at = (NOW - timedelta(days=2)).isoformat()
    ledger = Ledger(app, None, None, NOW)
    await ledger.open(key="phone:1:a", kind="waiting_on_them", source="phone", project="", private=True, text=f"Bob sends the parts for {number}", quote="", since=at, due="",
                      person="Bob", address="chat-of-bob", done_when="their_reply")
    duty = await app.store.fetchone("SELECT * FROM signals")
    event = Event("phone:2:b", "phone", project, True, NOW.isoformat(), f"the roof for {number} is painted", "told", address, mine=False)
    assert (ledger._likeness(duty, event, None) is not None) is linked


def test_references():
    assert references("fixes #42 in 4f2a9c1b, UTF-8 and 2026-09-15") == {"#42", "4f2a9c1b"}


# ---------------------------------------------------------------- what notes teach
def test_note_lines_are_new_or_close():
    text = ("# Journal\n## 2026-09-15 Oven\n- We decided to keep the old oven because it is cheap\n  and works well.\n```\ncode that is long enough to count\n```\n"
            "## 2026-08-01 Old\n- An old decision that nobody needs to hear again\n- The offer is due by 2026-09-18 at the latest\n")
    lines = readers.note_lines(text, NOW.date(), 7)
    assert [(line.text, line.due) for line in lines] == [
        ("We decided to keep the old oven because it is cheap and works well.", None),
        ("The offer is due by 2026-09-18 at the latest", date(2026, 9, 18))]
    assert lines[1].said == date(2026, 8, 1)


def note(*lines: str, private=False, said=NOW, project="garden") -> Note:
    return Note("journal", project, private, f"/x/{project}/journal.md", [Line(line, said.date()) for line in lines])


async def write(app, local, text: str, kind: str, said=NOW, by="") -> None:
    """A note line the local model picks and the check-in sorts as ``kind``."""
    local.kinds = [{"line": 1, "kind": "decision"}]
    await look(app, notes=[note(text, said=said)])
    shown = await app.signals.note_lines(NOW)
    await app.signals.sort_notes(shown, [{"id": key.removeprefix("line:"), "kind": kind, "words": text, "by": by} for key in shown], NOW)


async def test_a_picked_line_is_nothing_until_it_is_sorted(app, local):
    local.kinds = [{"line": 1, "kind": "decision"}, {"line": 2, "kind": "todo"}, {"line": 3, "kind": "promise"}, {"line": 9, "kind": "rule"}]
    entry = note("We keep the old oven because it is cheap. It works.", "Order new shelves for the kitchen", "The meeting was moved to eleven",
                 "Bob asks Ann for the garden keys")
    await look(app, notes=[entry])
    assert await app.memory.list_facts() == [] and await rows(app) == []
    shown = await app.signals.note_lines(NOW)
    ids = {line["text"][:5]: key.removeprefix("line:") for key, line in shown.items()}
    assert set(ids) == {"We ke", "Order", "The m"}
    await app.signals.sort_notes(shown, [{"id": ids["We ke"], "kind": "decision", "words": "We keep the old oven because it is cheap"},
                                         {"id": ids["Order"], "kind": "todo", "words": "Order ten new shelves"}, "x"], NOW)
    [fact] = await app.memory.list_facts()
    assert fact["content"] == "garden: We keep the old oven because it is cheap" and fact["ref"]["day"] == "2026-09-15"
    assert await rows(app) == []  # its words aren't in the line
    await look(app, notes=[entry])
    assert local.asked.count("lines") == 1 and await app.signals.note_lines(NOW) == {}


async def test_whoever_is_named_has_to_do_it(app, local):
    await write(app, local, "Bob brings the garden keys on Friday", "promise", by="Bob")
    await write(app, local, "Mia waters the plants on Friday", "promise", by="Mia")
    assert {(r["kind"], r["owner"], r["person"], r["due_at"]) for r in await rows(app)} == {
        ("waiting_on_them", "them", "Bob", "2026-09-18"), ("promised", "me", "", "2026-09-18")}


async def test_private_notes_and_mail_teach_the_memory_nothing(app, local):
    local.open = [asks("We decided on the red one")]
    await look(app, notes=[note("We decided to sell the house next year", private=True)], conversations=[talk(("Ann", "We decided on the red one", 0))])
    assert await app.memory.list_facts() == [] and await app.signals.note_lines(NOW) == {} and "lines" not in local.asked


async def test_the_local_model_puts_no_memory_out_of_use_and_names_the_later_day_last(app, local):
    local.relation = "replaces"
    await write(app, local, "The garden shop opens at nine in the morning", "decision")
    await write(app, local, "The garden shop opens at eight in the morning", "decision", said=NOW - timedelta(days=1))
    await look(app)
    assert [f["state"] for f in await app.memory.list_facts(state="all")] == ["current", "current"]
    [conflict] = await rows(app, where="kind = 'conflict'")
    assert conflict["text"].index("at eight") < conflict["text"].index("at nine")


async def test_a_contradiction_is_kept_and_named(app, local):
    local.relation = "conflicts"
    await write(app, local, "Never water the garden at noon in summer", "rule", said=NOW - timedelta(days=1))
    await write(app, local, "Water the garden at noon in summer today", "decision")
    await look(app)
    [conflict] = await rows(app, where="kind = 'conflict'")
    assert "Never water" in conflict["text"] and all(f["state"] == "current" for f in await app.memory.list_facts())
    await app.memory.supersede(*reversed([int(i) for i in conflict["key"].split(":")[1:]]))
    await look(app)
    assert (await rows(app, where="kind = 'conflict'"))[0]["closed_as"] == "done"


# ---------------------------------------------------------------- a duty learned after what was done about it
def letter(ref: str, text: str, days: int, address="ann@acme.test") -> Event:
    return Event(ref, "mail", "", True, (NOW - timedelta(days=days)).isoformat(), text, "told", address)


async def late_duty(app, local, *events: Event, **more) -> None:
    """The events are seen first; only then a promise given five days ago is read."""
    await look(app, events=list(events))
    assert "same_matter" not in local.asked
    local.open = [asks("I will send the garden plan", "promise", task="send the garden plan")]
    await look(app, conversations=[talk(("Mia", "I will send the garden plan", 5))], **more)


async def test_a_duty_learned_late_finds_what_was_done_before(app, local):
    local.stage, local.settled = ("yes", "told"), "here is the garden plan"
    await late_duty(app, local, letter("mail:z:1", "Hi, here is the garden plan", 1), letter("mail:w:1", "Hi, here is the garden plan", 9))
    [row] = await rows(app)
    assert (row["closed_as"], row["proof"]) == ("done", "here is the garden plan")
    assert ["tamamlandı saydım" in text for text in await told(app)] == [True]  # not that it is still open
    [pair] = await app.store.fetchall("SELECT ref, closed FROM signal_evidence")
    assert (pair["ref"], pair["closed"]) == ("mail:z:1", 1)  # what is older than the promise can't keep it


async def test_late_matching_asks_little_and_only_once(app, local):
    events = [Event(f"commit:{i}", "git", "", True, (NOW - timedelta(hours=i + 1)).isoformat(), f"send the garden plan {i}", "committed") for i in range(9)]
    events += [Event(f"commit:x{i}", "git", "", True, NOW.isoformat(), f"something else entirely {i}", "committed") for i in range(20)]
    local.stage = ("no", "none")
    await late_duty(app, local, *events)
    asked = local.asked.count("same_matter")
    for hour in range(1, 5):
        await look(app, NOW + timedelta(minutes=hour), events=events)
    assert asked == local.asked.count("same_matter") == 3  # the three most alike, never again
    await look(app, NOW + timedelta(minutes=9), events=[Event("commit:new", "git", "", True, NOW.isoformat(), "send the garden plan", "committed")])
    assert local.asked.count("same_matter") == 4


async def test_a_shared_number_needs_no_question(app, local):
    await look(app, events=[Event("commit:1", "git", "garden", True, (NOW - timedelta(days=1)).isoformat(), "fixes #4711", "committed")])
    local.open = [asks("I will look at #4711 tomorrow", "promise", task="look at #4711")]
    await look(app, conversations=[talk(("Mia", "I will look at #4711 tomorrow", 5), project="garden")])
    [pair] = await app.store.fetchall("SELECT how, stage, score FROM signal_evidence")
    assert (pair["how"], pair["stage"], pair["score"]) == ("number", "committed", None) and "same_matter" not in local.asked


async def test_an_event_waits_while_its_meaning_or_the_model_is_missing(app, local):
    local.open = [asks("I will send the garden plan", "promise", task="send the garden plan")]
    await look(app, conversations=[talk(("Mia", "I will send the garden plan", 5))])
    embed, app.llm.embed = app.llm.embed, None  # fails
    e = letter("mail:z:1", "Hi, here is the garden plan", 0)
    await look(app, NOW + timedelta(minutes=1), events=[e])
    assert (await app.signals.report(1000))["waiting"]["links:mail"]["count"] == 1
    app.llm.embed, local.status = embed, 500
    for minute in range(2, 8):
        await look(app, NOW + timedelta(minutes=minute))  # the event itself is out of the source's sight
    local.status, local.stage, local.settled = 200, ("yes", "told"), "here is the garden plan"
    await look(app, NOW + timedelta(minutes=9))
    assert (await rows(app))[0]["closed_as"] == "done"


async def plans(app, local, *tasks: str) -> None:
    for i, task in enumerate(tasks):
        local.open = [asks(f"I will {task}", "promise", task=task)]
        await look(app, conversations=[talk(("Mia", f"I will {task}", 5), key=f"mail:p{i}")])
    assert len(await rows(app)) == len(tasks)
    local.open = []


async def test_when_the_most_alike_is_another_matter_the_next_one_is_tried(app, local):
    await plans(app, local, "send the garden plan", "send the garden plan drawing")
    # the drawing resembles it more, but is another matter
    local.other, local.stage, local.settled = "Duty: send the garden plan drawing\n", ("yes", "told"), "here is the garden plan"
    await look(app, NOW + timedelta(minutes=1), events=[letter("mail:z:1", "Hi, here is the garden plan", 0)])
    await look(app, NOW + timedelta(minutes=2))
    pairs = {r["key"].split(":")[1]: (r["linked"], r["closed"]) for r in await app.store.fetchall("SELECT * FROM signal_evidence")}
    assert pairs == {"p1": (0, 0), "p0": (1, 1)}
    assert {r["text"]: r["closed_as"] for r in await rows(app)} == {"send the garden plan drawing": None, "send the garden plan": "done"}


async def test_one_event_costs_three_questions_at_most(app, local):
    await plans(app, local, *(f"send the garden plan {w}" for w in ("a", "b", "c", "d", "e")))
    local.stage = ("no", "none")
    before = local.asked.count("same_matter")
    for minute in range(1, 6):
        await look(app, NOW + timedelta(minutes=minute), events=[letter("mail:z:1", "here is the garden plan", 0)])
    assert local.asked.count("same_matter") - before == 3
    assert not [k for k in (await app.signals.report(1000))["waiting"] if k.startswith("links")]


async def test_once_it_fits_no_other_duty_is_asked_about(app, local):
    await plans(app, local, "send the garden plan", "send the garden plan drawing")
    local.stage = ("yes", "told")
    for minute in range(1, 4):
        await look(app, NOW + timedelta(minutes=minute), events=[letter("mail:z:1", "here is the garden plan", 0)])
    assert local.asked.count("same_matter") == 1


# ---------------------------------------------------------------- what was closed without the user
async def test_every_closing_is_kept_with_its_proof_and_the_share_of_wrong_ones(app, local):
    await plans(app, local, "send the garden plan", "water the flowers", "call uncle Bob")
    local.settled = "the flowers are watered"
    first = ("Mia", "I will water the flowers", 5)
    await look(app, conversations=[talk(first, ("Mia", "Done, the flowers are watered", 0), key="mail:p1")])
    local.stage, local.settled = ("yes", "told"), "here is the garden plan"
    await look(app, NOW + timedelta(minutes=1), events=[letter("mail:z:1", "Hi, here is the garden plan", 0)])
    await app.signals.close_duty((await rows(app, where="closed_at IS NULL"))[0]["key"])
    await app.signals._store([signal("s")], NOW)
    await look(app, NOW + timedelta(minutes=2), over={"s": ("done", "Odoo: done")})
    found = {c["by"]: c for c in await app.signals.closings(1000)}
    assert set(found) == {"reply", "link", "source"}  # not what the user closed
    assert found["reply"]["proof"] == "the flowers are watered" and found["reply"]["shown_at"] == NOW.isoformat()
    assert found["link"]["event"] == "Hi, here is the garden plan" and found["link"]["score"] >= 0.45
    numbers = (await app.signals.report(1000))["closings"]
    assert numbers["by_models"] == {"closed": 2, "right": 0, "wrong": 0, "withdrawn": 0, "unanswered": 2, "wrong_share": None}
    assert numbers["user"]["closed"] == 1 and numbers["source"]["closed"] == 1
    assert await app.signals.judge_closing(found["reply"]["id"], True) and await app.signals.judge_closing(found["link"]["id"], False)
    numbers = (await app.signals.report(1000))["closings"]
    assert numbers["by_models"] == {"closed": 2, "right": 1, "wrong": 1, "withdrawn": 0, "unanswered": 0, "wrong_share": 0.5}
    assert [r["text"] for r in await rows(app, where="closed_at IS NULL")] == ["send the garden plan"]
    # open again, closed by the user since: the old answer must not open it once more
    [again] = [r["key"] for r in await rows(app, where="closed_at IS NULL")]
    await app.signals.close_duty(again)
    await app.signals.judge_closing(found["link"]["id"], False)
    assert await rows(app, where="closed_at IS NULL") == [] and not await app.signals.judge_closing(999, True)


async def test_a_closing_from_an_earlier_version_is_taken_over(app, local):
    local.stage, local.settled = ("yes", "told"), "here is the garden plan"
    await late_duty(app, local, letter("mail:z:1", "Hi, here is the garden plan", 1))
    await app.store.execute("DELETE FROM signal_closings")
    for _ in range(2):
        await app.signals._upgrade()
    [c] = await app.signals.closings(1000)
    assert (c["by"], c["proof"], c["right"]) == ("link", "here is the garden plan", None)


async def test_the_report_says_what_is_stored(app, local):
    app.config.signals.judgements_per_day = 0
    await look(app, notes=[note("Order new shelves for the kitchen today")], events=[letter("mail:z:1", "Hi, here is the garden plan", 0)])
    storage = (await app.signals.report(1))["storage"]
    assert storage["not_processed"]["to_read"]["rows"] == 1 and storage["not_processed"]["to_read"]["kb"] > 0
    assert storage["kept"]["events"]["rows"] == 2 and storage["kept"]["events"]["vectors_kb"] > 0
    assert storage["files_mb"]["database"] > 0 and {"folders", "memories", "duties"} <= set(storage["kept"])


# ---------------------------------------------------------------- "I'll do it" is no "done"
@pytest.mark.parametrize(("says", "closed"), [("done", True), ("cancelled", True), ("doing", False), ("will_do", False), ("none", False)])
async def test_only_what_is_finished_ends_a_duty(app, local, says, closed):
    await open_promise(app, local)
    local.open, local.settled, local.says = [], "the plan", says
    await look(app, NOW + timedelta(minutes=1), conversations=[talk(("Mia", "I will send the plan", 5), ("Mia", "About the plan, see below", 0))])
    assert bool((await rows(app))[0]["closed_at"]) is closed


async def test_a_mail_that_only_plans_ends_nothing_and_is_no_step_of_telling(app, local):
    await plans(app, local, "send the garden plan")
    local.stage, local.settled = ("yes", "planned"), "here is the garden plan"
    await look(app, NOW + timedelta(minutes=1), events=[letter("mail:z:1", "Hi, here is the garden plan", 0)])
    [pair] = await app.store.fetchall("SELECT * FROM signal_evidence")
    assert (pair["linked"], pair["stage"], pair["closed"]) == (1, "planned", 0) and (await rows(app))[0]["closed_at"] is None


async def test_a_mail_cannot_end_a_duty_and_promise_it_again(app, local):
    """First the mail ends the older duty, then it is read and holds the promise: the two decisions are compared."""
    await plans(app, local, "send the garden plan")
    text = "I will send the garden plan soon"
    local.stage, local.settled = ("yes", "told"), text
    await look(app, NOW + timedelta(minutes=1), events=[letter("mail:z:1", text, 0)])
    assert (await rows(app))[0]["closed_as"] == "done"
    local.open = [asks(text, "promise", task="send the garden plan soon")]
    await look(app, NOW + timedelta(minutes=2), conversations=[talk(("Mia", text, 0), key="mail:z")])
    await look(app, NOW + timedelta(minutes=3))
    assert [r["closed_at"] for r in await rows(app)] == [None, None]
    [closing] = await app.signals.closings(1000)
    assert closing["withdrawn"] and closing["right"] is None and closing["open_again"]  # not the user's word
    numbers = (await app.signals.report(1000))["closings"]["by_models"]
    assert (numbers["withdrawn"], numbers["unanswered"], numbers["wrong_share"]) == (1, 0, None)


async def test_a_new_promise_known_first_holds_the_closing_back(app, local):
    await plans(app, local, "send the garden plan")
    text = "I will send the garden plan soon"
    local.open = [asks(text, "promise", task="send the garden plan soon")]
    await look(app, NOW + timedelta(minutes=1), conversations=[talk(("Mia", text, 0), key="mail:z")])
    local.open, local.stage, local.settled = [], ("yes", "told"), text
    await look(app, NOW + timedelta(minutes=2), events=[letter("mail:q:1", text, 0)])
    assert [r["closed_at"] for r in await rows(app)] == [None, None] and await app.signals.closings(1000) == []


async def test_another_promise_in_the_same_mail_changes_nothing(app, local):
    await plans(app, local, "send the garden plan")
    local.stage, local.settled = ("yes", "told"), "here is the garden plan"
    await look(app, NOW + timedelta(minutes=1), events=[letter("mail:z:1", "Hi, here is the garden plan. I will call Bob", 0)])
    local.open, local.stage = [asks("I will call Bob", "promise", task="phone uncle Bob")], ("no", "none")
    await look(app, NOW + timedelta(minutes=2), conversations=[talk(("Mia", "I will call Bob", 0), key="mail:z")])
    asked = len(local.asked)
    for minute in (3, 4):
        await look(app, NOW + timedelta(minutes=minute))
    assert (await rows(app))[0]["closed_as"] == "done" and len(local.asked) - asked <= 1  # compared once, not at every look


# ---------------------------------------------------------------- what the sources cover
def work_folder(tmp_path, **files: str) -> Projects:
    for name, text in files.items():
        path = tmp_path / name.replace("__", "/")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.with_suffix(".md").write_text(text)
        os.utime(path.with_suffix(".md"), (time.time() - 3600,) * 2)
    return Projects([str(tmp_path)], ["garden"], [])


def test_journals_are_counted_and_read_once(tmp_path):
    today = date.today()
    text = f"## {today} Beds\n- We use lime for the beds from now on\n\n## 2020-01-01 Old\n- Something long forgotten and done\n"
    projects, known = work_folder(tmp_path, garden__JOURNAL=text, secret__journal=text, garden__old__journal=text), {}
    os.utime(tmp_path / "garden/old/journal.md", (0, 0))
    found = readers.journals(projects, ["journal.md"], today, 7, known=known)
    files, lines = found.coverage["journal"], found.coverage["journal_lines"]
    assert (files.done, dict(files.filtered), files.failed) == (2, {"untouched_for_long": 1}, 0)
    assert len(lines.keys) == 1 and dict(lines.filtered) == {"private": 1}
    known[tmp_path / "garden/JOURNAL.md"][1].clear()  # not read again while it stays the same
    assert len(readers.journals(projects, ["journal.md"], today, 7, known=known).notes) == 1


def test_a_note_changed_weeks_ago_still_tells_its_day(tmp_path):
    db, today = tmp_path / "joplin.sqlite", date.today()
    con = sqlite3.connect(db)
    con.executescript("CREATE TABLE folders(id, title); CREATE TABLE notes(id, title, body, parent_id, user_updated_time, user_created_time, is_todo, todo_due, todo_completed,"
                      " deleted_time, encryption_applied); CREATE TABLE note_resources(note_id, resource_id, is_associated); CREATE TABLE resources(id, ocr_text, encryption_applied);")
    con.executemany("INSERT INTO folders VALUES(?,?)", [("1", "Garden"), ("2", "Diary")])
    old, soon, far = (time.time() - 20 * 86400) * 1000, (time.time() + 2 * 86400) * 1000, (time.time() - 300 * 86400) * 1000
    line = f"Deadline {today + timedelta(days=3)} for the order of seeds\n\nOnly some thoughts about the colours"
    con.executemany("INSERT INTO notes VALUES(?,?,?,?,?,?,?,?,?,0,0)", [
        ("a", "Plan", line, "1", old, old, 0, 0, 0), ("b", "Mine", "x", "2", old, old, 0, 0, 0), ("c", "Water the beds", "", "1", far, far, 1, soon, 0),
        ("d", "Mow", line, "1", old, old, 1, soon, old), ("e", "Secret wish", "", "2", old, old, 1, 0, 0)])
    con.commit()
    (tmp_path / "work/garden").mkdir(parents=True)
    found = readers.joplin(Projects([str(tmp_path / "work")], ["garden"], []), str(db), ["garden"], lambda kind, **f: f"{kind} {f['line']}", NOW, today, 7, {"joplin:d", "joplin:gone"})
    assert [(n.project, [line.text[:8] for line in n.lines]) for n in found.notes] == [("garden", ["Deadline"])]  # what a finished to-do says is over
    assert found.coverage["joplin"].done == 1 and dict(found.coverage["joplin"].filtered) == {"other_notebook": 1}
    assert [(s.key, s.kind, s.text, s.private, s.due_at) for s in found.signals] == [  # open for as long as it is, however long nobody touched it
        ("joplin:e", "open_task", "open_task Secret wish", True, None), ("joplin:c", "due_task", "due_task Water the beds", False, (today + timedelta(days=2)).isoformat())]
    assert {k: how for k, (how, _) in found.over.items()} == {"joplin:d": "done", "joplin:gone": "gone"}


def task(number: int, name: str, **more) -> dict:
    return {"id": number, "project": "House", "task": name, "text": "", "stage": "", "state": "01_in_progress", "due": "", "starred": False,
            "created": "2026-06-01T10:00:00+00:00", "changed": "2026-06-01T10:00:00+00:00"} | more


def odoo(monkeypatch, tasks: list[dict], known: set[str] = frozenset()) -> Found:
    monkeypatch.setattr(readers.work, "odoo_tasks", lambda *_a, **_k: (tasks, 0))
    return readers.odoo_tasks(Projects([], [], []), "db", ["house"], lambda kind, **f: f"{kind} {f}", NOW, NOW.date(), 7, known)


def test_open_tasks_count_without_a_day(monkeypatch):
    tasks = [task(1, "Paint"), task(2, "Roof", starred=True, changed=NOW.isoformat()), task(3, "Tax", due="2026-09-16"), task(4, "Bank", project="Money"), task(5, "Sold", state="1_done")]
    found = odoo(monkeypatch, tasks, {"odoo:db:1", "odoo:db:5", "odoo:db:6"})
    by = {s.fields["subject"]: s for s in found.signals}
    assert {n: s.kind for n, s in by.items()} == {"Paint": "open_task", "Roof": "open_task", "Tax": "due_task", "Bank": "open_task"}
    assert by["Tax"].value > by["Roof"].value > by["Paint"].value and by["Roof"].value < 0.85  # never told at once without a day
    assert by["Bank"].private and not by["Paint"].private and by["Paint"].since == "2026-06-01T10:00:00+00:00" and by["Paint"].due_at is None
    assert {k: how for k, (how, _) in found.over.items()} == {"odoo:db:5": "done", "odoo:db:6": "gone"} and found.coverage["odoo"].done == 4


def test_a_task_is_known_by_its_record_not_by_its_name(monkeypatch):
    twins = odoo(monkeypatch, [task(1, "Call back"), task(2, "Call back"), task(3, "Call back", state="1_done")])
    assert [s.key for s in twins.signals] == ["odoo:db:1", "odoo:db:2"] and list(twins.over) == ["odoo:db:3"]
    renamed = odoo(monkeypatch, [task(1, "Call the roofer back", project="Garden")], {"odoo:db:1"})
    assert [s.key for s in renamed.signals] == ["odoo:db:1"] and not renamed.over


async def test_tasks_kept_under_their_name_keep_all_that_hangs_on_them(app, local, monkeypatch):
    def by_name(name: str) -> str:
        return f"task-due:{readers._hash('House', name)}"
    await look(app, signals=[signal(by_name(n), kind="open_task", text=n, value=0.5, since=day) for n, day in (("Roof", "2026-06-02T10:00:00+00:00"), ("Gone", "2026-06-01T10:00:00+00:00"))])
    roof, store = by_name("Roof"), app.store
    await store.execute("INSERT INTO signal_evidence(key, ref, source, at, stage, line, private, related) VALUES(?, 'commit:1', 'git', 'x', 'built', 'x', 0, 1)", (roof,))
    await store.execute("INSERT INTO signal_closings(key, at, how, by, proof, right) VALUES(?, 'x', 'done', 'link', 'x', 0)", (roof,))
    await store.execute("INSERT INTO links(a, b, relation, origin, at) VALUES('document:1', ?, 'asks_for', 'user', 'x')", (f"duty:{roof}",))
    found = odoo(monkeypatch, [task(1, "Roof"), task(2, "Roof", created="2026-06-02T10:00:00+00:00")], {roof, by_name("Gone")})
    await look(app, NOW + timedelta(minutes=1), signals=found.signals, over=found.over, renamed=found.renamed)
    now = {r["key"]: r["closed_as"] for r in await rows(app)}
    assert now == {"odoo:db:2": None, "odoo:db:1": None, by_name("Gone"): "gone"}  # of two with one name, the one that began when the kept one did
    for table in ("signal_evidence", "signal_closings"):
        assert [r["key"] for r in await store.fetchall(f"SELECT key FROM {table} WHERE key LIKE 'odoo:%'")] == ["odoo:db:2"]
    assert (await store.fetchone("SELECT b FROM links"))["b"] == "duty:odoo:db:2"
    await look(app, NOW + timedelta(minutes=2), signals=found.signals, over=found.over, renamed=found.renamed)  # and once is enough
    assert len(await rows(app)) == 3


async def test_an_open_task_is_shown_with_its_age_and_only_odoo_ends_it(app, local):
    await look(app, signals=[signal("task-due:1", kind="open_task", text="Send the garden plan", value=0.5, since="2026-06-01T10:00:00+00:00")])
    local.stage, local.settled = ("yes", "live"), "send the garden plan is done"
    await look(app, NOW + timedelta(minutes=1), events=[Event("line:x", "journal", "garden", False, NOW.isoformat(), "send the garden plan is done")],
               signals=[signal("task-due:1", kind="open_task", text="Send the garden plan", value=0.5, since="2026-06-01T10:00:00+00:00")])
    [task] = await rows(app)
    assert task["closed_at"] is None and task["since"].startswith("2026-06-01")
    assert (await app.store.fetchone("SELECT stage FROM signal_evidence"))["stage"] == "live"
    await look(app, NOW + timedelta(minutes=2), over={"task-due:1": ("done", "Odoo: done")})
    assert (await rows(app))[0]["closed_as"] == "done"
    again = signal("task-due:1", kind="open_task", text="Send the garden plan", value=0.5, since="2026-06-01T10:00:00+00:00")
    await look(app, NOW + timedelta(minutes=3), signals=[again])  # put back to open there
    assert (await rows(app))[0]["closed_at"] is None
    await app.signals.close_duty("task-due:1", "done", asked=True)
    await look(app, NOW + timedelta(minutes=4), signals=[again])  # the user's own word stands
    assert (await rows(app))[0]["closed_as"] == "done"


async def test_the_report_shows_what_each_source_covers(app, local):
    app.config.signals.judgements_per_day = 0
    talks = [talk(("Ann", "Letter", 0), key=f"mail:{i}") for i in range(3)]
    cover = readers.Cover("conversation", {t.key for t in talks} | {"mail:read"}, filtered=Counter(newsletter=4), failed=1, days=14)
    await look(app, conversations=talks, coverage={"mail": cover})
    await app.store.execute("UPDATE signal_waiting SET tries = 3 WHERE key = 'mail:0'")
    await look(app, conversations=talks, coverage={"mail": cover})
    seen = (await app.signals.report(1))["coverage"]["mail"]
    assert {k: seen[k] for k in ("seen", "read", "waiting", "failed", "read_share")} == {"seen": 9, "read": 1, "waiting": 2, "failed": 2, "read_share": 0.2}
    assert seen["filtered"] == {"newsletter": 4} and seen["seen"] == seen["read"] + seen["waiting"] + seen["failed"] + 4


async def test_after_a_break_the_days_between_are_read(app, tmp_path, monkeypatch):
    app.config.worklog.enabled, app.config.worklog.roots = True, [str(tmp_path)]
    app.config.worklog.claude_code_dir, app.config.worklog.herdr = str(tmp_path), False
    asked = {}
    monkeypatch.setattr(readers, "journals", lambda _p, _n, _t, _w, days, _k: asked.update(journal=days) or Found())
    monkeypatch.setattr(readers, "repositories", lambda _p, _s, _n, days: asked.update(git=days) or Found())
    monkeypatch.setattr(readers, "coding", lambda *a: asked.update(claude_code=a[-1]) or Found())
    now = datetime.now(UTC)
    await app.signals._read(now)
    assert asked == {"journal": 2, "git": 2, "claude_code": 5}
    await app.store.execute("UPDATE signal_counts SET day = ?", ((now - timedelta(days=9)).date().isoformat(),))
    await app.signals._read(now)
    assert asked == {"journal": 9, "git": 9, "claude_code": 9}
    await app.signals._read(now)
    assert asked["journal"] == 2


# ---------------------------------------------------------------- nothing starves, nothing gets lost
async def test_much_mail_does_not_keep_the_rest_waiting(app, local):
    await write(app, local, "Never water the garden at noon in summer", "rule", said=NOW - timedelta(days=1))
    await write(app, local, "Water the garden at noon in summer today", "decision")
    await app.store.execute("DELETE FROM signal_counts")
    local.asked.clear()
    local.kinds = []
    talks = [talk(("Ann", f"Letter {i}", 0), key=f"mail:{i}") for i in range(200)]
    entry = note("Order new shelves for the kitchen today")
    e = Event("commit:1", "git", "", True, NOW.isoformat(), "fix the plan export", "committed")
    await app.signals._store([], NOW)
    await app.store.execute("UPDATE signals SET done_when = 'none'")
    await look(app, conversations=talks, notes=[entry], events=[e])
    assert {"summary", "relation", "lines"} <= set(local.asked) and len(local.asked) == 4
    for i in range(1, 40):
        more = [note(f"Another line about the kitchen number {i}")]
        await look(app, NOW + timedelta(minutes=i), conversations=talks, notes=more)
    asked = (await app.signals.report(1000))["asked_for"]
    assert sum(asked.values()) == 50  # the day's limit for reading holds
    assert asked["notes"] >= 12 and asked["mail"] >= 30  # every new line was read on the way, one a look


async def test_events_about_nothing_open_need_no_turn(app, local):
    local.open = [asks("I will send the garden plan", "promise", task="send the garden plan")]
    await look(app, conversations=[talk(("Mia", "I will send the garden plan", 5))])
    local.open = []
    await app.store.execute("INSERT OR REPLACE INTO signal_counts VALUES('2026-09-15', 'asked:links', 40)")  # it had its share
    events = [Event(f"commit:{i}", "git", "", True, NOW.isoformat(), f"something else entirely {i}", "committed") for i in range(9)]
    talks = [talk(("Ann", f"Letter {i}", 0), key=f"mail:{i}") for i in range(9)]
    await look(app, NOW + timedelta(minutes=1), conversations=talks, events=[*events, letter("mail:z:1", "Hi, here is the garden plan", 0)])
    assert "same_matter" not in local.asked
    waiting = (await app.signals.report(1000))["waiting"]
    assert "links:git" not in waiting and waiting["links:mail"]["count"] == 1  # only this one needs a question


async def test_what_the_limit_left_out_is_read_later_whatever_its_age(app, local):
    app.config.signals.judgements_per_day = 2
    local.kinds = [{"line": 1, "kind": "todo"}]
    await look(app, conversations=[talk(("Ann", "Letter", 0)), talk(("Bob", "Older letter", 1), key="mail:u")])
    entry = note("Order new shelves for the kitchen today")
    await look(app, notes=[entry], conversations=[talk(("Bob", "Older letter", 1), key="mail:u")])
    waiting = (await app.signals.report(1000))["waiting"]
    assert waiting["journal"]["count"] == 1 and len(local.asked) == 2
    later = NOW + timedelta(days=9)  # the line is no longer among the new ones
    await look(app, later, notes=[])
    assert [line["text"] for line in (await app.signals.note_lines(later)).values()] == ["Order new shelves for the kitchen today"]
    delay = (await app.signals.report(1000))["delays"]["journal"]
    assert delay == {"done": 1, "mean_hours": 216.0, "longest_hours": 216.0}


async def test_a_line_that_was_corrected_is_not_learned(app, local):
    app.config.signals.judgements_per_day = 0
    await look(app, notes=[note("Order new shelves for the kitchen today", "The old oven stays in the kitchen")])
    await look(app, notes=[note("Order no shelves for the kitchen today", "The old oven stays in the kitchen")])
    texts = {json.loads(r["item"])["text"] for r in await app.store.fetchall("SELECT item FROM signal_waiting")}
    assert texts == {"Order no shelves for the kitchen today", "The old oven stays in the kitchen"}
    await look(app, notes=[])  # the file was left out or can't be read
    assert len(await app.store.fetchall("SELECT 1 FROM signal_waiting")) == 2


async def test_mail_is_kept_while_its_source_is_silent_and_dropped_when_it_is_gone(app, local):
    app.config.signals.judgements_per_day = 0
    await look(app, conversations=[talk(("Ann", "Letter", 0))])
    empty = Found()

    async def unread(_now):
        return empty, {"mail": "TimeoutError"}

    app.signals._read = unread
    await app.signals.look(NOW)
    assert (await app.signals.report(1000))["waiting"]["mail"]["count"] == 1
    await look(app)  # read, and the conversation isn't there: deleted
    report = await app.signals.report(1000)
    assert "mail" not in report["waiting"] and report["withdrawn"] == {"mail": 1}


def test_an_old_conversation_is_fetched_while_it_waits():
    box = Box([mail("Ann <ann@acme.test>", ME, "Offer", NOW - timedelta(days=25), "1")], {"1": "Can you send the plan?"})
    [thread] = box.threads(30)[0]
    for waiting, read in ((set(), 0), ({readers._mail_key(thread)}, 1)):
        found = readers.mail(lambda text: "", box, 30, "Mia", waiting, NOW)
        assert (len(found.conversations), len(found.events)) == (read, 1)  # what it says can settle something either way


async def test_a_model_that_is_away_costs_nothing_and_loses_nothing(app, local):
    local.status = 500
    for minute in range(8):
        await look(app, NOW + timedelta(minutes=minute), conversations=[talk(("Ann", "Letter", 0))])
    report = await app.signals.report(1000)
    assert report["judged_locally"]["judged"] == 0 and report["judged_locally"]["model_away"] == 8
    assert report["waiting"]["mail"]["failing"] == 0
    local.status = 200
    await look(app, NOW + timedelta(minutes=9), conversations=[talk(("Ann", "Letter", 0))])
    assert "mail" not in (await app.signals.report(1000))["waiting"]


async def test_one_unreadable_letter_does_not_block_the_others(app, local):
    bad, good = talk(("Ann", "Broken letter", 0), key="mail:bad"), talk(("Bob", "Fine letter", 1), key="mail:good")
    local.broken = "Broken letter"
    for minute in range(6):
        await look(app, NOW + timedelta(minutes=minute), conversations=[bad, good])
    waiting = (await app.signals.report(1000))["waiting"]["mail"]
    assert (waiting["count"], waiting["failing"]) == (1, 1) and sum("Broken" in t for t in local.texts) == 3
    await look(app, NOW + timedelta(days=2), conversations=[bad, good])
    assert sum("Broken" in t for t in local.texts) == 4  # once a day from then on


# ---------------------------------------------------------------- was the link right?
async def test_a_wrong_link_is_undone_and_measured(app, local):
    local.stage, local.settled = ("yes", "told"), "here is the garden plan"
    await late_duty(app, local, letter("mail:z:1", "Hi, here is the garden plan", 1))
    assert (await rows(app))[0]["closed_as"] == "done"
    links = (await app.signals.report(1000))["links"]["meaning"]
    assert (links["linked"], links["closed"], links["right_share"]) == (1, 1, None)  # no answer yet: no share
    [pair] = await app.signals.links(1000)
    assert pair["closed"] and pair["private"] and pair["related"] is None
    assert await app.signals.judge_link(pair["key"], pair["ref"], False, now=NOW) is True
    [row] = await rows(app)
    assert row["closed_at"] is None and row["next_check"][:10] == "2026-09-16"
    asked = len(local.asked)
    await look(app, NOW + timedelta(minutes=5))
    assert len(local.asked) == asked and (await rows(app))[0]["closed_at"] is None  # the same pair isn't tried again
    report = await app.signals.report(1000)
    assert report["links"]["meaning"]["wrong"] == 1 and report["links"]["meaning"]["right_share"] == 0.0
    assert report["duties"]["closed_by_mistake"] == 1
    assert await app.signals.judge_link("nothing", "here", True) is None


async def test_a_step_the_user_calls_wrong_no_longer_counts(app, local):
    await write(app, local, "Fix the plan export for the garden", "todo")
    local.stage = ("yes", "tested")
    await look(app, NOW + timedelta(days=1), events=[Event("commit:1", "git", "garden", False, (NOW + timedelta(hours=9)).isoformat(),
                                                           "Fix the plan export for the garden", "committed")])
    [duty] = await app.signals.shared()
    assert duty["progress"] == ["2026-09-15 committed (git)"]
    await app.signals.judge_link(duty["key"], "commit:1", False)
    assert "progress" not in (await app.signals.shared())[0]
    await app.signals.judge_link(duty["key"], "commit:1", True)
    assert "progress" in (await app.signals.shared())[0]


async def test_the_question_about_a_link_comes_last_once_a_day_and_quotes_no_mail(app, local):
    local.stage, local.settled = ("yes", "told"), "here is the garden plan"
    await late_duty(app, local, letter("mail:z:1", "Hi, here is the garden plan", 1), signals=[signal("a")])
    await look(app, NOW + timedelta(minutes=5))
    await look(app, NOW + timedelta(minutes=9))
    texts = await told(app)
    assert len(texts) == 2 and texts[0] == "Text a"
    assert "Ann ile yazışmandaki 14 Eylül Pazartesi tarihli posta" in texts[1] and "here is" not in texts[1]
    app.config.signals.link_checks_per_day = 0
    assert await look(app, NOW + timedelta(days=1)) is None


# ---------------------------------------------------------------- telling
async def test_a_mail_is_told_in_the_users_language_and_never_as_written(app, local):
    local.open = [asks("Kannst du mir bitte den Plan bis 16.09. schicken", deadline="2026-09-16")]
    local.languages = ["English", "Turkish"]
    await look(app, conversations=[talk(("Ann", "Kannst du mir bitte den Plan bis 16.09. schicken?", 5))])
    row = await app.store.fetchone("SELECT payload FROM proactive_suggestions")
    s = json.loads(row["payload"])["suggestion"]
    assert s["description"] == "Ann senden bunu bekliyor: Ann'e planı gönder. Tarihi 16 Eylül Çarşamba."
    assert "Kannst" not in row["payload"] and "Kaynak: posta" in s["reasoning"]


@pytest.mark.parametrize("spoken", ["English", "German", "mixed"])
async def test_a_translation_in_the_wrong_language_is_not_told(app, local, spoken):
    local.open, local.languages = [asks("Send me the plan")], ["English", spoken] * 5
    for _ in range(5):
        assert await look(app, conversations=[talk(("Ann", "Send me the plan", 5))]) is None
    assert await told(app) == [] and local.asked.count("language") == 6  # three tries


@pytest.mark.parametrize("off", ["translator", "language", "questions"])
async def test_a_notice_waits_while_nothing_can_word_it_and_is_told_afterwards(app, local, monkeypatch, off):
    allowed, said = app.signals._allowed, [talk(("Ann", "Send me the plan", 5))]

    async def only_reading(now, reading=False):
        return reading and await allowed(now, reading)

    local.open, local.off = [asks("Send me the plan")], off
    if off == "questions":
        monkeypatch.setattr(app.signals, "_allowed", only_reading)
    for i in range(7):  # two hours, and more often than a wording is tried
        local.languages = ["English", "Turkish"]
        assert await look(app, NOW + timedelta(minutes=20 * i), conversations=said) is None
    assert local.asked.count("language") == {"translator": 3, "language": 3, "questions": 0}[off]  # once an hour, not at every look
    local.off, local.languages = "", ["English", "Turkish"]
    monkeypatch.setattr(app.signals, "_allowed", allowed)
    assert await look(app, NOW + timedelta(hours=4), conversations=said)
    assert len(await told(app)) == 1


async def test_a_copied_text_is_not_told(app, local):
    text = "Kannst du mir bitte den Plan bis 16.09. schicken"
    local.open, local.translation, local.languages = [asks(text)], text + "!", ["English"]
    assert await look(app, conversations=[talk(("Ann", text, 5))]) is None and await told(app) == []


async def test_models_elsewhere_are_refused(app, local):
    app.config.signals.translator_url, local.languages = "https://elsewhere.example", ["English"]
    local.open = [asks("Send me the plan")]
    assert await look(app, conversations=[talk(("Ann", "Send me the plan", 5))]) is None  # nothing is mocked there
    app.config.models.providers["ollama"].api_base = "https://elsewhere.example"
    with pytest.raises(Unavailable):
        app.signals._ollama()


async def test_a_promise_is_told_when_its_time_comes(app, local):
    local.open = [asks("I will send the plan on Friday", "promise", deadline="2026-09-18")]
    c = talk(("Mia", "I will send the plan on Friday", 0))
    assert await look(app, conversations=[c]) is None
    assert await look(app, NOW + timedelta(days=1), conversations=[c]) is None
    assert await look(app, NOW + timedelta(days=2), conversations=[c])
    assert "söz verdin" in (await told(app))[0]
    assert await look(app, NOW + timedelta(days=2, hours=2), conversations=[c]) is None


async def test_signals_are_told_one_at_a_time_and_once(app):
    async def tell(found, minutes):
        return await look(app, NOW + timedelta(minutes=minutes), signals=found)

    three = [signal("a"), signal("b", value=0.95), signal("c", value=0.8)]
    assert await tell(three, 0) == "b"
    assert await tell(three, 10) is None  # too soon after the last one
    assert await tell(three, 61) == "a"
    assert await tell(three, 130) is None  # a shared one that isn't certain is for the check-in
    app.config.signals.notices_per_day = 2
    assert await tell([signal("a", mark="2")], 200) is None
    app.config.signals.notices_per_day = 3
    assert await tell([signal("a", mark="2")], 200) == "a"  # something new happened to it
    assert app.llm.text_calls == []


async def test_an_unwanted_kind_counts_less(app):
    app.config.signals.gap_minutes = 0
    await look(app, signals=[signal("a")])
    row = await app.store.fetchone("SELECT notification_id FROM proactive_suggestions")
    await app.proactivity.rate(row["notification_id"], "useless")
    assert await look(app, signals=[signal("a", mark="2")]) is None
    app.config.signals.min_value = 0.88
    assert await look(app, signals=[signal("b")]) is None  # 0.90 less 0.04 for the answer


# ---------------------------------------------------------------- what a model elsewhere may see
async def test_private_signals_never_reach_the_check_in(app):
    assert await look(app, signals=[signal("secret", private=True, text="Ann waits"), signal("open", value=0.82, text="Plan is due")]) == "secret"
    row = await app.store.fetchone("SELECT notification_id FROM proactive_suggestions")
    await app.proactivity.rate(row["notification_id"], "useful")
    with pytest.raises(SuggestionError):
        await app.proactivity.act_on_suggestion(row["notification_id"], "approve")
    await app.store.execute("UPDATE signals SET last_seen = ?", (datetime.now(UTC).isoformat(),))
    app.llm.text_replies = ["NO_REPLY"] * 3
    await app.proactivity.heartbeat(NOW, only_new=True)
    sent = json.dumps(app.llm.text_calls, default=str)
    assert "Plan is due" in sent and "Ann waits" not in sent
    await app.store.execute("UPDATE signals SET text = 'Plan is due, 3 hours later' WHERE key = 'open'")
    await app.proactivity.heartbeat(NOW + timedelta(minutes=5), only_new=True)
    assert len(app.llm.text_calls) == 1  # only its wording changed


async def test_what_needs_nobody_is_not_shared(app, local):
    session = {"source": "claude_code", "private": False, "person": "Claude", "turns": True, "project": "garden"}
    await look(app, conversations=[talk(("Mia", "Go", 1), ("Claude", "All done, tests are green.", 1), key="session:1", **session)])
    assert await app.signals.shared() == []
    local.status = 500
    await look(app, conversations=[talk(("Mia", "Go", 1), ("Claude", "Perhaps a question?", 1), key="session:2", **session)])
    assert await app.signals.shared() == []


# ---------------------------------------------------------------- the user's word, the upgrade, measuring
async def test_the_tools_show_everything_to_the_user_and_shared_duties_to_unasked_work(app):
    from sentient.signals.tools import close_duty, open_duties
    from sentient.tools.base import ToolContext

    await app.signals._store([signal("mine"), signal("secret", private=True, text="Ann waits"), signal("own", private=True, text="A task of a project kept back")], datetime.now(UTC))
    await app.store.execute("UPDATE signals SET source = 'mail' WHERE key = 'secret'")
    await app.store.execute("UPDATE signals SET source = 'odoo' WHERE key = 'own'")
    ctx = ToolContext(session_id="s", store=app.store, config=app.config, llm=app.llm, extra={"app": app})
    shown = await open_duties.fn(ctx)
    assert {d["key"] for d in shown["open"]} == {"mine", "secret"} and shown["of"] == 2
    unasked = ToolContext(session_id="s", store=app.store, config=app.config, llm=app.llm, extra={"app": app}, origin="proactive")
    assert [d["key"] for d in (await open_duties.fn(unasked))["open"]] == ["mine"]
    assert "calendar" not in shown  # not connected
    app.config.signals.calendar = app.config.signals.calendar_titles = True
    start = datetime.now(UTC) + timedelta(hours=20)
    for i, (title, private, days) in enumerate([("Shop call", 0, 0), ("Doctor Miller", 1, 1), ("Far away", 0, 30)]):
        await app.store.execute("INSERT INTO signal_meetings(id, start, end, all_day, title, private, people, mark, first_seen) VALUES(?,?,?,0,?,?,?,'1','2026')",
                                (str(i), (start + timedelta(days=days)).isoformat(), (start + timedelta(days=days, hours=1)).isoformat(), title, private, '["ann@acme.test"]'))
    seen = (await open_duties.fn(ctx))["calendar"]
    assert seen[0]["summary"] == "Shop call" and len(seen) == 2 and "Miller" not in str(seen) and "acme" not in str(seen)
    assert (await close_duty.fn(unasked, key="secret"))["ok"] is False and (await close_duty.fn(ctx, key="secret"))["ok"] is True
    assert (await close_duty.fn(ctx, key="own"))["ok"] is False
    assert (await close_duty.fn(ctx, key="mine"))["ok"] is True


async def test_tables_of_an_earlier_version_are_brought_up_to_date(app):
    store = app.store
    for table in ("signals", "signal_verdicts", "signal_evidence"):
        await store.execute(f"DROP TABLE {table}")
    await store.execute("CREATE TABLE signals (key TEXT PRIMARY KEY, kind TEXT NOT NULL, source TEXT NOT NULL, project TEXT NOT NULL DEFAULT '',"
                        " text TEXT NOT NULL, private INTEGER NOT NULL, value REAL NOT NULL, mark TEXT NOT NULL, due_at TEXT, first_seen TEXT NOT NULL,"
                        " last_seen TEXT NOT NULL, told_mark TEXT, told_at TEXT, closed_at TEXT, missed TEXT)")
    await store.execute("CREATE TABLE signal_verdicts (key TEXT PRIMARY KEY, mark TEXT, needs_user INTEGER)")
    for key, kind in (("m", "waiting_on_them"), ("t", "due_task")):
        await store.execute("INSERT INTO signals(key, kind, source, text, private, value, mark, first_seen, last_seen) VALUES(?,?,'x','x',1,0.8,'1','2026','2026')", (key, kind))
    await store.execute("CREATE TABLE signal_evidence (key TEXT, ref TEXT, source TEXT, at TEXT, stage TEXT, line TEXT, private INTEGER, PRIMARY KEY (key, ref))")
    await store.execute("INSERT INTO signal_evidence VALUES('t', 'commit:1', 'git', '2026', 'tested', 'x', 1)")
    await app.signals._upgrade()
    await app.signals._upgrade()
    assert (await store.fetchone("SELECT linked, how FROM signal_evidence"))["linked"] == 1
    assert {r["key"]: r["closed_as"] for r in await rows(app)} == {"m": "gone", "t": None}
    assert "said" in await store.columns("signal_verdicts")


async def test_a_day_that_passed_untold_counts_as_missed(app):
    await look(app, NOW - timedelta(days=2), signals=[signal("a", due_at="2026-09-14", value=0.5), signal("b", due_at="2026-09-20", value=0.5)])
    await look(app)
    assert {r["key"]: bool(r["missed"]) for r in await rows(app)} == {"a": True, "b": False}


async def test_resources_are_sampled_without_a_model(app):
    with respx.mock:
        respx.get("http://localhost:11434/api/ps").respond(json={"models": [{"size_vram": 2**20 * 5}]})
        await app.signals.sample()
        await app.signals.sample()
    use = (await app.signals.report(1))["resources"]
    assert use["samples"] == 2 and use["memory_mb"] > 10 and use["local_models_gpu_mb_highest"] == 5


async def test_a_translation_that_was_cut_off_is_refused():
    from sentient.signals.judge import translate

    with respx.mock:
        respx.post("http://127.0.0.1:1/v1/chat/completions").respond(json={"choices": [{"finish_reason": "length", "message": {"content": "Yarım"}}]})
        async with httpx.AsyncClient() as client:
            with pytest.raises(NotJudged):
                await translate(client, "http://127.0.0.1:1", "Half a sentence", "Turkish")


async def test_what_was_learned_after_its_day_was_not_missed(app, local):
    for key, seen in (("late", NOW), ("known", NOW - timedelta(days=3))):
        await duty(app, key, NOW, due_at=(NOW - timedelta(days=1)).date().isoformat())
        await app.store.execute("UPDATE signals SET first_seen = ?, next_check = '9999' WHERE key = ?", (seen.isoformat(), key))
    await look(app)
    assert {r["key"] for r in await rows(app, where="missed IS NOT NULL")} == {"known"}

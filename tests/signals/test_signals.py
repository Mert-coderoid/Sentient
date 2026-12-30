"""Signals: what is noticed, whose duty it is, when it is over, what never reaches a model elsewhere, and how rarely
it speaks."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta

import httpx
import pytest
import respx

from sentient.proactivity.service import SuggestionError
from sentient.signals import readers
from sentient.signals.dates import due_days, named_days
from sentient.signals.judge import CONVERSATION_CHARS, Message, NotJudged, fit
from sentient.signals.ledger import references
from sentient.signals.readers import Conversation, Event, Found, Line, Mailbox, Note
from sentient.worklog.readers import Unavailable
from tests.signals.conftest import signal

NOW = datetime(2026, 9, 15, 12, tzinfo=UTC)  # a Tuesday
ME = "me@example.com"


def talk(*said: tuple[str, str, int], key="mail:t", **more) -> Conversation:
    """``(who, text, days ago)``, oldest first."""
    messages = [Message(who, who == "Mia", (NOW - timedelta(days=days)).isoformat(), text) for who, text, days in said]
    return Conversation(**{"key": key, "source": "mail", "project": "", "private": True, "messages": messages, "person": "Ann",
                           "address": "ann@acme.test", **more})


def asks(quote: str, kind: str = "request", task: str = "Send Ann the plan", deadline: str = "") -> dict:
    return {"quote": quote, "kind": kind, "task": task, "deadline": deadline}


async def look(app, now=NOW, *, signals=(), over=None, **found) -> str | None:
    """One look at what the sources are said to hold."""
    everything = Found(signals=list(signals), over=over or {}, **found)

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

    def threads(self, days):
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
    assert (await rows(app))[0]["closed_at"]  # the same version doesn't come back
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
    assert (await app.signals.report(1))["duties"]["closed_by_mistake"] == 1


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


async def test_the_later_day_replaces_the_earlier_whatever_was_learned_first(app, local):
    local.relation = "replaces"
    await write(app, local, "The garden shop opens at nine in the morning", "decision")
    await write(app, local, "The garden shop opens at eight in the morning", "decision", said=NOW - timedelta(days=1))
    await look(app)
    state = {f["content"].split("at ")[1][:5]: f["state"] for f in await app.memory.list_facts(state="all")}
    assert state["nine "] == "current" and state["eight"] == "superseded"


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
async def test_the_tools_show_shared_duties_only(app):
    from sentient.signals.tools import close_duty, open_duties
    from sentient.tools.base import ToolContext

    await app.signals._store([signal("mine"), signal("secret", private=True, text="Ann waits")], datetime.now(UTC))
    ctx = ToolContext(session_id="s", store=app.store, config=app.config, llm=app.llm, extra={"app": app})
    shown = await open_duties.fn(ctx)
    assert [d["key"] for d in shown["open"]] == ["mine"] and shown["kept_back"] == 1
    assert (await close_duty.fn(ctx, key="secret"))["ok"] is False
    assert (await close_duty.fn(ctx, key="mine"))["ok"] is True


async def test_tables_of_an_earlier_version_are_brought_up_to_date(app):
    store = app.store
    for table in ("signals", "signal_verdicts"):
        await store.execute(f"DROP TABLE {table}")
    await store.execute("CREATE TABLE signals (key TEXT PRIMARY KEY, kind TEXT NOT NULL, source TEXT NOT NULL, project TEXT NOT NULL DEFAULT '',"
                        " text TEXT NOT NULL, private INTEGER NOT NULL, value REAL NOT NULL, mark TEXT NOT NULL, due_at TEXT, first_seen TEXT NOT NULL,"
                        " last_seen TEXT NOT NULL, told_mark TEXT, told_at TEXT, closed_at TEXT, missed TEXT)")
    await store.execute("CREATE TABLE signal_verdicts (key TEXT PRIMARY KEY, mark TEXT, needs_user INTEGER)")
    for key, kind in (("m", "waiting_on_them"), ("t", "due_task")):
        await store.execute("INSERT INTO signals(key, kind, source, text, private, value, mark, first_seen, last_seen) VALUES(?,?,'x','x',1,0.8,'1','2026','2026')", (key, kind))
    await app.signals._upgrade()
    await app.signals._upgrade()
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

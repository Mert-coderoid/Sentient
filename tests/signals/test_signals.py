"""Signals: what the local rules notice, what never reaches a model, and how rarely they speak."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta

import pytest
import respx

from sentient.app import SentientApp
from sentient.proactivity.service import SuggestionError, judge
from sentient.signals import readers
from sentient.signals.dates import due_days
from sentient.signals.readers import Mailbox, Signal
from sentient.signals.texts import say
from sentient.worklog.readers import Projects, Unavailable
from tests.conftest import FakeProvider

NOW = datetime(2026, 9, 15, 12, tzinfo=UTC)
ME = "me@example.com"


@pytest.fixture
async def app(config):
    config.signals.enabled = True
    config.assistant.timezone, config.proactivity.quiet_hours = "UTC", ""
    a = SentientApp(config, llm=FakeProvider(), enable_background=False)
    await a.start()
    yield a
    await a.stop()


def signal(key="a", **more) -> Signal:
    return Signal(**{"kind": "due", "key": key, "source": "journal", "project": "garden", "text": f"Text {key}", "private": False,
                     "value": 0.9, "mark": "1", **more})


async def told(app) -> list[str]:
    return [r["description"] for r in await app.store.fetchall("SELECT description FROM proactive_suggestions ORDER BY created_at")]


# ---------------------------------------------------------------- dates
@pytest.mark.parametrize(("line", "day"), [
    ("Frist bis 05.01.", date(2027, 1, 5)), ("Son tarih 3 Ocak 2027", date(2027, 1, 3)), ("deadline 2027-01-02", date(2027, 1, 2)),
    ("- Termin am 4. Januar 2027", date(2027, 1, 4)), ("invoice due 31.12.26", date(2026, 12, 31)),
    ("written on 2027-01-02", None), ("deadline 2026-12-01", None), ("deadline 2027-03-01", None), ("version 19.0.1. until", None),
    ("deadline 2027-01-02 cancelled", None), ("bis 31.02.2027", None),
])
def test_due_days(line, day):
    assert [d for d, _ in due_days(line, date(2026, 12, 30), 14)] == ([day] if day else [])


def test_texts_have_every_kind_in_both_languages():
    from sentient.signals import texts

    assert texts._EN.keys() == texts._TR.keys()
    assert "4 Ocak Pazartesi" in say("tr", "due_note", day=date(2027, 1, 4), project="x", line="y")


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
            t["messages"][-1]["body"] = self.bodies.get(t["messages"][-1]["message_id"].strip("<>"), "")
        return threads, ME


def read_mail(app, *args):
    return readers.mail(Projects([], [], ["acme"]), Box(*args), app.config.proactivity.followups,
                        lambda kind, **f: say("en", kind, **f), NOW, NOW.date(), 7)


async def test_mail_that_waits(app):
    old = NOW - timedelta(days=6)
    found = read_mail(app, [
        mail("Ann <ann@acme.test>", ME, "Offer", old, "1"),
        mail("Bob <bob@x.test>", ME, "Lunch", old, "2"), mail(ME, "bob@x.test", "Re: Lunch", old + timedelta(hours=1), "3", "<2>"),
        mail("News <news@x.test>", ME, "Really?", old, "4", extra="List-Unsubscribe: <x>\r\n"),
        mail("Cem <cem@x.test>", ME, "Bilgi", old, "5"),
        mail("Dana <dana@x.test>", ME, "Papers", NOW - timedelta(days=1), "6"),
    ], {"1": "Kannst du mir bitte Bescheid geben?", "3": "Yes!", "5": "Rapor ektedir, iyi günler dilerim size.", "6": "Bitte bis 18.09. schicken."})
    by = {(s.kind, s.value) for s in found}
    assert by == {("waiting_on_you", 0.86), ("waiting_on_you", 0.55), ("due", 0.8)}
    assert all(s.private for s in found)
    assert next(s for s in found if s.value == 0.86).project == "acme"


def test_a_quoted_mail_is_not_the_new_text():
    raw = b"Content-Type: text/plain\r\n\r\nFine.\r\n\r\nAm 1. Mai 2026 um 10:00 schrieb Ann:\r\n> Can you pay by 2026-05-02?\r\n"
    assert readers._body(raw).strip() == "Fine."


async def test_the_local_model_is_asked_once_and_only_on_this_computer(app):
    app.config.signals.mail_model = "small"
    with respx.mock:
        post = respx.post("http://localhost:11434/api/chat").respond(json={"message": {"content": '{"needs_answer": false}'}})
        first = signal("m", kind="waiting_on_you", source="mail", private=True, letter="Thanks?")
        await app.signals._check_mail([first], NOW)
        again = signal("m", kind="waiting_on_you", source="mail", private=True, letter="Thanks?")
        await app.signals._check_mail([again], NOW)
        assert post.call_count == 1 and first.value == again.value == 0.5
        app.config.models.providers["ollama"].api_base = "https://elsewhere.example"
        other = signal("n", mark="2", source="mail", private=True, letter="Can you?")
        await app.signals._check_mail([other], NOW)  # nothing is mocked there: a request would fail loudly
        assert other.value == 0.9
    with pytest.raises(Unavailable):
        app.signals._ollama()


# ---------------------------------------------------------------- storing and telling
async def test_signals_are_told_one_at_a_time_and_once(app):
    s, store = app.signals, app.signals._store
    assert await store([signal("a"), signal("b", value=0.95), signal("c", value=0.8)], {"journal"}, NOW) == 3
    assert await s.tell_next(NOW) == "b"
    assert await s.tell_next(NOW + timedelta(minutes=10)) is None  # too soon after the last one
    assert await s.tell_next(NOW + timedelta(minutes=61)) == "a"
    assert await s.tell_next(NOW + timedelta(minutes=130)) is None  # a shared one that isn't certain is for the check-in
    assert await store([signal("a", mark="2")], {"journal"}, NOW) == 1
    app.config.signals.notices_per_day = 2
    assert await s.tell_next(NOW + timedelta(minutes=200)) is None
    app.config.signals.notices_per_day = 3
    assert await s.tell_next(NOW + timedelta(minutes=200)) == "a"  # something new happened to it
    assert app.llm.text_calls == []


async def test_an_unwanted_signal_stays_quiet_and_its_kind_counts_less(app):
    await app.signals._store([signal("a")], {"journal"}, NOW)
    await app.signals.tell_next(NOW)
    row = await app.store.fetchone("SELECT notification_id FROM proactive_suggestions")
    await app.proactivity.rate(row["notification_id"], "useless")
    await app.signals._store([signal("a", mark="2")], {"journal"}, NOW)
    app.config.signals.gap_minutes = 0
    assert await app.signals.tell_next(NOW + timedelta(hours=2)) is None
    app.config.signals.min_value = 0.88
    await app.signals._store([signal("b", value=0.9)], {"journal"}, NOW)
    assert await app.signals.tell_next(NOW + timedelta(hours=2)) is None  # 0.90 less 0.04 for the answer


async def test_a_source_that_cannot_be_read_closes_nothing(app):
    await app.signals._store([signal("a"), signal("m", source="mail", private=True, value=0.6)], {"journal", "mail"}, NOW)
    await app.signals.tell_next(NOW)
    await app.signals._store([], {"mail"}, NOW)
    closed = {r["key"] for r in await app.store.fetchall("SELECT key FROM signals WHERE closed_at IS NOT NULL")}
    assert closed == {"m"}
    await app.signals._store([], {"journal"}, NOW)
    assert (await app.store.fetchone("SELECT status FROM proactive_suggestions"))["status"] == "replaced"  # solved: no longer shown


async def test_two_sources_about_one_project_support_each_other(app):
    found = [signal("a", private=False), signal("b", source="mail", private=True, value=0.8, project="acme"),
             signal("c", source="git", value=0.7, project="acme-shop")]
    app.signals._connect(Projects([], [], ["acme"]), found, lambda kind, **f: say("en", kind, **f))
    a, b, c = found
    assert (a.value, round(b.value, 2), round(c.value, 2)) == (0.9, 0.86, 0.76)
    assert "In the same project: Text c" in b.text and "also" not in a.text


# ---------------------------------------------------------------- what a model may see
async def test_private_signals_never_reach_the_check_in(app):
    app.config.signals.gap_minutes = 0
    await app.signals._store([signal("secret", source="mail", private=True, text="Ann waits"), signal("open", value=0.82, text="Plan is due")],
                             {"mail", "journal"}, NOW)
    assert await app.signals.tell_next(NOW) == "secret"
    row = await app.store.fetchone("SELECT notification_id FROM proactive_suggestions")
    await app.proactivity.rate(row["notification_id"], "useful")
    with pytest.raises(SuggestionError):
        await app.proactivity.act_on_suggestion(row["notification_id"], "approve")
    app.llm.text_replies = ["NO_REPLY"] * 3
    await app.proactivity.heartbeat(NOW, only_new=True)
    sent = json.dumps(app.llm.text_calls, default=str)
    assert "Plan is due" in sent and "Ann waits" not in sent
    await app.signals._store([signal("open", value=0.83, text="Plan is due, 3 hours later")], {"journal"}, NOW)
    await app.proactivity.heartbeat(NOW + timedelta(minutes=5), only_new=True)
    assert len(app.llm.text_calls) == 1  # only its wording changed


# ---------------------------------------------------------------- judging a check-in's suggestion
def test_a_suggestion_needs_evidence_use_and_news():
    facts = json.dumps({"signals": [{"text": "The offer ends on Friday"}]})
    good = {"evidence": ["offer ends on Friday"], "benefit": 0.9, "novelty": 0.8, "certainty": 0.9}
    assert judge(good, facts) == (0.875, "")
    assert "supports" in judge({**good, "evidence": ["offer ends on Monday"]}, facts)[1]
    assert "supports" in judge({**good, "evidence": ["the"]}, facts)[1]
    assert "supports" in judge({"confidence_score": 1}, facts)[1]
    assert "little" in judge({**good, "benefit": 0.3}, facts)[1]
    assert "know" in judge({**good, "novelty": 0.1}, facts)[1]


async def test_a_check_in_learns_from_answers_and_does_not_repeat(app):
    def reply(text: str, **more) -> str:
        return json.dumps({"actionable": True, "suggestion_description": text, "suggestion_type_description": "nudge", "reasoning": "r",
                           "evidence": ["Plan is due on Friday"], "benefit": 0.9, "novelty": 0.9, "certainty": 0.9, **more})

    pro, llm, start = app.proactivity, app.llm, datetime.now(UTC)
    pro.standardize_type = lambda text: _value("nudge")
    await app.signals._store([signal("p", value=0.8, text="Plan is due on Friday")], {"journal"}, start)
    llm.text_replies = [reply("Finish the garden plan")]
    record = await pro.heartbeat(start, only_new=True)
    assert record["status"] == "pending"
    await pro.rate(record["notification_id"], "useful")
    await app.signals._store([signal("p", value=0.8, mark="2", text="Plan is due on Friday")], {"journal"}, start)
    llm.text_replies = [reply("Finish the garden plan")]
    assert await pro.heartbeat(start, only_new=True) is None
    asked = json.dumps(llm.text_calls[-1], default=str)
    assert "earlier_answers" in asked and "useful" in asked
    report = await app.signals.report(1)
    assert report["dropped"] == {f"You already heard this on {start.date().isoformat()}": 1}
    assert report["suggestions"] == {"check_in": 1} and report["feedback"] == {"useful": 1}
    assert report["check_ins"] == {"asked": 2}


async def _value(value):
    return value


# ---------------------------------------------------------------- measuring
async def test_a_day_that_passed_untold_counts_as_missed(app):
    await app.signals._store([signal("a", due_at="2026-09-14"), signal("b", due_at="2026-09-20")], {"journal"}, NOW - timedelta(days=2))
    await app.signals._store([], {"journal"}, NOW)
    rows = {r["key"]: r["missed"] for r in await app.store.fetchall("SELECT key, missed FROM signals")}
    assert rows["a"] and rows["b"] is None


async def test_resources_are_sampled_without_a_model(app):
    with respx.mock:
        respx.get("http://localhost:11434/api/ps").respond(json={"models": [{"size_vram": 2**20 * 5}]})
        await app.signals.sample()
        await app.signals.sample()
    use = (await app.signals.report(1))["resources"]
    assert use["samples"] == 2 and use["memory_mb"] > 10 and use["local_models_gpu_mb_highest"] == 5

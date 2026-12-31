"""What the timed check-in may say: every claim proven, nothing without the list of secrets, no repeats."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest

from sentient.proactivity.service import judge
from tests.signals.conftest import signal

NOW = datetime(2026, 9, 15, 12, tzinfo=UTC)


def test_every_claim_needs_its_own_evidence():
    facts = json.dumps({"signals": [{"text": "The offer ends on Friday at 9"}, {"text": "Bob sent the plan"}]})
    ends, sent = {"claim": "The offer ends on Friday", "quote": "offer ends on Friday"}, {"claim": "Bob sent it", "quote": "Bob sent the plan"}
    good = {"claims": [ends, sent], "benefit": 0.9, "novelty": 0.8, "certainty": 0.9}
    assert judge(good, facts) == (0.875, "")
    for bad in ({"claim": "Ann waits", "quote": "Ann is waiting for it"}, {"claim": "Ann waits", "quote": ""}, {"claim": "", "quote": "offer ends on Friday"},
                {"claim": "x", "quote": "the"}, "offer ends on Friday"):
        assert "supports" in judge({**good, "claims": [ends, bad]}, facts)[1]
    assert "supports" in judge({"confidence_score": 1}, facts)[1]
    assert "number" in judge({**good, "suggestion_description": "The offer ends at 17"}, facts)[1]
    assert judge({**good, "suggestion_description": "The offer ends at 9"}, facts)[1] == ""
    assert "little" in judge({**good, "benefit": 0.3}, facts)[1]
    assert "know" in judge({**good, "novelty": 0.1}, facts)[1]


def reply(text: str, **more) -> str:
    return json.dumps({"actionable": True, "suggestion_description": text, "suggestion_type_description": "nudge", "reasoning": "r",
                       "claims": [{"claim": "The plan is due on Friday", "quote": "Plan is due on Friday"}],
                       "benefit": 0.9, "novelty": 0.9, "certainty": 0.9, **more})


async def test_a_claim_its_quote_does_not_prove_is_dropped(app, local):
    async def ask(mark: str, text: str) -> str:
        start = datetime.now(UTC)
        await app.signals._store([signal("p", value=0.8, mark=mark, text="Plan is due on Friday")], start)
        app.llm.text_replies = [reply(text)]
        await app.proactivity.heartbeat(start, only_new=True)
        return (await app.store.fetchone("SELECT reason FROM proactive_suggestions ORDER BY rowid DESC"))["reason"]

    local.proven = "no"
    assert "doesn't prove" in await ask("1", "Finish the garden plan")
    local.status = 500
    assert "could not be checked" in await ask("2", "Call Ann about her visit")


async def test_a_check_in_learns_from_answers_and_does_not_repeat(app):
    pro, llm, start = app.proactivity, app.llm, datetime.now(UTC)
    pro.standardize_type = lambda text: _value("nudge")
    await app.signals._store([signal("p", value=0.8, text="Plan is due on Friday")], start)
    llm.text_replies = [reply("Finish the garden plan")]
    record = await pro.heartbeat(start, only_new=True)
    assert record["status"] == "pending"
    assert (await app.signals.report(1))["unanswered"] == 1
    await pro.rate(record["notification_id"], "useful")
    await app.signals._store([signal("p", value=0.8, mark="2", text="Plan is due on Friday")], start)
    llm.text_replies = [reply("Finish the garden plan")]
    assert await pro.heartbeat(start, only_new=True) is None
    asked = json.dumps(llm.text_calls[-1], default=str)
    assert "earlier_answers" in asked and "useful" in asked
    report = await app.signals.report(1)
    assert report["dropped"] == {f"You already heard this on {start.date().isoformat()}": 1}
    assert report["suggestions"] == {"check_in": 1} and report["feedback"] == {"useful": 1} and report["unanswered"] == 0
    assert report["check_ins"] == {"asked": 2}


async def _value(value):
    return value


async def test_without_the_list_of_secrets_nothing_is_read_or_sent(app, local, tmp_path):
    app.config.worklog.enabled, app.config.worklog.secret_files = True, [str(tmp_path / "gone" / "*.env")]
    result = await app.signals.look(NOW)
    assert "secrets" in result["unavailable"] and local.asked == []
    app.llm.text_replies = ["NO_REPLY"]
    await app.store.execute("INSERT INTO signals(key, kind, source, text, private, value, mark, first_seen, last_seen)"
                            " VALUES('a','due_task','odoo','x',0,0.9,'1',?,?)", (datetime.now(UTC).isoformat(),) * 2)
    assert await app.proactivity.heartbeat(NOW, only_new=True) is None and app.llm.text_calls == []
    assert (await app.signals.report(400))["check_ins"] == {"secrets_unreadable": 1}


async def test_a_check_in_sorts_note_lines_without_a_request_of_its_own(app, local):
    now = datetime.now(UTC)
    await app.signals._store([signal("p", value=0.8, text="Plan is due on Friday")], now)
    line = {"state": "candidate", "text": "We keep the old oven.", "project": "garden", "source": "journal", "path": "/x/garden/journal.md",
            "day": "2026-09-15", "due": ""}
    await app.store.execute("INSERT INTO signal_verdicts(key, mark, said, at) VALUES('line:7', '', ?, ?)", (json.dumps(line), now.isoformat()))
    app.llm.text_replies = [json.dumps({"actionable": False, "notes": [{"id": "7", "kind": "decision", "words": "We keep the old oven.", "by": ""}]})]
    assert await app.proactivity.heartbeat(now, only_new=True) is None
    assert len(app.llm.text_calls) == 1 and "We keep the old oven." in json.dumps(app.llm.text_calls, default=str)
    assert [f["content"] for f in await app.memory.list_facts()] == ["garden: We keep the old oven."]
    report = await app.signals.report(1)
    assert report["learned"] == {"decision": 1} and report["check_ins"] == {"asked": 1, "stayed_quiet": 1}


async def test_lines_the_check_in_says_nothing_about_make_room(app, local):
    line = {"state": "candidate", "text": "We keep the old oven.", "project": "garden", "source": "journal", "path": "/x", "day": "2026-09-15", "due": ""}
    for i in range(14):
        at = datetime(2026, 9, 1 + i, tzinfo=UTC).isoformat()  # days old: still waiting
        await app.store.execute("INSERT INTO signal_verdicts(key, mark, said, at) VALUES(?, '', ?, ?)", (f"line:{i}", json.dumps(line), at))
    now = datetime.now(UTC)
    for _ in range(3):
        shown = await app.signals.note_lines(now)
        assert list(shown) == [f"line:{i}" for i in range(12)]
        await app.signals.sort_notes(shown, None, now)
    assert list(await app.signals.note_lines(now)) == ["line:12", "line:13"]
    assert (await app.signals.report(1))["judged_locally"]["note_lines_not_sorted"] == 12


def waits(n: int, since: datetime) -> list[tuple]:
    line = {"state": "candidate", "text": "We keep the old oven.", "project": "garden", "source": "journal", "path": "/x/garden/journal.md",
            "day": "2026-09-15", "due": "", "since": since.isoformat()}
    return [(f"line:{i}", json.dumps(line), since.isoformat()) for i in range(n)]


async def test_a_quiet_day_sorts_what_waits(app, local):
    now = datetime.now(UTC)
    await app.store.db.executemany("INSERT INTO signal_verdicts(key, mark, said, at) VALUES(?, '', ?, ?)", waits(7, now))
    app.llm.text_replies = [json.dumps({"actionable": False, "notes": [{"id": "0", "kind": "decision", "words": "We keep the old oven.", "by": ""}]})]
    assert await app.proactivity.heartbeat(now, only_new=True) is None
    asked = json.dumps(app.llm.text_calls, default=str)
    assert len(app.llm.text_calls) == 1 and "note_lines" in asked and "suggestions_already_made" not in asked  # only the lines
    assert [f["content"] for f in await app.memory.list_facts()] == ["garden: We keep the old oven."]
    assert (await app.signals.report(1))["check_ins"] == {"asked": 1, "sorted_only": 1}
    assert await app.proactivity.heartbeat(now, only_new=True) is None and len(app.llm.text_calls) == 1  # nothing waits any more


@pytest.mark.parametrize(("n", "hours", "asked"), [(2, 1, 0), (2, 30, 1), (6, 1, 1)])
async def test_a_few_fresh_lines_are_not_worth_a_request(app, local, n, hours, asked):
    now = datetime.now(UTC)
    await app.store.db.executemany("INSERT INTO signal_verdicts(key, mark, said, at) VALUES(?, '', ?, ?)", waits(n, now - timedelta(hours=hours)))
    app.llm.text_replies = ['{"actionable": false, "notes": []}']
    await app.proactivity.heartbeat(now, only_new=True)
    assert len(app.llm.text_calls) == asked


@pytest.mark.parametrize("reply", ["NO_REPLY", "no json at all, but a long sentence that says nothing"])
async def test_lines_shown_without_an_answer_are_counted_as_shown(app, local, reply):
    now = datetime.now(UTC)
    await app.signals._store([signal("p", value=0.8, text="Plan is due on Friday")], now)
    await app.store.db.executemany("INSERT INTO signal_verdicts(key, mark, said, at) VALUES(?, '', ?, ?)", waits(1, now))
    app.llm.text_replies = [reply]
    await app.proactivity.heartbeat(now, only_new=True)
    assert json.loads((await app.store.fetchone("SELECT said FROM signal_verdicts"))["said"])["shown"] == 1

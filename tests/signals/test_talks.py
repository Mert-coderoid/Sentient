"""What the user types to coding assistants: read once, whose words they are, what reaches which model, and where one
thing said in several places ends up."""

from __future__ import annotations

import json
import shutil
import subprocess
import zipfile
from datetime import UTC, datetime, timedelta

import pytest

from sentient.signals import talks
from sentient.signals.judge import TALK_KINDS
from sentient.signals.ledger import CANDIDATES_SHOWN, SHOWN_CHARS, Ledger
from sentient.signals.readers import Event, Found, Line, Note
from sentient.worklog.readers import Projects

NOW = datetime(2026, 9, 15, 12, tzinfo=UTC)
DAY = NOW.replace(hour=0)


def at(minutes: float) -> str:
    return (NOW + timedelta(minutes=minutes)).isoformat().replace("+00:00", "Z")


@pytest.fixture
def work(tmp_path):
    (tmp_path / "work/garden").mkdir(parents=True)
    (tmp_path / "work/secret").mkdir()
    (tmp_path / "claude/x").mkdir(parents=True)
    (tmp_path / "codex/2026").mkdir(parents=True)
    return tmp_path


@pytest.fixture
def projects(work):
    return Projects([str(work / "work")], ["garden"], ["Globex"])


class Claude:
    """A Claude Code transcript that grows."""

    def __init__(self, work, name="s1", project="garden"):
        self.path, self.cwd, self.n, self.name = work / f"claude/x/{name}.jsonl", str(work / "work" / project), 0, name

    def add(self, minutes: float = 0, **entry) -> str:
        self.n += 1
        uid = entry.pop("uuid", f"{self.name}-{self.n}")
        with self.path.open("a") as f:
            f.write(json.dumps({"uuid": uid, "timestamp": at(minutes), "cwd": self.cwd} | entry, separators=(",", ":")) + "\n")
        return uid

    def user(self, text: str, minutes: float = 0, **more) -> str:
        return self.add(minutes, **({"type": "user", "origin": {"kind": "human"}, "message": {"role": "user", "content": text}} | more))

    def claude(self, text: str, minutes: float = 0) -> str:
        return self.add(minutes, type="assistant", message={"content": [{"type": "text", "text": text}]})


def follow(projects, work, places=None, source="claude_code", start=DAY):
    out = talks.read(projects, source, str(work / source.split("_")[0]), places or {}, start)
    return out, (places or {}) | {p.session: p for p in out.places}


# ---------------------------------------------------------------- reading once
def test_only_what_is_new_is_read_with_the_words_it_answers(projects, work):
    c = Claude(work)
    c.user("yesterday's words", -2000)
    c.claude("Shall we use lime?")
    c.user("yes")
    first, places = follow(projects, work)
    assert [(s.text, s.before) for s in first.said] == [("yes", "Shall we use lime?")]
    assert follow(projects, work, places)[0] == talks.Talk()  # nothing changed: not even opened
    c.claude("Or rather sand?", 1)
    _, places = follow(projects, work, places)
    c.user("do that", 2)
    again, _ = follow(projects, work, places)
    assert [(s.text, s.before) for s in again.said] == [("do that", "Or rather sand?")]  # said in an earlier look


def test_a_half_written_line_is_read_when_it_is_whole(projects, work):
    c = Claude(work)
    c.user("one is enough")
    whole = c.path.read_bytes()
    c.user("two is better")
    both = c.path.read_bytes()
    c.path.write_bytes(both[:-9])
    out, places = follow(projects, work)
    assert [s.text for s in out.said] == ["one is enough"] and places["claude_code:x/s1"].offset == len(whole)
    c.path.write_bytes(both)
    assert [s.text for s in follow(projects, work, places)[0].said] == ["two is better"]


def test_a_long_transcript_is_read_from_its_end(projects, work, monkeypatch):
    monkeypatch.setattr(talks, "_STEP", 500)
    c = Claude(work)
    for i in range(50):
        c.user(f"old words number {i}", -5000 + i)
    c.user("the first of today", -600)
    c.user("the second of today")
    with c.path.open("rb") as handle:
        assert talks._since(handle, c.path.stat().st_size, DAY) > c.path.stat().st_size / 2
    assert [s.text for s in follow(projects, work)[0].said] == ["the first of today", "the second of today"]


def test_what_isnt_typed_by_the_user_is_no_message(projects, work):
    c = Claude(work)
    c.add(type="user", message={"content": [{"type": "tool_result", "content": "we decided this"}]})
    c.user("summary of all that was said", isCompactSummary=True)
    c.user("from another agent", origin={"kind": "peer"})
    c.user("a note of the program", isMeta=True)
    c.user("a sub-agent's order", isSidechain=True)
    c.add(type="attachment", attachment={"type": "queued_command", "origin": {"kind": "task-notification"}, "prompt": "done"})
    assert follow(projects, work)[0].said == []


def test_words_typed_during_work_and_chosen_options_count(projects, work):
    c = Claude(work)
    c.claude("I will now delete it")
    c.add(type="attachment", attachment={"type": "queued_command", "origin": {"kind": "human"}, "prompt": "no, keep it", "source_uuid": "q1"})
    c.add(type="user", message={"content": [{"type": "tool_result"}]}, toolUseResult={"answers": {"Which soil?": "Sand", "Which days?": ["Mon", "Tue"]}})
    assert [(s.id, s.text, s.before, s.way) for s in follow(projects, work)[0].said] == [
        ("q1", "no, keep it", "I will now delete it", "queued"), ("s1-3:0", "Sand", "Which soil?", "choice"), ("s1-3:1", "Mon, Tue", "Which days?", "choice")]


def test_what_is_left_out_without_a_model_keeps_no_words(projects, work):
    c = Claude(work)
    for text in ("ok", "/compact now", "<pasted_content id=\"1\">long letter</pasted_content>", "Globex wants lime", "[Image #1]"):
        c.user(text)
    Claude(work, "s2", "secret").user("we take the red one")
    out = follow(projects, work)[0].said
    assert [(s.sifted, s.text) for s in out] == [("answers_nothing_known", ""), ("command", ""), ("only_pasted", ""), ("private", ""), ("only_pasted", ""), ("private", "")]
    c.user("take this <pasted_content id=\"2\">a customer's letter</pasted_content> as a model")
    assert follow(projects, work)[0].said[5].text == "take this [pasted] as a model"


def test_a_private_projects_words_arent_kept_for_later(projects, work):
    Claude(work, "s2", "secret").claude("Shall we sell the house?")
    assert follow(projects, work)[1]["claude_code:x/s2"].before == ""


def test_keys_and_bank_details_are_gone_before_anything_is_stored(projects, work):
    key, iban = "sk-ant-api03-" + "a1B2" * 12, "DE89 3704 0044 0532 0130 00"
    c = Claude(work)
    c.claude(f"Shall I use {key}?")
    c.user(f"yes, take {key} and pay to {iban}")
    c.claude(f"And {iban}?")
    out, places = follow(projects, work)
    kept = " ".join([out.said[0].text, out.said[0].before, places["claude_code:x/s1"].before])
    assert "yes, take" in kept and key not in kept and iban not in kept


@pytest.mark.parametrize("text", ["392458", "392 458", "G-392458", "Ihr Bestätigungscode lautet 392458", "onay kodu: 392458"])
def test_a_code_typed_to_the_assistant_never_leaves(projects, work, text):
    c = Claude(work)
    c.claude("What does the phone show? It said 392458 before, was that the pairing code?")
    c.user(text)
    [said] = follow(projects, work)[0].said
    assert "458" not in said.text and (said.sifted == "only_a_number" or "[hidden]" in said.text)


def test_a_short_number_is_an_answer(projects, work):
    c = Claude(work)
    c.claude("1. lime 2. sand. Which one?")
    c.user("2")
    assert [(s.text, s.sifted) for s in follow(projects, work)[0].said] == [("2", "")]


@pytest.mark.parametrize(("text", "sifted"), [
    ("is the mail here?", "question"), ("why me? can't you do it?", "question"), ("! ls -la", "command"),
    ("use lime. is that clear?", ""), ("never do that again, will you?", ""), ("we take lime", ""), ("does v1.2 work?", "question")])
def test_a_mere_question_or_command_line_reaches_no_model(projects, work, text, sifted):
    c = Claude(work)
    c.claude("I have changed the plan.")
    c.user(text)
    assert [s.sifted for s in follow(projects, work)[0].said] == [sifted]


def codex(work, *messages: tuple[str, str, str], name="rollout-2026-09-15-abc") -> None:
    with (work / f"codex/2026/{name}.jsonl").open("a") as f:
        f.write(json.dumps({"type": "session_meta", "timestamp": at(0), "payload": {"cwd": str(work / "work/garden")}}) + "\n")
        for uid, who, text in messages:
            f.write(json.dumps({"type": "event_msg", "timestamp": at(0), "payload": {"type": "item_completed", "item": {
                "type": who, "id": uid, "content": [{"type": "text", "text": text}]}}}) + "\n")
        f.write(json.dumps({"type": "response_item", "timestamp": at(0), "payload": {"type": "message", "role": "user", "content": [{"text": "# AGENTS.md"}]}}) + "\n")


@pytest.mark.skipif(not shutil.which("zstd"), reason="needs zstd")
def test_codex_is_read_on_after_it_was_packed(projects, work):
    codex(work, ("1", "AgentMessage", "Sand or lime?"), ("2", "UserMessage", "lime"))
    out, places = follow(projects, work, source="codex")
    assert [(s.id, s.text, s.before, s.project) for s in out.said] == [("2", "lime", "Sand or lime?", "garden")]
    codex(work, ("3", "UserMessage", "and never sand again"))
    plain = work / "codex/2026/rollout-2026-09-15-abc.jsonl"
    subprocess.run(["zstd", "-q", "--rm", str(plain)], check=True)
    out, places = follow(projects, work, places, "codex")
    assert [s.id for s in out.said] == ["3"] and follow(projects, work, places, "codex")[0].said == []


# ---------------------------------------------------------------- written down once
async def look(app, now=NOW, **found) -> None:
    async def read(_now):
        return Found(**found), {}

    app.signals._read = read
    await app.signals.look(now)


async def messages(app) -> list[dict]:
    return [dict(r) for r in await app.store.fetchall("SELECT * FROM talk_messages ORDER BY at, rowid")]


async def waiting(app) -> list[dict]:
    return [json.loads(r["item"]) for r in await app.store.fetchall("SELECT item FROM signal_waiting WHERE item IS NOT NULL ORDER BY rowid")]


async def picked(app) -> list[dict]:
    return [json.loads(r["said"]) for r in await app.store.fetchall("SELECT said FROM signal_verdicts WHERE key LIKE 'line:%' ORDER BY rowid")]


async def test_a_rewritten_transcript_counts_nothing_twice(app, local, projects, work):
    app.config.signals.judgements_per_day = 0
    c = Claude(work)
    c.user("we take lime")
    c.user("and never sand")
    out, places = follow(projects, work)
    await look(app, talks=[out])
    lines = c.path.read_text().splitlines(keepends=True)
    c.path.write_text('{"type":"summary"}\n' + "".join(lines))  # rewritten: the place no longer fits
    c.user("and gravel below")
    again, _ = follow(projects, work, places)
    assert len(again.said) == 3
    copy = Claude(work, "resumed")
    copy.path.write_text("".join(lines))  # the same messages in the file of a resumed session
    more, _ = follow(projects, work, places)
    await look(app, talks=[again, more])
    assert len(await messages(app)) == 3 and [w["text"] for w in await waiting(app)] == ["we take lime", "and never sand", "and gravel below"]


async def test_the_place_is_kept_across_a_restart(app, local, work, monkeypatch):
    now, w = datetime.now(UTC), app.config.worklog
    w.enabled, w.roots, w.shared_projects, w.claude_code_dir, w.herdr = True, [str(work / "work")], ["garden"], str(work / "claude"), False
    app.config.signals.read_sessions, app.config.signals.judgements_per_day = True, 0
    c = Claude(work)
    minutes = (now - NOW).total_seconds() / 60
    c.user("we take lime", minutes)
    await app.signals.look()
    app.signals.__init__(app)  # nothing but the database is left
    c.user("and gravel below it", minutes)
    await app.signals.look()
    assert [w["text"] for w in await waiting(app)] == ["we take lime", "and gravel below it"]
    row = await app.store.fetchone("SELECT offset, size FROM talk_places")
    assert row["offset"] == row["size"] == c.path.stat().st_size


async def test_typed_during_work_and_listed_again_is_one_message(app, local, projects, work):
    app.config.signals.judgements_per_day = 0
    c = Claude(work)
    c.claude("Shall I?")
    c.add(0, type="attachment", attachment={"type": "queued_command", "origin": {"kind": "human"}, "prompt": "no, keep it", "source_uuid": "q1"})
    c.user("no, keep it", 3)
    c.user("yes", 4)
    c.user("yes", 6)  # an answer to something else
    await look(app, talks=[follow(projects, work)[0]])
    assert [w["text"] for w in await waiting(app)] == ["no, keep it", "yes", "yes"]


async def test_a_pasted_mail_stays_here(app, local, projects, work):
    app.config.signals.judgements_per_day = 0
    mail = "Dear Mia, the price for the new shed is four hundred and the roof is included"
    await look(app, events=[Event("mail:1", "mail", "", True, NOW.isoformat(), mail)])
    c = Claude(work)
    c.user(f"{mail}")
    c.user("Please answer them. " * 25 + f"\n{mail}", 1)
    await look(app, NOW + timedelta(minutes=2), talks=[follow(projects, work)[0]])
    assert [m["sifted"] for m in await messages(app)] == ["from_a_mail", ""]
    assert not any("shed" in w["text"] for w in await waiting(app))


async def test_a_mail_the_assistant_quoted_stays_here_too(app, local, projects, work):
    app.config.signals.judgements_per_day = 0
    mail = "Dear Mia, the price for the new shed is four hundred and the roof is included"
    await look(app, events=[Event("mail:1", "mail", "", True, NOW.isoformat(), mail)])
    c = Claude(work)
    c.claude(f"They wrote: {mail}. Shall I answer?")
    c.user("yes, do it")
    c.claude("Shall we use lime?", 1)
    c.user("yes", 2)
    await look(app, NOW + timedelta(minutes=3), talks=[follow(projects, work)[0]])
    assert [(w["text"], w["before"]) for w in await waiting(app)] == [("yes, do it", ""), ("yes", "Shall we use lime?")]


# ---------------------------------------------------------------- read here, in stretches
async def test_one_question_reads_a_stretch_not_a_message(app, local, projects, work):
    c = Claude(work)
    c.claude("Shall we use lime for the beds?")
    c.user("yes")
    for i in range(12):
        c.user(f"please look at bed number {i}", i / 10)
    talk = follow(projects, work)[0]
    local.pick = "yes"
    await look(app, NOW + timedelta(minutes=5), talks=[talk])
    assert local.asked == []  # the conversation is still going on
    await look(app, NOW + timedelta(minutes=40))
    assert local.asked == ["lines"] and "1. (answers: Shall we use lime for the beds?) yes" in local.texts[0]
    assert [(p["text"], p["state"]) for p in await picked(app) if p] == [("yes", "candidate")]
    assert [bool(m["picked_at"]) for m in await messages(app)] == [True] + [False] * 12 and all(m["judged_at"] for m in await messages(app))


async def test_sessions_are_never_mixed_and_a_day_has_an_end(app, local, projects, work, monkeypatch):
    monkeypatch.setattr("sentient.signals.ledger.TALKS_PER_DAY", 2)
    for name in ("a", "b", "c"):
        Claude(work, name).user(f"we take bed {name}")
    local.pick = "nothing"
    await look(app, NOW + timedelta(hours=1), talks=[follow(projects, work)[0]])
    await look(app, NOW + timedelta(hours=2))
    assert [t.strip() for t in local.texts] == ["1. we take bed a", "1. we take bed b"] and [w["text"] for w in await waiting(app)] == ["we take bed c"]
    await look(app, NOW + timedelta(days=1))
    assert await waiting(app) == []


# ---------------------------------------------------------------- whose words they are
async def sorted_as(app, *answers: dict, now=NOW) -> dict[str, dict]:
    shown = await app.signals.note_lines(now)
    for a, key in zip(answers, shown, strict=False):
        a["id"] = key.removeprefix("line:")
    await app.signals.sort_notes(shown, list(answers), now)
    return shown


async def facts(app) -> list[dict]:
    return [dict(r) for r in await app.store.fetchall("SELECT * FROM facts ORDER BY id")]


async def say_and_pick(app, local, projects, work, before: str, text: str) -> None:
    c = Claude(work)
    c.claude(before)
    c.user(text)
    local.pick = text[:10]
    await look(app, NOW + timedelta(hours=1), talks=[follow(projects, work)[0]])


async def test_a_yes_keeps_what_was_agreed_to_and_whose_idea_it_was(app, local, projects, work):
    await say_and_pick(app, local, projects, work, "I propose lime for all beds. Shall I order it?", "yes")
    await sorted_as(app, {"kind": "agreed", "words": "I propose lime for all beds"})
    [fact] = await facts(app)
    ref = json.loads(fact["source_ref"])
    assert "Kabul edilen öneri: I propose lime for all beds" in fact["content"]
    assert (ref["says"], ref["by"], ref["quote"]) == ("agreed", "user", "yes") and ref["answers"].startswith("I propose lime")
    [m] = await messages(app)
    assert m["sent_at"] and m["kept_at"]


async def test_the_assistants_proposal_is_never_the_users_decision(app, local, projects, work):
    await say_and_pick(app, local, projects, work, "I propose lime for all beds. Shall I order it?", "I will think about it")
    await sorted_as(app, {"kind": "decision", "words": "I propose lime for all beds"})
    assert await facts(app) == [] and not (await messages(app))[0]["kept_at"]


@pytest.mark.parametrize(("kind", "start"), [("rejected", "Reddedilen seçenek: "), ("problem", "Sorun: "), ("need", "İhtiyaç: "), ("solution", "İşe yarayan çözüm: "),
                                             ("decision", ""), ("preference", "")])
async def test_each_kind_says_what_it_is(app, local, projects, work, kind, start):
    await say_and_pick(app, local, projects, work, "", "the red shed is too dear for us")
    await sorted_as(app, {"kind": kind, "words": "the red shed is too dear"})
    assert [f["content"] for f in await facts(app)] == [f"garden: {start}the red shed is too dear"]


async def test_a_promise_typed_there_is_a_duty_the_session_cant_end(app, local, projects, work):
    await say_and_pick(app, local, projects, work, "", "I promised Ann the plan by Friday")
    await sorted_as(app, {"kind": "promise", "words": "I promised Ann the plan by Friday"})
    [duty] = await app.store.fetchall("SELECT * FROM signals")
    assert (duty["kind"], duty["source"], duty["due_at"], duty["done_when"]) == ("promised", "claude_code", "2026-09-18", "report")
    assert await app.signals._open_keys("claude_code") == set()  # a closed session window says nothing about it


# ---------------------------------------------------------------- one thing, several sources
def journal(text: str) -> Note:
    return Note("journal", "garden", False, "/work/garden/journal.md", [Line(text, NOW.date())])


async def sources(app) -> set[str]:
    return {r["source"] for r in await app.store.fetchall("SELECT source FROM fact_sources UNION SELECT source FROM facts")}


async def test_the_same_thing_in_the_journal_and_a_session_is_sorted_once(app, local, projects, work):
    local.relation, local.pick = "same", "lime"
    c = Claude(work)
    c.user("we take lime for all the beds")
    talk = follow(projects, work)[0]
    await look(app, NOW + timedelta(hours=1), talks=[talk], notes=[journal("We take lime for all the beds")])
    await look(app, NOW + timedelta(hours=2), notes=[journal("We take lime for all the beds")])
    shown = await app.signals.note_lines(NOW + timedelta(hours=2))
    assert len(shown) == 1 and len(next(iter(shown.values()))["also"]) == 1
    await sorted_as(app, {"kind": "decision", "words": next(iter(shown.values()))["text"]}, now=NOW + timedelta(hours=2))
    assert len(await facts(app)) == 1 and await sources(app) == {"journal", "claude_code"}
    assert (await messages(app))[0]["kept_at"] and (await app.signals.report(1000))["said_again"] == 1


async def test_what_is_known_already_gets_a_source_and_goes_to_nobody(app, local, projects, work):
    await app.memory.remember("garden: we take lime for all the beds", source="journal", use_llm=False)
    local.relation = "same"
    await say_and_pick(app, local, projects, work, "", "we take lime for all the beds")
    assert await app.signals.note_lines(NOW + timedelta(hours=2)) == {}
    assert await sources(app) == {"journal", "claude_code"} and (await messages(app))[0]["sent_at"] is None


async def test_the_opposite_in_nearly_the_same_words_is_sorted(app, local, projects, work):
    await app.memory.remember("garden: we take lime for all the beds", source="journal", use_llm=False)
    local.relation = "replaces"
    await say_and_pick(app, local, projects, work, "", "we take no lime for all the beds")
    assert len(await app.signals.note_lines(NOW + timedelta(hours=2))) == 1


@pytest.mark.parametrize(("stage", "counted", "linked"), [("live", "proven", True), ("tested", "proven", True), ("built", "carried_out", True), ("planned", "no_trace", False)])
async def test_later_work_shows_whether_a_decision_was_carried_out(app, local, projects, work, stage, counted, linked):
    await say_and_pick(app, local, projects, work, "", "we take lime for all the beds")
    await sorted_as(app, {"kind": "decision", "words": "we take lime for all the beds"})
    local.stage = ("yes", stage)
    event = Event("session:1", "claude_code", "garden", False, (NOW + timedelta(hours=3)).isoformat(), "garden: we take lime for all the beds, finished")
    await look(app, NOW + timedelta(hours=4), events=[event])
    assert (await app.signals.report(1000))["decisions"] == {}
    await look(app, NOW + timedelta(days=1, hours=4))
    assert (await app.signals.report(1000))["decisions"] == {counted: 1}
    [fact] = await facts(app)
    assert json.loads(fact["source_ref"])["says"] == "decision"  # that it was decided stays the user's word


# ---------------------------------------------------------------- what the check-in is shown
async def test_a_check_in_gets_no_more_than_it_has_room_for(app, local):
    book = Ledger(app, None, None, NOW)
    for i in range(30):
        await book.note_seen(f"line:{i}", said={"state": "candidate", "since": NOW.isoformat(), "text": "x" * 390, "before": "y" * 200, "project": "garden", "day": "2026-09-15"})
    shown = await app.signals.note_lines(NOW)
    assert 0 < len(shown) <= CANDIDATES_SHOWN and sum(len(v["text"]) + len(v["before"]) for v in shown.values()) <= SHOWN_CHARS


async def test_the_report_adds_up(app, local, projects, work):
    c = Claude(work)
    for text in ("ok", "we take lime", "please look at it"):
        c.user(text)
    local.pick = "lime"
    talk = follow(projects, work)[0]
    c.user("one more thing", 50)
    await look(app, NOW + timedelta(hours=1), talks=[talk])
    await look(app, NOW + timedelta(hours=1), talks=[follow(projects, work)[0]])
    await sorted_as(app, {"kind": "decision", "words": "we take lime"})
    n = (await app.signals.report(1000))["typed_to_assistants"]["claude_code"]
    assert n == {"sessions": 1, "seen": 4, "sifted": {"answers_nothing_known": 1}, "waiting": 1, "judged": 2, "picked": 1, "sent": 1, "remembered": 1}


def test_a_long_message_is_read_in_whole_lines():
    text = "\n\n".join(f"{i}. {'word ' * 30}end{i}" for i in range(9))
    parts = talks.pieces(text)
    assert 1 < len(parts) < 9 and all(len(p) <= talks.PIECE_CHARS for p in parts) and " ".join(" ".join(parts).split()) == " ".join(text.split())
    assert "rejected" in TALK_KINDS and talks.pieces("x" * 900)[0] == "x" * talks.PIECE_CHARS


async def test_a_day_full_of_sessions_doesnt_keep_the_journals_waiting(app, local):
    book = Ledger(app, None, None, NOW)
    line = {"state": "candidate", "since": NOW.isoformat(), "text": "We keep the old oven.", "project": "garden", "day": "2026-09-15"}
    for i in range(20):
        await book.note_seen(f"line:s{i}", said=line | {"message": f"m{i}"})
    for i in range(20):
        await book.note_seen(f"line:j{i}", said=line)
    shown = await app.signals.note_lines(NOW)
    assert len(shown) == CANDIDATES_SHOWN and sum(k.startswith("line:j") for k in shown) == CANDIDATES_SHOWN / 2


async def test_a_long_message_needs_less_of_what_was_said_before(app, local, projects, work):
    app.config.signals.judgements_per_day = 0
    c = Claude(work)
    c.claude("z" * 400)
    c.user("yes")
    c.claude("z" * 400, 1)
    c.user("we take lime for all the beds because sand is too dry in summer and gravel is too dear", 2)
    await look(app, talks=[follow(projects, work)[0]])
    short, long = [len(w["before"]) for w in await waiting(app)]
    assert long == 150 < short <= talks.BEFORE_CHARS + 5


async def test_a_long_message_counts_as_judged_when_all_of_it_was_read(app, local, projects, work):
    c = Claude(work)
    c.user("\n\n".join(f"{i}. {'bed ' * 90}" for i in range(15)))
    local.pick = "nothing"
    app.config.signals.judgements_per_day = 1
    await look(app, NOW + timedelta(hours=1), talks=[follow(projects, work)[0]])
    assert await waiting(app) and (await messages(app))[0]["judged_at"] is None
    app.config.signals.judgements_per_day = 60
    await look(app, NOW + timedelta(hours=2))
    assert await waiting(app) == [] and (await messages(app))[0]["judged_at"]


# ---------------------------------------------------------------- looking something up
def lookup(projects, work, words, **more):
    return talks.search(projects, {"claude_code": str(work / "claude"), "codex": str(work / "codex")}, words, **more)


def test_old_sessions_are_searched_where_they_are(projects, work):
    c = Claude(work)
    c.claude("I looked at the şirket plan", -9000)
    c.claude("For the Şirket I propose lime", -9000)
    c.user("yes, lime", -8999)
    codex(work, ("1", "UserMessage", "lime is dear"))
    found = lookup(projects, work, "sirket LIME")
    assert [(h["who"], h["text"], h["project"], h["session"]) for h in found["found"]] == [("assistant", "For the Şirket I propose lime", "garden", "s1")]
    assert found["words_found"] == "2 of 2" and found["sessions"] == 2
    assert {h["source"] for h in lookup(projects, work, "lime")["found"]} == {"claude_code", "codex"}
    assert [h["source"] for h in lookup(projects, work, "lime", since=DAY)["found"]] == ["codex"]
    assert lookup(projects, work, "gravel")["found"] == [] and lookup(projects, work, " ")["sessions"] == 0


def test_a_search_shows_no_private_project_and_no_secret(projects, work):
    Claude(work, "s2", "secret").user("lime for the house")
    Claude(work, "s3").user("Globex wants lime")
    key = "sk-ant-api03-" + "a1B2" * 12
    Claude(work).user("x " * 900 + f"lime, and the key is {key}")
    found = lookup(projects, work, "lime")
    assert found["held_back"] == 2 and len(found["found"]) == 1
    assert "lime" in found["found"][0]["text"] and key[:20] not in json.dumps(found) and len(found["found"][0]["text"]) <= talks.EXCERPT_CHARS + 2
    assert len(lookup(projects, work, "lime", private=True)["found"]) == 3
    assert len(lookup(projects, work, "lime", project="secret", private=True)["found"]) == 1


def chatgpt_export(work, *chats: tuple[str, ...]) -> str:
    """An export as ChatGPT makes it: every message knows the one before it, and an edited question leaves a dead branch."""
    out = []
    for c, said in enumerate(chats):
        mapping, before = {"dead": {"parent": None, "message": {"author": {"role": "user"}, "create_time": 1.0, "content": {"content_type": "text", "parts": ["lime, asked before"]}}}}, None
        for n, text in enumerate(said):
            mapping[f"m{n}"] = {"parent": before, "message": {
                "author": {"role": "assistant" if n % 2 else "user"}, "create_time": DAY.timestamp() + 60 * n, "recipient": "all", "content": {"content_type": "text", "parts": [text]}}}
            before = f"m{n}"
        out.append({"conversation_id": f"chat{c}", "title": "t", "create_time": DAY.timestamp(), "mapping": mapping, "current_node": before})
    with zipfile.ZipFile(work / "export.zip", "w") as z:
        z.writestr("conversations.json", json.dumps(out))
    return str(work / "export.zip")


def test_chats_of_a_chatgpt_export_are_held_back_until_the_user_shares_them(projects, work):
    key = "sk-ant-api03-" + "a1B2" * 12
    path = chatgpt_export(work, ("Which lime fits the garden?", "A dwarf lime."), ("Globex wants lime",), (f"lime and the key {key}",))
    kept = lookup(projects, work, "lime", exported={"chatgpt": path})
    assert kept["found"] == [] and kept["held_back"] == 4 and kept["sessions"] == 3
    mine = lookup(projects, work, "lime", exported={"chatgpt": path}, private=True)
    assert len(mine["found"]) == 4 and key[:20] not in json.dumps(mine) and "asked before" not in json.dumps(mine)
    shared = lookup(projects, work, "lime", exported={"chatgpt": path}, exported_shared=["chatgpt"])
    assert shared["held_back"] == 1 and "Globex" not in json.dumps(shared) and key[:20] not in json.dumps(shared)
    assert {(h["who"], h["source"], h["day"]) for h in shared["found"]} == {("user", "chatgpt", str(DAY.date())), ("assistant", "chatgpt", str(DAY.date()))}


def test_a_broken_export_is_counted_and_the_sessions_are_searched_all_the_same(projects, work):
    Claude(work).user("lime for the garden")
    (work / "export.zip").write_text("no zip")
    for path in (work / "export.zip", work / "gone.zip"):
        for source in ("chatgpt", "claude_ai"):
            found = lookup(projects, work, "lime", exported={source: str(path)})
            assert found["unreadable"] == 1 and len(found["found"]) == 1


def claude_export(work, *chats: tuple[str, ...]) -> str:
    """An export as claude.ai makes it: newer ones keep the words in blocks, older ones in ``text``."""
    at = DAY.isoformat().replace("+00:00", "Z")
    out = [{"uuid": f"chat{c}", "name": "t", "created_at": at, "chat_messages": [
        {"sender": "assistant" if n % 2 else "human", "created_at": at, **({"text": text} if c % 2 else {"text": "", "content": [{"type": "thinking", "thinking": "lime?"}, {"type": "text", "text": text}]})}
        for n, text in enumerate(said)]} for c, said in enumerate(chats)]
    with zipfile.ZipFile(work / "claude.zip", "w") as z:
        z.writestr("conversations.json", json.dumps(out))
    return str(work / "claude.zip")


def test_chats_of_a_claude_export_are_searched_here_and_shared_on_their_own(projects, work):
    both = {"chatgpt": chatgpt_export(work, ("lime from the other one",)), "claude_ai": claude_export(work, ("Which lime fits the garden?", "A dwarf lime."), ("old lime",))}
    kept = lookup(projects, work, "lime", exported=both)
    assert kept["found"] == [] and (kept["held_back"], kept["sessions"]) == (4, 3)
    mine = lookup(projects, work, "lime", exported=both, private=True)
    assert sorted((h["source"], h["who"], h["text"]) for h in mine["found"]) == [
        ("chatgpt", "user", "lime from the other one"), ("claude_ai", "assistant", "A dwarf lime."), ("claude_ai", "user", "Which lime fits the garden?"), ("claude_ai", "user", "old lime")]
    assert {h["source"] for h in lookup(projects, work, "lime", exported=both, exported_shared=["claude_ai"])["found"]} == {"claude_ai"}
    assert talks.whole("claude_ai", both["claude_ai"], "chat0", 5000).endswith("assistant\nA dwarf lime.")
    assert talks.whole("claude_ai", both["claude_ai"], "gone", 5000) is None and "other one" in talks.whole("chatgpt", both["chatgpt"], "chat0", 5000)


# ---------------------------------------------------------------- which project it is about
def edits(c: Claude, folder, n: int = 3, minutes: float = 0) -> None:
    for i in range(n):
        c.add(minutes, type="assistant", message={"content": [
            {"type": "tool_use", "name": "Edit", "input": {"file_path": f"{folder}/f{i}.py"}}]})


@pytest.fixture
def two(work):
    (work / "work/shed").mkdir()
    return Projects([str(work / "work")], ["garden", "shed"], [])


def test_words_belong_to_the_project_the_work_went_into(two, work):
    c = Claude(work)
    c.user("paint it red")
    edits(c, work / "work/shed")
    c.user("no, make it blue", 1)
    out, places = follow(two, work)
    assert [(s.text, s.project) for s in out.said] == [("paint it red", "garden"), ("no, make it blue", "shed")]
    c.user("and a lock", 2)  # nothing was edited since: still the shed, also in a later look
    out, places = follow(two, work, places)
    assert [s.project for s in out.said] == ["shed"]
    edits(c, work / "work/garden", minutes=3)
    c.user("water it", 4)
    assert [s.project for s in follow(two, work, places)[0].said] == ["garden"]


@pytest.mark.parametrize("looks", [(4,), (3, 1), (2, 2), (1, 3), (2, 1, 1), (1, 2, 1), (1, 1, 2), (1, 1, 1, 1)])
@pytest.mark.parametrize(("folders", "project"), [("sss", "shed"), ("ggg", "garden"), ("sgs", "garden"), ("ssg", "garden")])
def test_the_project_is_the_same_whenever_a_look_comes(two, work, looks, folders, project):
    c, places, said = Claude(work), {}, []
    steps = [lambda n=n, f=f: edits(c, work / "work" / {"s": "shed", "g": "garden"}[f], 1, n) for n, f in enumerate(folders)]
    steps.append(lambda: c.user("paint it red", 5))
    for n in looks:
        for _ in range(n):
            steps.pop(0)()
        out, places = follow(two, work, places)
        said += out.said
    assert [s.project for s in said] == [project]


def test_work_before_a_message_doesnt_count_for_the_next_one(two, work):
    c, places = Claude(work), {}
    for n, folder in enumerate(("shed", "garden")):  # each time the work is spread over two looks
        edits(c, work / "work" / folder, 2, 10 * n)
        _, places = follow(two, work, places)
        edits(c, work / "work" / folder, 2, 10 * n + 1)
        c.user(f"message {n} for you", 10 * n + 2)
        out, places = follow(two, work, places)
        assert [s.project for s in out.said] == [folder]


def test_a_little_or_mixed_work_changes_nothing(two, work):
    c = Claude(work)
    edits(c, work / "work/shed", 2)
    c.user("one")
    edits(c, work / "work/shed", 3)
    edits(c, work / "work/garden", 3)
    c.user("two", 1)
    assert [s.project for s in follow(two, work)[0].said] == ["garden", "garden"]


def test_work_in_a_project_that_is_not_shared_keeps_the_words_back(projects, work):
    c = Claude(work)
    edits(c, work / "work/secret")
    c.user("rename the customer")
    c.user("again", 1)
    said = follow(projects, work)[0].said
    assert [(s.text, bool(s.sifted)) for s in said] == [("", True), ("", True)]


async def test_what_was_said_about_a_project_is_kept_for_it_and_possessions_for_every_chat(app):
    from sentient.signals.ledger import Ledger

    book = Ledger(app, None, None, datetime.now(UTC))
    line = {"project": "garden", "path": "/nowhere/garden/s.jsonl", "day": "2026-12-01", "text": "x", "source": "claude_code"}
    await book._learn(line | {"text": "Only native plants in the beds"}, "Only native plants in the beds", "decision")
    await book._learn(line | {"text": "I own a green bicycle with baskets"}, "I own a green bicycle with baskets", "owns")
    rows = {r["content"]: r["scope"] for r in await app.store.fetchall("SELECT content, scope FROM facts")}
    assert rows["garden: Only native plants in the beds"] == "garden"
    assert rows["garden: I own a green bicycle with baskets"] == "personal"

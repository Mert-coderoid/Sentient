"""What is held against the mails once more before the user hears of it, and what the reader must not lose for that."""

from __future__ import annotations

import json
from datetime import timedelta

import pytest

from sentient.signals import readers, vet
from sentient.signals.mailtext import answers_within
from tests.signals.test_signals import ME, NOW, Box, Event, asks, look, mail, rows, talk

ASKED = ("Ann", "Can you send me the plan?", 6)


def letter(text: str, days: float = 1, *, ref: str = "mail:other:1", mine: bool = True, people: tuple[str, ...] = ("ann@acme.test",)) -> Event:
    return Event(ref, "mail", "", True, (NOW - timedelta(days=days)).isoformat(), text, "told", people[0], mine, people)


def source(said=ASKED, mine: bool = False) -> Event:
    return letter(said[1], said[2], ref="mail:t:0", mine=mine)


async def doubts(app) -> list[str]:
    return [vet.doubt(r) for r in await rows(app)]


async def test_what_is_open_is_told_after_the_check(app, local):
    local.open = [asks("Can you send me the plan?")]
    assert await look(app, conversations=[talk(ASKED)])
    assert await doubts(app) == [""] and "subject" in local.asked


@pytest.fixture(autouse=True)
def no_questions_back(app):
    app.config.signals.link_checks_per_day = 0  # asked when there is nothing to tell


@pytest.mark.parametrize("who", ["nobody", "writer"])
async def test_a_sentence_that_asks_nothing_of_that_side_is_not_told(app, local, who):
    local.open, local.who = [asks("Can you send me the plan?")], who
    assert await look(app, conversations=[talk(ASKED)]) is None
    assert await doubts(app) == [vet.WHO]
    assert [r["closed_at"] for r in await rows(app)] == [None]  # it stays on the list


async def test_an_answer_in_another_conversation_is_found(app, local):
    local.open, local.answered = [asks("Can you send me the plan?")], {"attached is the plan": "attached is the plan"}
    assert await look(app, conversations=[talk(ASKED)], events=[source(), letter("Hi, attached is the plan you wanted")]) is None
    assert await doubts(app) == [vet.ANSWERED]


async def test_two_questions_that_agree_close_it(app, local):
    local.open, local.answered, local.settled = [asks("Can you send me the plan?")], {"attached is the plan": "attached is the plan"}, "attached is the plan"
    assert await look(app, conversations=[talk(ASKED)], events=[source(), letter("Hi, attached is the plan you wanted")]) is None
    [row] = await rows(app)
    assert (row["closed_as"], row["proof"]) == ("done", "attached is the plan")


@pytest.mark.parametrize(("people", "told"), [(("bob@elsewhere.test",), True), (("colleague@acme.test",), False)])
async def test_only_mails_to_the_same_people_or_their_firm_count(app, local, people, told):
    local.open, local.answered = [asks("Can you send me the plan?")], {"here is the plan": "here is the plan"}
    assert bool(await look(app, conversations=[talk(ASKED)], events=[source(), letter("here is the plan", people=people)])) is told


async def test_nobody_is_said_to_be_silent_who_wrote_in_the_same_conversation(app, local):
    """The model sees no answer in it, but "no answer since" would be wrong all the same."""
    local.open = [asks("Which colour do you want?", task="Choose a colour")]
    said = [("Mia", "Which colour do you want?", 6), ("Ann", "Let us talk about the door first", 3)]
    assert await look(app, conversations=[talk(*said)]) is None
    assert await doubts(app) == [vet.ANSWERED]


async def test_a_mail_out_of_reach_keeps_it_quiet(app, local):
    local.open = [asks("Can you send me the plan?")]
    assert await look(app, conversations=[talk(ASKED)], events=[letter("something else", people=("bob@elsewhere.test",))]) is None
    assert await doubts(app) == [vet.UNCHECKED]


async def test_an_unreadable_mailbox_keeps_mail_duties_quiet_and_nothing_else(app, local):
    local.open = [asks("Can you send me the plan?")]
    app.config.signals.notices_per_day = 0
    await look(app, conversations=[talk(ASKED)])
    assert await doubts(app) == [""]
    app.config.signals.notices_per_day = 5

    async def unread(_now):
        return readers.Found(), {"mail": "away"}

    app.signals._read = unread
    assert (await app.signals.look(NOW + timedelta(hours=1)))["told"] is None
    assert await look(app, NOW + timedelta(hours=2), conversations=[talk(ASKED)])


async def test_it_is_looked_at_again_only_when_that_side_wrote_again(app, local):
    local.open = [asks("Can you send me the plan?")]
    await look(app, conversations=[talk(ASKED)])
    asked = len(local.asked)
    await look(app, NOW + timedelta(minutes=1), conversations=[talk(ASKED)])
    assert len(local.asked) == asked
    local.answered = {"here is the plan": "here is the plan"}
    await look(app, NOW + timedelta(minutes=2), conversations=[talk(ASKED)], events=[source(), letter("here is the plan", 0)])
    assert await doubts(app) == [vet.ANSWERED]


async def test_the_users_word_that_it_is_open_stands_above_the_check(app, local):
    local.open, local.answered, local.settled = [asks("Can you send me the plan?")], {"attached is the plan": "attached is the plan"}, "attached is the plan"
    found = {"conversations": [talk(ASKED)], "events": [source(), letter("Hi, attached is the plan you wanted")]}
    await look(app, **found)
    closing = await app.store.fetchone("SELECT id FROM signal_closings")
    assert await app.signals.judge_closing(closing["id"], False)
    await look(app, NOW + timedelta(minutes=1), **found)
    assert [(r["closed_at"], vet.doubt(r)) for r in await rows(app)] == [(None, "")]


async def test_what_the_user_put_off_comes_back_whatever_the_check_says(app, local):
    local.open, local.who = [asks("Can you send me the plan?")], "nobody"
    await look(app, conversations=[talk(ASKED)])
    [row] = await rows(app)
    assert await app.signals.postpone_duty(row["key"], 1, now=NOW)
    assert await look(app, NOW + timedelta(days=2)) == row["key"]


async def test_two_requests_of_one_mail_are_one_notice(app, local):
    local.open = [asks("Can you send me the plan?"), asks("And call Bob", task="Call Bob")]
    text = "Can you send me the plan? And call Bob."
    assert await look(app, conversations=[talk(("Ann", text, 6))])
    assert await look(app, NOW + timedelta(minutes=30), conversations=[talk(("Ann", text, 6))]) is None
    assert all(r["told_at"] for r in await rows(app))
    assert len(await app.store.fetchall("SELECT 1 FROM proactive_suggestions")) == 1


async def test_the_list_says_what_is_unsure_and_the_brief_counts_only_the_rest(app, local):
    local.open, local.who = [asks("Can you send me the plan?")], "nobody"
    await look(app, conversations=[talk(ASKED)])
    assert [d["unsure"] for d in await app.signals.duties()] == [vet.WHO]
    brief = app.proactivity.brief
    assert await brief._open_matters("tasks") == []
    await app.store.execute("UPDATE signals SET fields = json_set(fields, '$.vetted.doubt', '')")
    [line] = await brief._open_matters("tasks")
    assert line["text"] == "Senden beklenen açık iş: 1." and "plan" not in json.dumps(line)


# ---------------------------------------------------------------- what the reader keeps
def test_an_automatic_mail_does_not_throw_out_a_conversation():
    box = Box([mail("Ann <ann@acme.test>", ME, "Plan", NOW - timedelta(days=3), "1"),
               mail("Ann <ann@acme.test>", ME, "Re: Plan", NOW - timedelta(days=2), "2", "1", "Auto-Submitted: auto-replied\n"),
               mail(ME, "Ann <ann@acme.test>", "Re: Plan", NOW - timedelta(days=1), "3", "1")],
              {"1": "Can you send the plan?", "2": "I am away", "3": "Here it is"})
    found = readers.mail(lambda text: "", box, 30, "Mia", set(), NOW)
    assert [e.text.split("\n")[-1] for e in found.events] == ["Can you send the plan?", "Here it is"]
    assert [e.mine for e in found.events] == [False, True]


def test_answers_between_the_lines_of_a_quoted_mail_are_kept():
    asked = "Shall we start the numbers at 300?\nWhat is the second field for?\nKind regards\nAnn"
    reply = "Hello Ann, see below.\n\nOn Mon, 3 Aug 2026 Ann wrote:\nShall we start the numbers at 300?\nYes, please start at 300.\nWhat is the second field for?\nYou can leave it empty.\nKind regards\nAnn"
    found = answers_within(reply, [asked])
    assert "Yes, please start at 300." in found and "You can leave it empty." in found

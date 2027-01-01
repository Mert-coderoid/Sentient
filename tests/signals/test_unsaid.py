"""What was not told can be rated too, and a meeting's tasks come as one notice."""

from datetime import timedelta

import pytest

from sentient.signals import unsaid
from tests.signals.test_signals import NOW, look, rows, told

OLD = NOW - timedelta(days=2)


async def untold(app, key: str, *, kind="todo", value=0.3, source="journal", project="garden", owner="me", private=1, since=OLD, next_check=None) -> None:
    await app.store.execute(
        "INSERT INTO signals(key, kind, source, project, text, private, value, mark, first_seen, last_seen, since, owner, next_check, done_when)"
        " VALUES(?,?,?,?,?,?,?,'m',?,?,?,?,?,'report')",
        (key, kind, source, project, f"about {key}", private, value, OLD.isoformat(), OLD.isoformat(), since.isoformat(), owner, next_check))


async def test_once_a_week_a_few_untold_things_are_shown_and_rated(app, local):
    for n in range(8):
        await untold(app, f"k{n}", value=n / 20)
    assert await look(app) == "unsaid:2026-09-14"
    shown = await unsaid.listed(app.signals, NOW)
    assert len(shown) == 4 and {"k7", "k6"} < {d["key"] for d in shown} and {d["reason"] for d in shown} == {"low"}
    assert "4 açık iş" in (await told(app))[0]
    assert await look(app, NOW + timedelta(hours=6)) is None  # once a week
    assert await unsaid.rate(app.signals, "k7", True, NOW) and await unsaid.rate(app.signals, "k6", False, NOW)
    assert not await unsaid.rate(app.signals, "k7", False, NOW) and not await unsaid.rate(app.signals, "k0-none", True, NOW)
    assert await app.proactivity.preference_scores() == {"signal_todo": 1}  # the kind is told more readily; silence that was right changes nothing
    assert len(await unsaid.listed(app.signals, NOW)) == 2
    await look(app, NOW + timedelta(days=7))
    assert not {"k7", "k6"} & {d["key"] for d in await unsaid.listed(app.signals, NOW + timedelta(days=7))}


async def test_with_nothing_untold_nothing_is_asked(app, local):
    assert await look(app) is None and await told(app) == []


@pytest.fixture
async def meeting(app, local):
    app.config.meeting_texts.enabled = True
    await app.meeting_texts.start()
    private = app.meeting_texts.app.store

    async def held(day, done="v1", mine=2, theirs=1, project="garden", name=""):
        name = name or f"{project}-{day.date()}.md"
        await private.execute("INSERT INTO meeting_due(file, done) VALUES(?,?)", (name, done))
        await private.execute("INSERT INTO meeting_points VALUES(?,'p',0,'task','t','h','','me',?,?)", (name, project, day.date().isoformat()))
        for n in range(mine + theirs):
            await untold(app, f"meeting:{name}:{n}", source="meeting", value=0.9, project=project, owner="me" if n < mine else "them", since=day, next_check=OLD.isoformat())
            await app.store.execute("UPDATE signals SET fields = json_object('notes', json_array(?)) WHERE key = ?", (name, f"meeting:{name}:{n}"))
    return held


async def test_a_meeting_leaves_one_notice_when_its_notes_are_read(app, meeting):
    await meeting(OLD)
    assert (await look(app)).startswith("after:")
    assert "sana 2, başkalarına 1" in (await told(app))[0]
    assert all(r["next_check"] > NOW.isoformat() for r in await rows(app))
    assert not (await look(app, NOW + timedelta(hours=3)) or "").startswith("after:")
    assert (await app.signals.sight(NOW))["in_part"] == {}


async def test_two_meetings_of_one_day_are_told_apart(app, meeting):
    await meeting(OLD)
    await meeting(OLD, mine=3, theirs=0, project="garden", name="later.md")
    app.signals.cfg.gap_minutes = 0
    await look(app)
    await look(app, NOW + timedelta(hours=1))
    assert sorted(t.split("okundu: ")[1].split(" iş")[0] for t in await told(app)) == ["sana 2, başkalarına 1", "sana 3, başkalarına 0"]


async def test_the_assistant_knows_how_many_notes_wait(app, meeting):
    await meeting(OLD)
    await meeting(NOW - timedelta(days=4), done="")
    assert (await app.signals.sight(NOW))["in_part"]["meeting notes"] == {"seen": 2, "read": 1, "waiting": 1}


@pytest.mark.parametrize("how", [{"done": ""}, {"mine": 0}, {"mine": 1, "theirs": 0}, {"days": 9}])
async def test_no_such_notice_when_unread_old_or_not_worth_one(app, meeting, how):
    await meeting(NOW - timedelta(days=how.pop("days", 2)), **how)
    assert not (await look(app) or "").startswith("after:")


async def test_access_understanding_and_usefulness_are_told_apart(app):
    since = (NOW - timedelta(days=7)).isoformat()
    empty = await unsaid.quality(app.signals, since)
    assert [empty[k]["share"] for k in ("access", "understanding", "usefulness")] == [None, None, None]
    for n, value in enumerate(("useful", "useless", "known", "wrong")):
        await app.store.execute("INSERT INTO proactive_feedback(suggestion_id, value, created_at) VALUES(?,?,?)", (f"s{n}", value, NOW.isoformat()))
    await app.store.execute("INSERT INTO signal_closings(key, at, how, by, proof, right, right_at) VALUES('k', ?, 'done', 'link', 'p', 1, ?)", (NOW.isoformat(), NOW.isoformat()))
    got = await unsaid.quality(app.signals, since)
    assert got["understanding"] == {"answers": 5, "right": 4, "share": 0.8}
    assert (got["usefulness"]["useful"], got["usefulness"]["share"], got["access"]["share"]) == (1, 0.25, None)

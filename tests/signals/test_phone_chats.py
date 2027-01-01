"""Chats with one person become private duties: read on this computer, never certain, never shown to another model."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

from sentient.signals import readers
from tests.signals.test_signals import NOW, asks, look, rows, talk, told


def chat(*said, name="Eva", group=False, key="c1") -> dict:
    """``(who, text, hours ago)``, oldest first."""
    return {"id": key, "app": "org.chat", "name": name, "group": group, "messages": [
        {"id": i, "who": who, "text": text, "at": (NOW - timedelta(hours=h)).isoformat(), "late": False} for i, (who, text, h) in enumerate(said, 1)]}


def only_the_phone(app) -> None:
    work = app.config.worklog
    work.roots, work.secret_files = [], []
    work.claude_code_dir = work.codex_dir = work.joplin_db = work.odoo_database = ""


async def heard(app, *chats, now=NOW):
    found = readers.phone(list(chats), "Mia", now)
    return await look(app, now, conversations=found.conversations, events=found.events)


def test_groups_and_a_running_talk_are_left_alone():
    found = readers.phone([chat(("Eva", "Hi all", 1), group=True), chat(("Eva", "Can you call the plumber?", 0), key="c2"),
                           chat(("You", "On my way now", 2), ("Eva", "Great, see you", 1), key="c3")], "Mia", NOW)
    assert found.coverage["phone"].filtered == {"group": 1}
    assert [(c.busy, c.partly, c.private) for c in found.conversations] == [(True, True, True), (False, True, True)]
    assert [m.mine for m in found.conversations[1].messages] == [True, False] and len(found.events) == 2


def test_somebody_called_ben_is_not_the_user():
    """``Ben`` is Turkish for "I" and a name. What the source says goes first, then whose conversation it is."""
    def who(name, other, **said):
        one = chat((name, "Can you call the plumber?", 3), name=other)
        one["messages"][0] |= said
        return readers.phone([one], "Mia", NOW).conversations[0].messages[0].mine

    assert not who("Ben", "Ben", mine=False) and not who("Ben", "Ben", mine=None) and not who("You", "Eva", mine=False)
    assert who("", "Ben", mine=True) and who("You", "Ben", mine=None) and who("Ben", "Eva", mine=None)


async def test_a_request_is_told_as_something_uncertain_and_kept_private(app, local):
    local.open = [asks("Can you send me the lease tonight?", task="Kira sözleşmesini gönder")]
    await heard(app, chat(("Eva", "Can you send me the lease tonight?", 5)))
    assert "answers can't be seen" in local.texts[0]
    [row] = await rows(app)
    assert (row["kind"], row["private"], row["source"], row["person"]) == ("waiting_on_you", 1, "phone", "Eva")
    assert await app.signals.shared() == []
    later = NOW + timedelta(days=4)
    await heard(app, chat(("Eva", "Can you send me the lease tonight?", 5)), now=later)
    [text] = await told(app)
    assert text.startswith("Eva telefonda senden bunu istedi") and "göremiyorum" in text and "lease tonight" not in text


async def test_when_the_talk_went_on_nothing_is_told_and_the_guess_ends_by_itself(app, local):
    first = ("Eva", "Can you send me the lease tonight?", 5)
    local.open = [asks(first[1], task="Kira sözleşmesini gönder")]
    await heard(app, chat(first))
    local.open = []
    await heard(app, chat(first, ("Eva", "The weather is lovely here", 1)))
    [row] = await rows(app)
    assert row["closed_at"] is None and row["next_check"] is None  # maybe answered: neither over nor worth a word
    await look(app, NOW + timedelta(days=5))
    assert await told(app) == []
    await look(app, NOW + timedelta(days=readers.PHONE_DAYS + 1))
    assert (await rows(app))[0]["closed_as"] == "faded"


async def test_a_message_that_shows_it_is_over_closes_it(app, local):
    first = ("Eva", "Can you send me the lease tonight?", 5)
    local.open = [asks(first[1])]
    await heard(app, chat(first))
    local.open, local.settled = [], "found the lease myself"
    await heard(app, chat(first, ("Eva", "No need, I found the lease myself", 1)))
    assert (await rows(app))[0]["closed_as"] == "done"


async def test_the_same_matter_in_a_mail_is_named_and_not_merged(app, local):
    local.open = [asks("Please send the signed lease", task="Send the signed lease")]
    await look(app, conversations=[talk(("Ann", "Please send the signed lease", 3))])
    local.open = [asks("Please send the signed lease", task="Send the signed lease")]
    await heard(app, chat(("Eva", "Please send the signed lease", 5)))
    mail, phone = sorted(await rows(app), key=lambda r: r["source"])
    assert mail["closed_at"] is None and json.loads(phone["fields"])["like"] == mail["key"]
    row = await app.store.fetchone("SELECT * FROM signals WHERE key = ?", (phone["key"],))
    assert "Açık duran başka bir işle aynı olabilir (posta" in (await app.signals._words(row, NOW))[0]


async def test_only_when_turned_on_and_never_past_the_day_s_questions(app, local, monkeypatch):
    calls = []

    async def letters(_since):
        calls.append(1)
        return [chat(("Eva", "Can you call the plumber today?", 5))]

    monkeypatch.setattr(app.handset, "letters", letters)
    only_the_phone(app)
    now = datetime.now(UTC) + timedelta(hours=9)
    await app.signals.look(now)
    assert not calls
    app.config.handset.duties, app.config.signals.judgements_per_day = True, 0
    await app.signals.look(now)
    assert calls and not local.asked and await rows(app) == []


async def test_messages_that_cannot_be_read_are_not_taken_for_none(app, local):
    only_the_phone(app)
    app.config.handset.duties = True  # the phone's store isn't open
    assert "phone" in (await app.signals.look(NOW))["unavailable"]

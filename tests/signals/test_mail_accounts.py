"""A second mail account beside the first: same rules, still only on this computer, and one that fails takes nothing away."""

from __future__ import annotations

from datetime import timedelta

import pytest

from sentient.signals import readers
from sentient.signals.readers import Mailbox, Unavailable
from tests.signals.test_signals import NOW, mail

HOME, WORK = "mia@home.test", "mia@shop.test"


@pytest.fixture
def two(app, local, monkeypatch):
    cfg = app.config.signals
    cfg.enabled, cfg.mail_account, cfg.more_mail_accounts = True, "work", ["home", "work", "home"]
    held: dict[str, list[tuple[bytes, str]] | None] = {"work": [], "home": []}
    own = {"work": WORK, "home": HOME}

    def all_threads(self, days, waiting):
        if (mails := held[self.account]) is None:
            raise Unavailable("The mailbox couldn't be opened.")
        self.headers = {("INBOX", 1, i): readers._headers(raw, own[self.account]) for i, (raw, _) in enumerate(mails)}
        for h, (_, body) in zip(self.headers.values(), mails, strict=True):
            h["body"] = body
        return readers._threads(self.headers), own[self.account]

    monkeypatch.setattr(Mailbox, "_all_threads", all_threads)
    monkeypatch.setattr(Mailbox, "whole", lambda self, place, most: self.account.encode())
    return held


async def waiting(app) -> set[str]:
    return {r["key"] for r in await app.store.fetchall("SELECT key FROM signal_waiting WHERE source = 'mail'")}


async def test_both_accounts_are_read_and_each_is_counted(app, two):
    app.config.signals.judgements_per_day = 0
    day = NOW - timedelta(days=1)
    two["work"].append((mail("Ann <ann@acme.test>", WORK, "Offer", day, "1"), "Can you send the offer?"))
    two["home"].append((mail("Tom <tom@club.test>", HOME, "Key", day, "2"), "Can you bring the key?"))
    assert [b.account for b in app.signals.mailboxes()] == ["work", "home"]
    await app.signals.look(NOW)
    assert len(await waiting(app)) == 2
    seen = await app.signals.coverage()
    assert seen["mail"]["seen"] == 1 and seen["mail:home"]["seen"] == 1


async def test_an_account_that_cannot_be_opened_takes_nothing_off_the_list(app, two):
    app.config.signals.judgements_per_day = 0
    day = NOW - timedelta(days=1)
    two["work"].append((mail("Ann <ann@acme.test>", WORK, "Offer", day, "1"), "Can you send the offer?"))
    two["home"].append((mail("Tom <tom@club.test>", HOME, "Key", day, "2"), "Can you bring the key?"))
    await app.signals.look(NOW)
    before = await waiting(app)
    two["home"] = None
    await app.signals.look(NOW)
    assert await waiting(app) == before and len(before) == 2
    two["home"] = []  # opened again, and the mail is in the bin now
    await app.signals.look(NOW)
    assert len(await waiting(app)) == 1


async def test_files_come_from_the_account_the_mail_lies_in(app, two):
    day = NOW - timedelta(days=1)  # both lie in INBOX under the same number
    two["work"].append((mail("Ann <ann@acme.test>", WORK, "Offer", day, "1"), "a"))
    two["home"].append((mail("Tom <tom@club.test>", HOME, "Key", day, "2"), "b"))
    for box in app.signals.mailboxes():
        box.threads(21)
    for own, account in (("<1>", b"work"), ("<2>", b"home")):
        assert app.signals.whole_mail(readers.Message("x", False, "", "", "", own, ("INBOX", 1, 0)), 10) == account


async def test_a_conversation_in_both_is_read_once_where_it_went_on(app, two):
    app.config.signals.judgements_per_day = 0
    first, day = NOW - timedelta(days=2), NOW - timedelta(days=1)
    start = (mail("Ann <ann@acme.test>", f"{WORK}, {HOME}", "Offer", first, "1"), "Can you send the offer?")
    two["home"].append(start)
    two["work"] += [start, (mail(WORK, "Ann <ann@acme.test>", "Re: Offer", day, "2", "<1>"), "Here it is.")]
    await app.signals.look(NOW)
    rows = await app.store.fetchall("SELECT written FROM signal_waiting WHERE source = 'mail'")
    assert [r["written"][:10] for r in rows] == [day.date().isoformat()]

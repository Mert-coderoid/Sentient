"""Before the user hears of something a model found in their mail: is it really that side's to do, and did they answer since?

Reading a whole conversation and naming what is open in it is a wide question, and a small model gets many of them wrong.
Here each thing it found is held against the mails once more with narrow questions, each about one sentence or one later
mail. What doesn't pass is not thrown away: it stays on the list as unsure, and nobody is disturbed for it. Only when two
questions agree that it is settled, it is closed."""

from __future__ import annotations

import json
from typing import Any

from sentient.memory.vectors import cosine, unpack
from sentient.signals.judge import Message, NotJudged
from sentient.signals.readers import Event, firm

KINDS = ("waiting_on_you", "promised", "waiting_on_them", "promised_to_you")
WHO, ANSWERED, UNCHECKED = "who", "answered", "unchecked"  # why something is unsure
LETTERS, AT_LEAST = 3, 0.35   # later mails one duty is held against, and how near in meaning they must be
TRIES = 3
AROUND = 350                  # characters of the mail shown on both sides of the sentence


def vetted(duty: Any) -> bool:
    return duty["source"] == "mail" and duty["kind"] in KINDS


def doubt(duty: Any) -> str:
    """Why this may not be open at all; "" when nothing speaks against it."""
    if not vetted(duty):
        return ""
    found = json.loads(duty["fields"] or "{}").get("vetted")
    return found["doubt"] if found and found["mark"] == duty["mark"] else UNCHECKED


def _thread(key: str) -> str:
    return ":".join(key.split(":")[:2])


def _sides(people: Any) -> set[str]:
    return {firm(a) or a for a in people if a}


def later_letters(duty: Any, letters: list[Event]) -> list[Event]:
    """What the side that has to act wrote to the other one since, in whichever conversation."""
    here = _thread(duty["key"])
    sides = _sides([duty["address"], *(a for e in letters if _thread(e.ref) == here for a in e.people)])
    return [e for e in letters if e.at > (duty["since"] or "") and e.mine is (duty["owner"] == "me") and (_thread(e.ref) == here or sides & _sides(e.people))]


def wanted(duty: Any, letters: list[Event]) -> bool:
    """Whether it has to be looked at, for the first time or because that side wrote again."""
    found = json.loads(duty["fields"] or "{}").get("vetted")
    if not vetted(duty):
        return False
    return not found or found["mark"] != duty["mark"] or max((e.at for e in later_letters(duty, letters)), default="") > found["upto"]


def _passage(text: str, quote: str) -> str:
    """The sentence, marked, with what stands around it."""
    text, quote = " ".join(text.split()), " ".join(quote.split())
    at = text.lower().find(quote.lower())
    if at < 0:
        return f">>>{quote}<<<"
    end = at + len(quote)
    return f"{text[max(0, at - AROUND):at]}>>>{text[at:end]}<<<{text[end:end + AROUND]}"


async def vet_next(book: Any, letters: list[Event]) -> bool:
    """Look at one thing, first what the user would hear of next. ``book`` is the :class:`~sentient.signals.ledger.Ledger`."""
    letters = [e for e in letters if e.source == "mail"]
    rows = await book.store.fetchall(
        f"SELECT * FROM signals WHERE closed_at IS NULL AND source = 'mail' AND kind IN ({','.join('?' * len(KINDS))})"
        " ORDER BY COALESCE(next_check, '9999'), since", KINDS)
    for duty in rows:
        name = f"vet:{duty['key']}"
        if not wanted(duty, letters) or book.failures.get(name, 0) >= TRIES:
            continue
        after = later_letters(duty, letters)
        near = await _nearest(book, duty, after)
        if near is None:
            continue  # their meaning isn't known yet: that is no answer
        try:
            why = await _look(book, duty, letters, near)
        except NotJudged:
            book.failures[name] = book.failures.get(name, 0) + 1
            raise
        if why is not None:
            found = {"mark": duty["mark"], "upto": max((e.at for e in after), default=""), "doubt": why}
            await book.store.execute("UPDATE signals SET fields = json_set(fields, '$.vetted', json(?)) WHERE key = ?", (json.dumps(found), duty["key"]))
            await book._count(f"vetted:{why or 'open'}")
        return True
    return False


async def _nearest(book: Any, duty: Any, after: list[Event]) -> list[tuple[bool, Event]] | None:
    """``(same conversation, mail)`` of those most likely to settle it."""
    here = _thread(duty["key"])
    if not book.by_meaning:
        return [(_thread(e.ref) == here, e) for e in sorted(after, key=lambda e: (_thread(e.ref) == here, e.at), reverse=True)[:LETTERS]]
    if not after:
        return []
    known = {r["ref"]: r["vector"] for r in await book.store.fetchall(
        f"SELECT ref, vector FROM signal_events WHERE ref IN ({','.join('?' * len(after))})", [e.ref for e in after])}
    if duty["vector"] is None or any(known.get(e.ref) is None for e in after):
        return None
    of = unpack(duty["vector"])
    scored = sorted(((cosine(of, unpack(known[e.ref])), _thread(e.ref) == here, e) for e in after), key=lambda s: (s[0], s[2].at), reverse=True)
    return [(same, e) for score, same, e in scored if same or score >= AT_LEAST][:LETTERS]


async def _look(book: Any, duty: Any, letters: list[Event], near: list[tuple[bool, Event]]) -> str | None:
    """Why it is unsure, "" when it is open, None when it was closed."""
    if await book.store.fetchone("SELECT 1 FROM signal_closings WHERE key = ? AND right = 0", (duty["key"],)):
        return ""  # the user said that it is open
    promise = duty["kind"] in ("promised", "promised_to_you")
    here = _thread(duty["key"])
    said = next((e for e in letters if _thread(e.ref) == here and e.at == duty["since"]), None)
    if said is None:
        return UNCHECKED  # its mail is out of reach, and so may be the answer to it
    passage = _passage(said.text, duty["quote"])
    by_them = (duty["owner"] == "me") is not promise
    writer, reader = (duty["person"] or duty["address"], book.me) if by_them else (book.me, duty["person"] or duty["address"])
    if await book._ask(book.model.who, writer, reader, passage) != ("writer" if promise else "reader"):
        return WHO
    for same, e in near:
        quote = await book._ask(book.model.answered, duty["text"], passage, promise, e)
        if not quote:
            continue
        who = book.me if e.mine else duty["person"] or e.address
        proof = await book._ask(book.model.settled, duty["text"], [Message(who, e.mine, e.at, e.text)])
        if proof and not await book._still_open(duty, proof, {e.at}):
            await book.close(duty["key"], "reply" if same else "link", quote[:200], shown_at=e.at, ref="" if same else e.ref)
            return None
        return ANSWERED
    # "no answer" is wrong once that side wrote in the very conversation, whatever a model makes of it
    return ANSWERED if not promise and any(same for same, _ in near) else ""

"""What is open and what holds: duties in ``signals``, lasting knowledge in the memory's ``facts``.

The local model reads each new version of a conversation once and only marks sentences. Of the user's own notes it only
picks lines; the timed check-in, which may see those notes anyway, sorts them in the same request. Everything that has
consequences is decided here by code: whose duty it is, when to look at it again, what replaces what, and when
something is over. Over needs proof: the words of a later message, the source's own state, or the user saying so.
A source that can't be read, an entry that is no longer listed or a model that doesn't answer proves nothing.

Mail and private projects stay in ``signals`` with ``private`` set. Only shareable notes teach the memory something,
because memories can enter the prompts of the models the user chose."""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

from sentient.llm.locality import runs_here
from sentient.memory.vectors import cosine, pack, unpack
from sentient.signals.dates import named_days
from sentient.signals.judge import LocalModel, Message, Open, contains, plain
from sentient.signals.readers import Conversation, Event, Note, _hash
from sentient.tools.builtin.time_tool import resolve_tz
from sentient.worklog.readers import clean

log = logging.getLogger(__name__)

LASTING = ("decision", "rule", "preference", "owns")
NOTE_KINDS = {"promise": "promised", "waiting": "waiting_on_them", "todo": "todo", "research": "research"}
QUIET_DAYS = {"promised": 3, "todo": 14, "agent_waiting": 0}   # without a day: when a word is worth it
CANDIDATE, CANDIDATE_DAYS, CANDIDATES_SHOWN = "candidate", 3, 6
LINES_AT_ONCE, CHARS_AT_ONCE = 12, 2500
ALIKE = 0.6                 # bge-m3: below this two short texts are hardly ever about one matter
SAME_ADDRESS = 0.45         # a mail between the same two people
SAME_DUTY = 0.7             # asked again in the same conversation, in other words: 0.75 and more, another matter up to 0.65
COMPARED = 2                # older memories a new one is compared with
_REFS = re.compile(r"(?<![\w/])(?:[\w.-]+)?#\d{1,6}\b|\b(?=[0-9a-f]*\d)(?=\d*[a-f])[0-9a-f]{7,40}\b")

Allow = Callable[[], Awaitable[bool]]


class OutOfTurns(Exception):
    """No more questions for the local model in this look or today. What is left waits for the next one."""


def references(text: str) -> set[str]:
    """Ticket numbers and commit ids: two texts of one project with the same one speak of the same thing."""
    return {m[0].lower() for m in _REFS.finditer(text or "")}


class Ledger:
    """One look's work on the stored state. ``allow`` counts and limits every question to the local model."""

    def __init__(self, app: Any, model: LocalModel | None, allow: Allow | None, now: datetime):
        self.app, self.model, self.allow, self.now = app, model, allow, now
        self.store = app.store
        self.zone = resolve_tz(app.config.assistant.timezone)
        self.today: date = now.astimezone(self.zone).date()
        self.me = app.config.assistant.user_name or "the user"

    async def _ask(self, question: Callable, *args: Any) -> Any:
        if not await self.allow():
            raise OutOfTurns
        return await question(*args)

    async def _count(self, name: str) -> None:
        await self.app.signals.count(name, 1, self.now)

    def _at(self, day: date) -> str:
        return datetime.combine(day, time(), self.zone).astimezone(UTC).isoformat()

    def end_of(self, day: date) -> datetime:
        return datetime.combine(day, time(23, 59), self.zone)

    async def seen(self, key: str, mark: str = "") -> bool:
        return await self.store.fetchone("SELECT 1 FROM signal_verdicts WHERE key = ? AND mark = ?", (key, mark)) is not None

    async def note_seen(self, key: str, mark: str = "", said: Any = None) -> None:
        await self.store.execute("INSERT OR REPLACE INTO signal_verdicts(key, mark, said, at) VALUES(?,?,?,?)",
                                 (key, mark, json.dumps(said, ensure_ascii=False), self.now.isoformat()))

    async def _vector(self, text: str) -> list[float] | None:
        """Its meaning, by an embedding model on this computer only: the text may be private."""
        try:
            if not runs_here(self.app.config, self.app.llm.model_for("embedding")):
                return None
            return (await self.app.llm.embed([text]))[0]
        except Exception as exc:
            log.warning("a duty could not be compared by meaning: %s", type(exc).__name__)
            return None

    # ------------------------------------------------------------------ duties
    def next_check(self, kind: str, since: str, due: str) -> str | None:
        """When a word about it helps: the day before a day of the user's own, the day after one of somebody else's."""
        cfg = self.app.config.proactivity.followups
        theirs = kind in ("waiting_on_them", "promised_to_you")
        if due:
            return self._at(date.fromisoformat(due) + timedelta(days=1 if theirs else -1))
        wait = cfg.waiting_on_them_days if theirs else {"waiting_on_you": cfg.waiting_on_you_days, **QUIET_DAYS}.get(kind)
        return None if wait is None else (datetime.fromisoformat(since) + timedelta(days=wait)).astimezone(UTC).isoformat()

    async def open(self, *, key: str, kind: str, source: str, project: str, private: bool, text: str, quote: str, since: str,
                   due: str, person: str = "", address: str = "", done_when: str, fields: dict | None = None) -> None:
        """Write a duty down, or bring it up to date. One that was closed opens again only for something said later."""
        old = await self.store.fetchone("SELECT mark, since, closed_at FROM signals WHERE key = ?", (key,))
        mark, stamp = _hash(quote, due), self.now.isoformat()
        if old and old["closed_at"] and old["since"] and since <= old["since"]:
            return
        if old and old["mark"] == mark and not old["closed_at"]:
            await self.store.execute("UPDATE signals SET last_seen = ?, project = ?, private = ? WHERE key = ?",
                                     (stamp, project, int(private), key))
            return
        vector = await self._vector(text if quote in text else f"{text}\n{quote}")
        owner = "them" if kind in ("waiting_on_them", "promised_to_you") else "me"
        await self.store.execute(
            "INSERT INTO signals(key, kind, source, project, text, private, value, mark, due_at, first_seen, last_seen, owner, person,"
            " address, quote, since, next_check, done_when, fields, vector) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)"
            " ON CONFLICT(key) DO UPDATE SET kind = excluded.kind, source = excluded.source, project = excluded.project,"
            " text = excluded.text, private = excluded.private, value = excluded.value, mark = excluded.mark, due_at = excluded.due_at,"
            " last_seen = excluded.last_seen, owner = excluded.owner, person = excluded.person, address = excluded.address,"
            " quote = excluded.quote, since = excluded.since, next_check = excluded.next_check, done_when = excluded.done_when,"
            " fields = excluded.fields, vector = excluded.vector, closed_at = NULL, closed_as = NULL, proof = NULL, missed = NULL",
            (key, kind, source, project, text, int(private), 0.82, mark, due or None, stamp, stamp, owner, person, address, quote, since,
             self.next_check(kind, since, due), done_when, json.dumps(fields or {}, ensure_ascii=False), pack(vector) if vector else None))
        await self._count(f"event:{source}")
        await self._count(f"duty:{owner}")

    async def close(self, key: str, how: str, proof: str) -> bool:
        return await close(self.app, key, how, proof, self.now)

    async def conversation(self, c: Conversation) -> None:
        """Read a version of a conversation: what each side still has to do, and whether something open is over."""
        days: dict[str, str] = {}
        for m in c.messages:
            days |= named_days(m.text, datetime.fromisoformat(m.at).astimezone(self.zone).date())
        summary, found = await self._ask(self.model.read, c.messages, self.today, dict(sorted(days.items())))
        if c.turns:
            found = [o for o in found if o.mine and not o.promise][:1]
            for duty in found:
                await self._from_conversation(c.key, c, duty, duty.said.at)
            if not found:  # it speaks only when answered, so what it asked before is answered
                await self.close(c.key, "done", f"{self.me}, {c.messages[-1].at[:10]}")
        else:
            before = await self.store.fetchall(
                "SELECT key, text, quote, since, owner, vector FROM signals WHERE key LIKE ? AND closed_at IS NULL", (f"{c.key}:%",))
            for duty in found:
                old = await self._same_duty(duty, before)
                before = [b for b in before if b is not old]
                # asked again: it waits since the first time
                await self._from_conversation(old["key"] if old else f"{c.key}:{_hash(duty.quote)}", c, duty, old["since"] if old else duty.said.at)
            for old in before:
                later = [m for m in c.messages if m.at > old["since"]]
                if later and (proof := await self._ask(self.model.settled, old["text"], later)):
                    await self.close(old["key"], "done", clean(proof, 200))
                # else it stays: that the model didn't list it again proves nothing
        await self.note_seen(c.key, c.mark, {"summary": clean(summary, 300), "open": [
            {"owner": "me" if o.mine else "them", "task": clean(o.task, 200), "due": o.deadline} for o in found]})
        await self._count("needs_user" if any(o.mine for o in found) else "waits_for_others" if found else "needs_nobody")

    async def _same_duty(self, duty: Open, before: list[Any]) -> Any:
        """The open row of this conversation that ``duty`` is about, if there is one."""
        rows = [b for b in before if (b["owner"] == "me") is duty.mine]
        for b in rows:
            if clean(duty.quote, 300) == b["quote"]:
                return b
        vector = await self._vector(f"{duty.task}\n{duty.quote}") if any(b["vector"] for b in rows) else None
        scored = [(cosine(vector, unpack(b["vector"])), i) for i, b in enumerate(rows) if b["vector"]] if vector else []
        score, i = max(scored, default=(0.0, 0))
        return rows[i] if score >= SAME_DUTY else None

    async def _from_conversation(self, key: str, c: Conversation, duty: Open, since: str) -> None:
        if c.turns:
            kind = "agent_waiting"
        elif duty.mine:
            kind = "promised" if duty.promise else "waiting_on_you"
        else:
            kind = "promised_to_you" if duty.promise else "waiting_on_them"
        person = c.person if duty.said.mine else duty.said.who
        await self.open(key=key, kind=kind, source=c.source, project=c.project, private=c.private, text=clean(duty.task, 300),
                        quote=clean(duty.quote, 300), since=since, due=duty.deadline, person=person, address=c.address,
                        done_when="reply" if duty.mine else "their_reply")

    # ------------------------------------------------------------------ notes
    async def notes(self, note: Note) -> None:
        """Pick the lines of a shareable note worth sorting: a few at a time, so a long entry takes several looks. Private
        notes are left alone: nothing on this computer sorts them well enough."""
        if note.private:
            return
        lines, size = [], 0
        for line in note.lines:
            if await self.seen(f"line:{line.key(note.project)}"):
                continue
            if len(lines) == LINES_AT_ONCE or (lines and size + len(line.text) > CHARS_AT_ONCE):
                break
            lines.append(line)
            size += len(line.text)
        if not lines:
            return
        picked = {i for i, _ in await self._ask(self.model.sort, [line.text for line in lines])}
        for i, line in enumerate(lines):
            await self.note_seen(f"line:{line.key(note.project)}", said={
                "state": CANDIDATE, "text": line.text, "project": note.project, "source": note.source, "path": note.path,
                "day": line.said.isoformat(), "due": line.due.isoformat() if line.due else ""} if i in picked else None)
        await self._count("notes_read")

    async def candidates(self) -> dict[str, dict]:
        """Lines the local model picked that nobody has sorted yet, newest first. Half of its picks are mere reports, so
        none counts before the check-in's model has sorted it."""
        rows = await self.store.fetchall(
            "SELECT key, said FROM signal_verdicts WHERE key LIKE 'line:%' AND json_extract(said, '$.state') = ? AND at >= ?"
            " ORDER BY at DESC, rowid DESC LIMIT ?", (CANDIDATE, (self.now - timedelta(days=CANDIDATE_DAYS)).isoformat(), CANDIDATES_SHOWN))
        return {r["key"]: json.loads(r["said"]) for r in rows}

    async def keep(self, shown: dict[str, dict], answers: Any) -> None:
        """Store what the check-in's model made of the lines it was shown. Its words must stand in the line; a line it
        left out was a report."""
        said = {str(a.get("id")): a for a in answers if isinstance(a, dict)} if isinstance(answers, list) else {}
        for key, line in shown.items():
            answer = said.get(key.removeprefix("line:"), {})
            kind, words = answer.get("kind"), clean(answer.get("words"), 400)
            if not contains(line["text"], words):
                kind = None
            if kind in LASTING:
                await self._learn(line, words, kind)
            elif kind in NOTE_KINDS:
                by = str(answer.get("by") or "").strip()
                others = bool(by) and plain(by) not in (plain(self.me), "me", "the user") and contains(line["text"], by, 1)
                said_on = date.fromisoformat(line["day"])
                await self.open(
                    key=key.replace("line:", "note:"), kind=NOTE_KINDS["waiting" if others else kind], source=line["source"], project=line["project"],
                    private=False, text=words, quote=words, since=self._at(said_on), due=line["due"] or next(iter(named_days(words, said_on)), ""),
                    person=by if others else "", done_when="report")
            else:
                kind = None
            await self.note_seen(key, said=line | {"state": kind or "report"})
            await self._count("note_lines_kept" if kind else "note_lines_dropped")

    async def _learn(self, line: dict, words: str, kind: str) -> None:
        """Keep a decision, rule, preference or possession as a memory, in the user's own words and with its day."""
        memory = self.app.memory
        if memory is None or "[hidden]" in words or "[mail]" in words:
            return
        folder = await self.store.fetchone(
            "SELECT d.id, d.scope FROM folders d WHERE ? LIKE d.path || '/%' ORDER BY LENGTH(d.path) DESC LIMIT 1", (line["path"],))
        ref = {"kind": "note", "title": f"{line['project']}, {line['day']}", "path": line["path"], "quote": line["text"], "day": line["day"],
               "says": kind, **({"folder_id": folder["id"]} if folder else {})}
        saved = await memory.remember(f"{line['project']}: {words}", source=f"folder:{folder['id']}" if folder else line["source"],
                                      use_llm=False, scope=folder["scope"] if folder else None, ref=ref)
        if saved["action"] != "ADD":
            return
        await self._count(f"learned:{kind}")
        near = await memory.recall(saved["content"], top_k=COMPARED + 1, min_similarity=ALIKE, track=False)
        for other in [n for n in near if n["id"] != saved["id"]][:COMPARED]:
            await self.note_seen(f"compare:{saved['id']}:{other['id']}")

    async def compare(self, limit: int = 1) -> None:
        """Settle how a new memory relates to an older one. The later day wins, not the one learned later."""
        rows = await self.store.fetchall("SELECT key FROM signal_verdicts WHERE key LIKE 'compare:%' AND said = 'null' LIMIT ?", (limit,))
        for row in rows:
            a, b = [await self.app.memory.get_fact(int(i)) for i in row["key"].split(":")[1:]]
            relation = "gone"
            if a and b and a.get("state", "current") == b.get("state", "current") == "current":
                older, newer = sorted((a, b), key=_day)
                relation = await self._ask(self.model.relate, f"({_day(older)}) {older['content']}", f"({_day(newer)}) {newer['content']}")
                if relation == "replaces":
                    await self.app.memory.supersede(newer["id"], older["id"])
                elif relation == "conflicts":
                    await self._conflict(older, newer)
                await self._count(f"relation:{relation}")
            await self.note_seen(row["key"], said=relation)

    async def _conflict(self, older: dict, newer: dict) -> None:
        """Both stay true until the user says otherwise; the check-in decides whether it is worth a word."""
        text = f"{_day(older)}: {older['content']}\n{_day(newer)}: {newer['content']}"
        await self.open(key=f"conflict:{older['id']}:{newer['id']}", kind="conflict", source="memory", project="", private=False,
                        text=clean(text, 420), quote=clean(newer["content"], 300), since=self.now.isoformat(), due="", done_when="report")

    async def settle_conflicts(self) -> None:
        """Two memories no longer contradict each other once one of them stopped holding."""
        for row in await self.store.fetchall("SELECT key FROM signals WHERE kind = 'conflict' AND closed_at IS NULL"):
            facts = [await self.app.memory.get_fact(int(i)) for i in row["key"].split(":")[1:]] if self.app.memory else []
            if facts and not all(f and f["state"] == "current" for f in facts):
                await self.close(row["key"], "done", "One of the two no longer holds")

    # ------------------------------------------------------------------ progress
    async def link(self, events: list[Event]) -> None:
        """Find which open duty a later event is about: by a shared number, else by meaning and then the local model's
        word. The same customer or project alone is never enough; a different one speaks against it."""
        duties = await self.store.fetchall(
            "SELECT * FROM signals WHERE closed_at IS NULL AND done_when IN ('reply', 'their_reply', 'report') AND kind != 'conflict'")
        for e in sorted(events, key=lambda e: e.at, reverse=True):
            if await self.seen(f"event:{e.ref}"):
                continue
            # what a shared duty shows a model must not come from a private event
            able = [d for d in duties if (d["since"] or "") < e.at and (d["private"] or not e.private) and not self._apart(d, e)
                    and (e.mine or d["owner"] == "them") and d["key"].split(":")[1] not in e.ref.split(":")]
            duty, sure = next((d for d in able if d["project"].lower() == e.project.lower()
                               and references(f"{d['text']} {d['quote']}") & references(e.text)), None), True
            if duty is None and able and (vector := await self._vector(e.text)):
                sure = False
                scored = sorted(((cosine(vector, unpack(d["vector"])), d) for d in able if d["vector"]), key=lambda s: s[0], reverse=True)
                duty = next((d for score, d in scored if score >= (SAME_ADDRESS if e.address and e.address == d["address"] else ALIKE)), None)
            stage = ""
            if duty is not None:
                stage = e.stage or "none"
                if not sure:
                    said = await self._ask(self.model.stage, duty["text"], e.text)
                    stage = (e.stage or said) if said else ""
                await self._count("linked" if stage else "not_linked")
            if stage:
                await self.store.execute("INSERT OR REPLACE INTO signal_evidence VALUES(?,?,?,?,?,?,?)",
                                         (duty["key"], e.ref, e.source, e.at, stage, clean(e.text, 200), int(e.private)))
                await self._maybe_over(duty, e, stage)
            await self.note_seen(f"event:{e.ref}", said={"duty": duty["key"], "stage": stage} if duty else None)

    @staticmethod
    def _apart(duty: Any, event: Event) -> bool:
        return bool(duty["project"] and event.project and duty["project"].lower() != event.project.lower()
                    and duty["source"] in ("journal", "claude_code") and event.source in ("journal", "git", "claude_code"))

    async def _maybe_over(self, duty: Any, event: Event, stage: str) -> None:
        """Code that is written, tested or committed is a step. Something between two people is over once a message
        from the one who owes it to the other shows it, the user's own task once the user's own record does."""
        between = bool(event.address) and event.address == duty["address"] and event.mine is (duty["owner"] == "me")
        own_record = duty["done_when"] == "report" and stage in ("live", "told") and event.source in ("journal", "joplin", "mail")
        if not (between or own_record):
            return
        who = self.me if event.mine else duty["person"] or event.address
        if proof := await self._ask(self.model.settled, duty["text"], [Message(who, event.mine, event.at, event.text)]):
            await self.close(duty["key"], "done", clean(proof, 200))


def _day(fact: dict) -> str:
    """The day a memory holds from, which is not the day it was learned."""
    return str((fact.get("ref") or {}).get("day") or fact["created_at"][:10])


async def close(app: Any, key: str, how: str, proof: str, now: datetime) -> bool:
    """Something is over, with what proves it. Its open notice goes away; the row stays as history."""
    done = await app.store.execute(
        "UPDATE signals SET closed_at = ?, closed_as = ?, proof = ?, next_check = NULL WHERE key = ? AND closed_at IS NULL",
        (now.isoformat(), how, proof, key))
    if not done.rowcount:
        return False
    await app.signals.count(f"closed:{how}", 1, now)
    await app.proactivity.settle(key, now)
    return True

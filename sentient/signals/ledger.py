"""What is open and what holds: duties in ``signals``, lasting knowledge in the memory's ``facts``.

What is new waits in ``signal_waiting`` until the local model has read it. It reads each version of a conversation once and only marks sentences. Of the user's own notes it only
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
from pathlib import Path
from typing import Any

from sentient.llm.locality import runs_here
from sentient.meeting_texts import points
from sentient.memory import scopes as memory_scopes
from sentient.memory.vectors import cosine, pack, unpack
from sentient.signals import attachments, talks
from sentient.signals.dates import named_days
from sentient.signals.judge import (
    LINE_CHARS,
    LocalModel,
    Message,
    ModelAway,
    NotJudged,
    Open,
    contains,
    passages,
    plain,
)
from sentient.signals.prepare import project_of
from sentient.signals.readers import NEW_DAYS, Conversation, Event, Everything, Note, _hash
from sentient.signals.texts import say
from sentient.tools.builtin.time_tool import resolve_tz
from sentient.worklog.readers import clean

log = logging.getLogger(__name__)

LASTING = ("decision", "rule", "preference", "owns", "rejected", "problem", "need", "solution")
ANSWERED = ("agreed", "declined")  # what the user said yes or no to: the words are the assistant's, the decision isn't
NOTE_KINDS = {"promise": "promised", "waiting": "waiting_on_them", "todo": "todo", "research": "research"}
QUIET_DAYS = {"promised": 3, "todo": 14, "agent_waiting": 0}   # without a day: when a word is worth it
CANDIDATE, SHOWN_AT_MOST = "candidate", 3
CANDIDATES_SHOWN, SHOWN_CHARS = 12, 3600  # of one check-in: together about 1200 tokens
SOON_DAYS, LATER = 3, 3     # a meeting, a date or work this near makes a project's words worth reading first
UNSURE = "unsure"           # picked, but it may say what is known already: that is settled before anyone sorts it
UNSURE_HOURS = 6            # then it is shown anyway
WAITS_FOR_CHECK_IN = f"key LIKE 'line:%' AND json_extract(said, '$.state') IN ('{CANDIDATE}', '{UNSURE}')"
WAITS_FOR_WORK = "key LIKE 'applied:%' AND said = 'null'"  # decisions whose traces in later work weren't looked for yet
FROM_TALKS = "json_extract(item, '$.message') IS NOT NULL"
TALK_CHARS, TALK_QUIET, TALKS_PER_DAY = 4000, timedelta(minutes=30), 20  # one question reads a whole stretch of a conversation
TWIN = timedelta(minutes=10)
LONG_BEFORE_CHARS = 150
WAITS_TO_COMPARE = "key LIKE 'compare:%' AND said = 'null'"
# of a task in Odoo events only show how far it has come: it is over when Odoo says so
CAN_BE_LINKED = "(done_when IN ('reply', 'their_reply', 'report') AND kind != 'conflict' OR kind IN ('due_task', 'open_task'))"
TRIES, TRIES_AT_MOST = 3, 10    # unusable answers in a row, then one try a day, then only the report shows it
LINES_AT_ONCE, CHARS_AT_ONCE = 12, 2500
ALIKE = 0.6                 # bge-m3: below this two short texts are hardly ever about one matter
SAME_ADDRESS = 0.45         # a mail between the same two people
SAME_DUTY = 0.7             # asked again in the same conversation, in other words: 0.75 and more, another matter up to 0.65
SAME_NUMBER = 2.0           # above every likeness
CANDIDATES_COMPARED = 3     # duties one event is compared with, until one fits
LATE_COMPARED = 3           # events a duty learned late is compared with, the most alike first
EVENT_CHARS = 1000
VECTORS_AT_ONCE = 40        # 0.1 to 0.8 s each without a graphics card; the rest waits for the next look
COMPARED = 2                # older memories a new one is compared with
_REFS = re.compile(r"(?<![\w/])(?:[\w.-]+)?#\d{1,6}\b|\b(?=[0-9a-f]*\d)(?=\d*[a-f])[0-9a-f]{7,40}\b")

Allow = Callable[[], Awaitable[bool]]


class OutOfTurns(Exception):
    """No more questions for the local model in this look or today. What is left waits for the next one."""


def references(text: str) -> set[str]:
    """Ticket numbers and commit ids. A ticket number means something only where it was given."""
    return {m[0].lower() for m in _REFS.finditer(text or "")}


class Ledger:
    """One look's work on the stored state. ``allow`` counts and limits every question to the local model."""

    def __init__(self, app: Any, model: LocalModel | None, allow: Allow | None, now: datetime, failures: dict[str, int] | None = None):
        self.app, self.model, self.allow, self.now = app, model, allow, now
        self.failures = {} if failures is None else failures
        self.asked = 0
        self._urgency: dict[str, int] = {}
        self.meets_soon = False
        self._meanings: dict[str, list[float]] = {}  # of the lines that wait, for this look
        self.by_meaning = runs_here(app.config, app.llm.model_for("embedding"))
        self.store = app.store
        self.zone = resolve_tz(app.config.assistant.timezone)
        self.today: date = now.astimezone(self.zone).date()
        self.me = app.config.assistant.user_name or "the user"
        self.my_names: list[str] = app.config.meeting_texts.my_names

    async def _ask(self, question: Callable, *args: Any) -> Any:
        if not await self.allow():
            raise OutOfTurns
        self.asked += 1
        return await question(*args)

    async def _many(self, sql: str, rows: list[tuple]) -> None:
        if rows:
            await self.store.db.executemany(sql, rows)
            await self.store.db.commit()

    async def _count(self, name: str) -> None:
        await self.app.signals.count(name, 1, self.now)

    def _at(self, day: date) -> str:
        return datetime.combine(day, time(), self.zone).astimezone(UTC).isoformat()

    def end_of(self, day: date) -> datetime:
        return datetime.combine(day, time(23, 59), self.zone)

    async def seen(self, key: str, mark: str = "") -> bool:
        return await self.store.fetchone("SELECT 1 FROM signal_verdicts WHERE key = ? AND mark = ?", (key, mark)) is not None

    async def note_seen(self, key: str, mark: str = "", said: Any = None) -> None:
        """Keep what came of reading ``key``. It waits no longer, and how long it did is kept too."""
        row = await self.store.fetchone("SELECT source, since FROM signal_waiting WHERE key = ? AND mark = ?", (key, mark))
        waited = round((self.now - datetime.fromisoformat(row["since"])).total_seconds()) if row else None
        await self.store.execute(
            "INSERT INTO signal_verdicts(key, mark, said, at, source, waited_s) VALUES(?,?,?,?,?,?) ON CONFLICT(key, mark) DO UPDATE SET"
            " said = excluded.said, at = excluded.at, source = COALESCE(NULLIF(excluded.source, ''), source), waited_s = COALESCE(excluded.waited_s, waited_s)",
            (key, mark, json.dumps(said, ensure_ascii=False), self.now.isoformat(), row["source"] if row else "", waited))
        await self.store.execute("DELETE FROM signal_waiting WHERE key = ? AND mark = ?", (key, mark))

    async def _vectors(self, texts: list[str]) -> list[list[float]] | None:
        """Their meaning, by an embedding model on this computer only: the texts may be private."""
        try:
            return await self.app.llm.embed(texts) if texts and self.by_meaning else None
        except Exception as exc:
            log.warning("texts could not be compared by meaning: %s", type(exc).__name__)
            return None

    async def _vector(self, text: str) -> list[float] | None:
        return (await self._vectors([text]) or [None])[0]

    # ------------------------------------------------------------------ waiting
    async def queue(self, conversations: list[Conversation], notes: list[Note], failed: set[str]) -> None:
        """Write down what is new, so that a busy day or a full budget only delays it. What its source no longer has
        is taken off, unless the source couldn't be read."""
        here = {c.key: c for c in conversations}
        for c in conversations:
            if not c.busy and not await self.seen(c.key, c.mark):
                await self._wait(c.key, c.source, c.mark, c.messages[-1].at)
        lines, files = set(), {note.path for note in notes}
        for note in notes:
            for line in note.lines:
                key = f"line:{line.key(note.project)}"
                lines.add(key)
                # nothing on this computer sorts private notes well enough, so they don't wait for it
                if not note.private and not await self.seen(key):
                    await self._wait(key, note.source, "", self._at(line.said), {
                        "text": line.text, "project": note.project, "source": note.source, "path": note.path,
                        "day": line.said.isoformat(), "due": line.due.isoformat() if line.due else ""})
        recent = (self.today - timedelta(days=NEW_DAYS)).isoformat()
        for row in await self.store.fetchall("SELECT key, source, item FROM signal_waiting"):
            if row["source"] in failed or row["key"] in here or row["key"] in lines:
                continue
            line = json.loads(row["item"]) if row["item"] else None
            if line and (line["day"] < recent or line["path"] not in files):
                continue  # too old to be listed, or its file was left out this time: that says nothing about the line
            await self.store.execute("DELETE FROM signal_waiting WHERE key = ?", (row["key"],))
            await self._count(f"withdrawn:{row['source']}")

    async def _wait(self, key: str, source: str, mark: str, written: str, item: dict | None = None) -> None:
        await self.store.execute(
            "INSERT INTO signal_waiting(key, source, mark, since, written, item) VALUES(?,?,?,?,?,?) ON CONFLICT(key) DO UPDATE SET"
            " tries = CASE WHEN mark = excluded.mark THEN tries ELSE 0 END, mark = excluded.mark, written = excluded.written",
            (key, source, mark, self.now.isoformat(), written, json.dumps(item, ensure_ascii=False) if item else None))

    async def _next(self, where: str, limit: int, newest: bool = False) -> list[Any]:
        """What waits and may be tried: one that keeps failing is tried once a day."""
        order = "written DESC" if newest else "since, written"
        return await self.store.fetchall(
            f"SELECT * FROM signal_waiting WHERE {where} AND (tries < ? OR (tries < ? AND tried_at < ?)) ORDER BY {order}, rowid LIMIT ?",
            (TRIES, TRIES_AT_MOST, (self.now - timedelta(days=1)).isoformat(), limit))

    async def _tried(self, keys: list[str]) -> None:
        await self._many("UPDATE signal_waiting SET tries = tries + 1, tried_at = ? WHERE key = ?",
                                     [(self.now.isoformat(), k) for k in keys])

    async def read_next(self, source: str, conversations: dict[str, Conversation]) -> bool:
        """Read one waiting conversation of ``source``: the newest, which may be urgent, and the longest waiting by turns."""
        picked = await self.store.fetchone("SELECT COALESCE(SUM(n), 0) AS n FROM signal_counts WHERE name = ?", (f"read:{source}",))
        rows = await self._next(f"source = '{source}' AND item IS NULL", 500, newest=picked["n"] % 2 == 0)
        if picked["n"] % 2 == 0:  # the sort keeps the newest first where projects matter the same
            rows = sorted(rows, key=lambda r: self.urgency(conversations[r["key"]].project) if r["key"] in conversations else LATER)
        c = next((conversations[r["key"]] for r in rows if r["key"] in conversations and not conversations[r["key"]].busy), None)
        if c is None:
            return False
        try:
            if source == "mail" and self.app.config.signals.read_attachments:
                await attachments.attach(self.app, c, self.now)
            await self.conversation(c)
        except (OutOfTurns, ModelAway):
            raise
        except NotJudged:
            await self._tried([c.key])
            raise
        await self._count(f"read:{source}")
        return True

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
        old = await self.store.fetchone("SELECT mark, since, closed_at, due_at, postponed_to, next_check FROM signals WHERE key = ?", (key,))
        mark, stamp = _hash(quote, due), self.now.isoformat()
        if old and old["closed_at"] and old["since"] and since <= old["since"]:
            return
        if old and old["mark"] == mark and not old["closed_at"]:
            await self.store.execute("UPDATE signals SET last_seen = ?, project = ?, private = ? WHERE key = ?",
                                     (stamp, project, int(private), key))
            return
        vector = await self._vector(text if quote in text else f"{text}\n{quote}")
        later = old["postponed_to"] if old and not old["closed_at"] else None
        if later and (later <= stamp or (due and due != old["due_at"])):
            later = None  # the user's day passed, or there is a new one to think of
        owner = "them" if kind in ("waiting_on_them", "promised_to_you") else "me"
        await self.store.execute(
            "INSERT INTO signals(key, kind, source, project, text, private, value, mark, due_at, first_seen, last_seen, owner, person,"
            " address, quote, since, next_check, done_when, fields, vector, postponed_to) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)"
            " ON CONFLICT(key) DO UPDATE SET kind = excluded.kind, source = excluded.source, project = excluded.project,"
            " text = excluded.text, private = excluded.private, value = excluded.value, mark = excluded.mark, due_at = excluded.due_at,"
            " last_seen = excluded.last_seen, owner = excluded.owner, person = excluded.person, address = excluded.address,"
            " quote = excluded.quote, since = excluded.since, next_check = excluded.next_check, done_when = excluded.done_when,"
            " fields = excluded.fields, vector = excluded.vector, postponed_to = excluded.postponed_to, matched_at = NULL, closed_at = NULL, closed_as = NULL, proof = NULL, missed = NULL",
            (key, kind, source, project, text, int(private), 0.82, mark, due or None, stamp, stamp, owner, person, address, quote, since,
             later or self.next_check(kind, since, due), done_when, json.dumps(fields or {}, ensure_ascii=False),
             pack(vector) if vector else None, later))
        await self._count(f"event:{source}")
        await self._count(f"duty:{owner}")

    async def close(self, key: str, by: str, proof: str, *, shown_at: str = "", ref: str = "") -> bool:
        return await close(self.app, key, "done", proof, self.now, by=by, shown_at=shown_at, ref=ref)

    async def conversation(self, c: Conversation) -> None:
        """Read a version of a conversation: what each side still has to do, and whether something open is over."""
        days: dict[str, str] = {}
        for m in c.messages:
            days |= named_days(m.text, datetime.fromisoformat(m.at).astimezone(self.zone).date())
        summary, found = await self._ask(self.model.read, c.messages, self.today, dict(sorted(days.items())), c.partly)
        if c.turns:
            found = [o for o in found if o.mine and not o.promise][:1]
            for duty in found:
                await self._from_conversation(c.key, c, duty, duty.said.at)
            if not found:  # it speaks only when answered, so what it asked before is answered
                await self.close(c.key, "session", f"{self.me}, {c.messages[-1].at[:10]}", shown_at=c.messages[-1].at)
        else:
            before = await self.store.fetchall(
                "SELECT key, text, quote, since, owner, address, vector FROM signals WHERE key LIKE ? AND closed_at IS NULL", (f"{c.key}:%",))
            for duty in found:
                old = await self._same_duty(duty, before)
                before = [b for b in before if b is not old]
                # asked again: it waits since the first time
                await self._from_conversation(old["key"] if old else f"{c.key}:{_hash(duty.quote)}", c, duty, old["since"] if old else duty.said.at)
            for old in before:
                later = [m for m in c.messages if m.at > old["since"]]
                if later and (proof := await self._ask(self.model.settled, old["text"], later)):
                    if await self._still_open(old, proof, {m.at for m in later}):
                        continue
                    said = next((m for m in reversed(later) if contains(m.text, proof)), later[-1])
                    await self.close(old["key"], "reply", clean(proof, 200), shown_at=said.at)
                # else it stays: that the model didn't list it again proves nothing
                elif later and c.partly:  # the talk went on, maybe after an answer nobody sees here: no reason to speak up
                    await self.store.execute("UPDATE signals SET next_check = NULL WHERE key = ? AND due_at IS NULL AND postponed_to IS NULL", (old["key"],))
        await self.note_seen(c.key, c.mark, {"summary": clean(summary, 300), "open": [
            {"owner": "me" if o.mine else "them", "task": clean(o.task, 200), "due": o.deadline} for o in found]})
        await self._count("needs_user" if any(o.mine for o in found) else "waits_for_others" if found else "needs_nobody")

    async def _still_open(self, duty: Any, proof: str, said_at: set[str]) -> bool:
        """Whether a message that seems to end ``duty`` leaves it open: it also made a new duty of the same person that
        rests on the very words of the proof or is the same matter. "I'll do it" is no "done"."""
        rows = await self.store.fetchall(
            f"SELECT * FROM signals WHERE closed_at IS NULL AND key != ? AND owner = ? AND address = ? AND since IN ({','.join('?' * len(said_at))})",
            (duty["key"], duty["owner"], duty["address"], *said_at))
        for new in rows:
            same = contains(new["quote"], proof) or contains(proof, new["quote"])
            if not same and duty["vector"] and new["vector"] and cosine(unpack(duty["vector"]), unpack(new["vector"])) >= SAME_ADDRESS:
                same = bool(await self._ask(self.model.stage, duty["text"], f"{new['text']}\n{new['quote']}"))
            if same:
                await self._count("closing_held_back")
                return True
        return False

    async def recheck(self) -> bool:
        """A mail can end a duty before it is read for new ones. Compare what a model closed with what the same message
        left open, each pair once, and take back what contradicts it. The user's word stands above this."""
        for c in await self.store.fetchall(
                "SELECT c.id, c.key, c.proof, c.shown_at, s.closed_at, c.at FROM signal_closings c JOIN signals s ON s.key = c.key"
                " WHERE c.by IN ('reply', 'link') AND c.right IS NULL AND c.withdrawn IS NULL AND s.closed_at = c.at"):
            duty = await self.store.fetchone("SELECT * FROM signals WHERE key = ?", (c["key"],))
            others = await self.store.fetchone(
                "SELECT GROUP_CONCAT(key || mark) AS k FROM (SELECT key, mark FROM signals WHERE closed_at IS NULL AND key != ? AND owner = ? AND address = ? AND since = ? ORDER BY key)",
                (c["key"], duty["owner"], duty["address"], c["shown_at"]))
            name = f"recheck:{c['id']}"
            if not others["k"] or await self.seen(name, _hash(others["k"])):
                continue
            still = await self._still_open(duty, c["proof"], {c["shown_at"]})
            await self.note_seen(name, _hash(others["k"]), "still open" if still else "over")
            if still:
                await self.store.execute("UPDATE signals SET closed_at = NULL, closed_as = NULL, proof = NULL, next_check = ? WHERE key = ?",
                                         ((self.now + timedelta(days=1)).isoformat(), c["key"]))
                await self.store.execute("UPDATE signal_evidence SET closed = 0, stage = 'planned' WHERE key = ? AND closed = 1", (c["key"],))
                await self.store.execute("UPDATE signal_closings SET withdrawn = 'The same message leaves it open' WHERE id = ?", (c["id"],))
                await self.app.proactivity.settle(f"closing:{c['id']}", self.now)
            return True
        return False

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
        person = (duty.said.to.split(", ")[0].split(" and ")[0] or c.person) if duty.said.mine and c.source == "mail" else c.person if duty.said.mine else duty.said.who
        fields = {"partly": True} | await self._like(key, f"{duty.task}\n{duty.quote}", duty.mine) if c.partly else None
        await self.open(key=key, kind=kind, source=c.source, project=c.project, private=c.private, text=clean(duty.task, 300),
                        quote=clean(duty.quote, 300), since=since, due=duty.deadline, person=person, address=c.address,
                        done_when="reply" if duty.mine else "their_reply", fields=fields)

    async def points(self, lines: list[points.NoteLine]) -> list[points.Point]:
        return await self._ask(points.pick, self.model, lines, [self.me, *self.my_names])

    async def document(self, system: str, user: str, schema: dict) -> dict:
        return await self._ask(self.model.ask, system, user, schema, 420)

    async def weigh_projects(self) -> None:
        """Which projects matter now: one with a meeting soon, then one with something due or open for the user, then one
        that was worked on lately. From what is known already, without a question."""
        now, soon = self.now.isoformat(), (self.now + timedelta(days=SOON_DAYS)).isoformat()
        app, store = self.app, self.store
        known = {r["project"] for r in await store.fetchall("SELECT DISTINCT project FROM signals WHERE project != '' AND closed_at IS NULL")}
        worked = [r["project"] for r in await store.fetchall(
            "SELECT DISTINCT project FROM signal_events WHERE project != '' AND at >= ? AND source IN ('git', 'journal', 'claude_code', 'github')",
            ((self.now - timedelta(days=SOON_DAYS)).isoformat(),))]
        waiting = [r["project"] for r in await store.fetchall(
            "SELECT DISTINCT project FROM signals WHERE project != '' AND closed_at IS NULL AND (due_at <= ? OR kind = 'waiting_on_you')", (soon[:10],))]
        projects = Everything(app.config.worklog.roots, [], [], app.config.worklog.same_project)
        meets = [project_of(app, projects, r["title"], json.loads(r["people"]), known) for r in await store.fetchall(
            "SELECT title, people FROM signal_meetings WHERE end > ? AND start <= ? AND all_day = 0", (now, soon))]
        self.meets_soon = bool(set(meets) - {""})
        self._urgency = dict.fromkeys(worked, 2) | dict.fromkeys(waiting, 1) | dict.fromkeys(meets, 0)
        self._urgency.pop("", None)

    def urgency(self, project: str) -> int:
        return self._urgency.get(project, LATER)

    async def no_longer_in_notes(self, meeting: Any, lines: set[str]) -> None:
        """Bring the duties out of one file of notes in line with what it says now, once it is read to the end. A duty
        belongs to the files that say it, and is over when none of them does any more: two meetings of one day don't
        speak for each other. What the user closed stays as it is."""
        file, said = str(meeting.path), {clean(line, 300) for line in lines}
        rows = [(r, self._files_of(r)) for r in await self._of_day(date.fromisoformat(meeting.day))]
        moved_from = {f for r, files in rows if r["text"] in said for f in files if f != file and not Path(f).exists()}
        for r, files in rows:
            if r["text"] in said and (r["project"] == meeting.project or files & moved_from):  # also a copy, and notes that were moved
                await self._say_files(r["key"], (files - moved_from) | {file}, meeting.project if files & moved_from else r["project"])
                if r["closed_as"] == "gone":
                    await self._reopen(r["key"])
            elif file in files or files & moved_from:
                left = files - moved_from - {file}
                await self._say_files(r["key"], left, r["project"])
                if not left and not r["closed_at"]:
                    await close(self.app, r["key"], "gone", "no longer in the meeting notes", self.now, by="source")

    async def _of_day(self, day: date) -> list[Any]:
        return await self.store.fetchall("SELECT key, text, project, owner, vector, closed_at, closed_as, fields FROM signals WHERE source = 'meeting' AND since = ?",
                                         (self._at(day),))

    @staticmethod
    def _files_of(row: Any) -> set[str]:
        return set(json.loads(row["fields"] or "{}").get("notes") or [])

    async def _say_files(self, key: str, files: set[str], project: str) -> None:
        await self.store.execute("UPDATE signals SET fields = json_set(COALESCE(NULLIF(fields, ''), '{}'), '$.notes', json(?)), project = ? WHERE key = ?",
                                 (json.dumps(sorted(files)), project, key))

    async def _reopen(self, key: str) -> None:
        """The line is back: that it was missing closed the duty, not the user."""
        await self.store.execute("UPDATE signals SET closed_at = NULL, closed_as = NULL, proof = NULL, mark = '' WHERE key = ? AND closed_as = 'gone'", (key,))

    async def _known_duty(self, p: points.Point, meeting: Any, lines: set[str]) -> Any:
        """The duty this line already is: the same words in another stretch or file of that day, or an earlier wording of
        them in these notes, also before they were moved."""
        file, text = str(meeting.path), clean(p.text, 300)
        rows = [(r, self._files_of(r)) for r in await self._of_day(date.fromisoformat(meeting.day))]
        own = [(r, files) for r, files in rows if r["project"] == meeting.project or file in files or (files and not any(Path(f).exists() for f in files))]
        if same := next((r for r, _ in own if r["text"] == text), None):
            return same
        said = {clean(line, 300) for line in lines}
        reworded = [r for r, files in own if r["text"] not in said and r["vector"] and (r["owner"] == "me") is (p.owner == "me")
                    and (file in files or not any(Path(f).exists() for f in files))]
        vector = await self._vector(text) if reworded else None
        score, i = max(((cosine(vector, unpack(r["vector"])), i) for i, r in enumerate(reworded)), default=(0.0, 0)) if vector else (0.0, 0)
        return reworded[i] if score >= SAME_DUTY else None

    async def from_meeting(self, key: str, p: points.Point, meeting: Any, lines: set[str] = frozenset()) -> None:
        mine, day, old = p.owner == "me", date.fromisoformat(meeting.day), await self._known_duty(p, meeting, lines)
        key = old["key"] if old else key
        await self._reopen(key)
        fields = await self._like(key, p.text, mine)
        await self.open(key=key, kind={"promise": "promised"}.get(p.kind, "todo") if mine else "waiting_on_them", source="meeting", project=meeting.project,
                        private=True, text=clean(p.text, 300), quote=clean(p.text, 300), since=self._at(day), due=next(iter(named_days(p.text, day)), ""),
                        person="" if mine else p.who, done_when="report", fields=fields)
        # another file may still have the earlier wording, but one that is gone shows where these notes were before
        kept = {f for f in self._files_of(old) if old["text"] == clean(p.text, 300) or not Path(f).exists()} if old else set()
        await self._say_files(key, kept | {str(meeting.path)}, meeting.project)

    async def _like(self, key: str, words: str, mine: bool) -> dict:
        """An open duty from elsewhere that may be the same matter. It is only named beside the new one: two sources that
        sound alike are not made one without the user."""
        vector = await self._vector(words)
        rows = await self.store.fetchall(
            "SELECT key, vector FROM signals WHERE closed_at IS NULL AND vector IS NOT NULL AND owner = ? AND key NOT LIKE ?",
            ("me" if mine else "them", f"{':'.join(key.split(':')[:2])}%")) if vector else []
        score, like = max(((cosine(vector, unpack(r["vector"])), r["key"]) for r in rows), default=(0.0, ""))
        return {"like": like} if score >= SAME_DUTY else {}

    # ------------------------------------------------------------------ notes
    async def pick_lines(self) -> bool:
        """Pick the waiting lines worth sorting: a few at a time, the longest waiting first."""
        rows, size = [], 0
        for row in await self._next(f"item IS NOT NULL AND NOT ({FROM_TALKS})", LINES_AT_ONCE):
            size += len(json.loads(row["item"])["text"])
            if rows and size > CHARS_AT_ONCE:
                break
            rows.append(row)
        if not rows:
            return False
        items = [json.loads(r["item"]) for r in rows]
        try:
            picked = {i for i, _ in await self._ask(self.model.sort, [item["text"] for item in items])}
        except (OutOfTurns, ModelAway):
            raise
        except NotJudged:
            await self._tried([r["key"] for r in rows])
            raise
        for i, (row, item) in enumerate(zip(rows, items, strict=True)):
            await self._picked(row["key"], item, i in picked)
        await self._count("notes_read")
        return True

    async def _picked(self, key: str, item: dict, worth: bool) -> None:
        near = await self._near(key, item) if worth else ""
        await self.note_seen(key, said={"state": UNSURE if near else CANDIDATE, "since": self.now.isoformat(), "near": near} | item if worth else None)

    async def candidates(self) -> dict[str, dict]:
        """Lines the local model picked that nobody has sorted yet, the longest waiting first, as many as a check-in has
        room for. Half of its picks are mere reports, so none counts before the check-in's model has sorted it."""
        rows = await self.store.fetchall(  # by turns: a day full of sessions doesn't keep the journals waiting
            f"SELECT key, said FROM signal_verdicts WHERE {WAITS_FOR_CHECK_IN} AND (json_extract(said, '$.state') = '{CANDIDATE}'"
            " OR json_extract(said, '$.since') < ?)"
            " ORDER BY ROW_NUMBER() OVER (PARTITION BY json_extract(said, '$.message') IS NULL ORDER BY at, rowid), at, rowid LIMIT ?",
            ((self.now - timedelta(hours=UNSURE_HOURS)).isoformat(), CANDIDATES_SHOWN))
        out, room = {}, SHOWN_CHARS
        for r in rows:
            line = json.loads(r["said"])
            room -= len(line["text"][:LINE_CHARS]) + len(line.get("before") or "")
            if room < 0:
                break
            out[r["key"]] = line
        return out

    # ------------------------------------------------------------------ what the user typed to coding assistants
    async def take(self, talk: talks.Talk) -> None:
        """Write down each new message once, then how far it was read: a stop in between only reads them again."""
        mails: set[str] = set()
        for r in await self.store.fetchall("SELECT text FROM signal_events WHERE source IN ('mail', 'phone')") if talk.said else []:
            mails |= passages(r["text"])
        for r in await self.store.fetchall("SELECT text FROM signal_files WHERE text != ''") if talk.said else []:
            mails |= passages(r["text"])
        for s in talk.said:
            at = datetime.fromisoformat(s.at)
            # the same one under another id: copied into a resumed session, or typed during work and listed again after it
            if await self.store.fetchone(
                    "SELECT 1 FROM talk_messages WHERE id = ? OR (session = ? AND mark = ? AND sifted = '' AND (at = ? OR (at BETWEEN ? AND ? AND 'queued' IN (way, ?))))",
                    (s.id, s.session, s.mark, s.at, (at - TWIN).isoformat(), (at + TWIN).isoformat(), s.way)):
                continue
            parts = [] if s.sifted else talks.pieces(s.text)
            # mail stays on this computer, also when the user pasted it into a session or the assistant quoted it there
            kept = [p for p in parts if not passages(p) & mails]
            before = "" if passages(s.before) & mails else s.before
            if len(s.text.split()) > talks.SHORT_WORDS:  # says itself what it is about
                before = before[-LONG_BEFORE_CHARS:]
            sifted = s.sifted or ("" if kept else "from_a_mail")
            for i, text in enumerate(kept):
                await self._wait(f"line:{_hash(s.id, i)}", s.source, "", s.at, {
                    "text": text, "project": s.project, "source": s.source, "path": s.path, "due": "", "message": s.id, "session": s.session,
                    "day": at.astimezone(self.zone).date().isoformat(), "before": before if not i else ""})
            await self.store.execute("INSERT INTO talk_messages(id, session, source, at, mark, way, sifted) VALUES(?,?,?,?,?,?,?)",
                                     (s.id, s.session, s.source, s.at, s.mark, s.way, sifted))
        await self._many("INSERT OR REPLACE INTO talk_places(session, path, size, stamp, offset, anchor, cwd, before, at, work, steps) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                         [(p.session, p.path, p.size, p.stamp, p.offset, p.anchor, p.cwd, p.before, self.now.isoformat(), p.work, p.steps) for p in talk.places])

    async def _became(self, step: str, *messages: str | None) -> None:
        await self._many(f"UPDATE talk_messages SET {step}_at = COALESCE({step}_at, ?) WHERE id = ?", [(self.now.isoformat(), m) for m in messages if m])

    async def read_talk(self) -> bool:
        """Read one stretch of one session in one question, once it is long enough or has come to rest."""
        if await self.app.signals._used("asked:talks", self.now) >= TALKS_PER_DAY:
            return False
        stretches: dict[str, list[tuple[Any, dict]]] = {}
        for row in await self._next(FROM_TALKS, 1000):
            item = json.loads(row["item"])
            stretches.setdefault(item["session"], []).append((row, item))
        turn = await self.app.signals._used_ever("talks_read")
        in_order = list(stretches.values())  # the longest waiting first
        if turn % 2:
            in_order.sort(key=lambda s: self.urgency(s[0][1]["project"]))
        for stretch in in_order:
            chosen, size = [], 0
            for row, item in stretch:
                length = len(item["text"]) + len(self._answers(item))
                if chosen and size + length > TALK_CHARS:
                    break
                chosen.append((row, item))
                size += length
            if len(chosen) < len(stretch) or datetime.fromisoformat(chosen[-1][0]["written"]) <= self.now - TALK_QUIET:
                break
        else:
            return False
        try:
            picked = {i for i, _ in await self._ask(self.model.talk, [
                " ".join(f"{self._answers(item)}{item['text']}".split()) for _, item in chosen])}
        except (OutOfTurns, ModelAway):
            raise
        except NotJudged:
            await self._tried([row["key"] for row, _ in chosen])
            raise
        for i, (row, item) in enumerate(chosen):
            await self._picked(row["key"], item, i in picked)
        parts = {r["id"] for r in await self.store.fetchall(  # of a long message that wait for the next question
            f"SELECT json_extract(item, '$.message') AS id FROM signal_waiting WHERE item IS NOT NULL AND {FROM_TALKS}")}
        await self._became("judged", *({item["message"] for _, item in chosen} - parts))
        await self._became("picked", *(chosen[i][1]["message"] for i in picked))
        await self._count("talks_read")
        return True

    @staticmethod
    def _answers(item: dict) -> str:
        return f"(answers: {item['before']}) " if item.get("before") else ""

    # ------------------------------------------------------------------ one thing, several sources
    async def _near(self, key: str, item: dict) -> str:
        """The memory (its number) or waiting line that may say the same already; "" when none comes close."""
        meaning = f"{item['project']}: {self._answers(item)}{item['text']}"
        facts = await self.app.memory.recall(meaning, top_k=1, min_similarity=SAME_DUTY, track=False) if self.app.memory and self.by_meaning else []
        if facts:
            return str(facts[0]["id"])
        others = [(r["key"], json.loads(r["said"])) for r in await self.store.fetchall(
            f"SELECT key, said FROM signal_verdicts WHERE {WAITS_FOR_CHECK_IN} AND key != ? ORDER BY at DESC, rowid DESC LIMIT {VECTORS_AT_ONCE}", (key,))]
        others = [(k, o) for k, o in others if o["project"] == item["project"]]
        new = {key: meaning} | {k: f"{o['project']}: {self._answers(o)}{o['text']}" for k, o in others if k not in self._meanings}
        vectors = await self._vectors(list(new.values())) if others else None
        if not vectors:
            return ""
        self._meanings |= dict(zip(new, vectors, strict=True))
        score, best = max((cosine(self._meanings[key], self._meanings[k]), k) for k, _ in others)
        return best if score >= SAME_DUTY else ""

    async def unite(self) -> bool:
        """Settle one picked line that may repeat what is known: then the known thing gets one more source, and nobody has
        to sort it again."""
        row = await self.store.fetchone(
            f"SELECT key, said FROM signal_verdicts WHERE key LIKE 'line:%' AND json_extract(said, '$.state') = '{UNSURE}' ORDER BY at, rowid LIMIT 1")
        if row is None:
            return False
        line = json.loads(row["said"])
        fact = await self.app.memory.get_fact(int(line["near"])) if line["near"].isdigit() and self.app.memory else None
        other = None if line["near"].isdigit() else await self.store.fetchone(f"SELECT said FROM signal_verdicts WHERE key = ? AND {WAITS_FOR_CHECK_IN}", (line["near"],))
        known = json.loads(other["said"]) if other else None
        older = fact["content"] if fact else f"{self._answers(known)}{known['text']}" if known else ""
        same = bool(older) and await self._ask(self.model.relate, older, f"{self._answers(line)}{line['text']}") == "same"
        if same and fact:
            await self._link(fact["id"], [line])
        elif same:
            known["also"] = [*known.get("also", []), {k: line[k] for k in ("text", "project", "source", "path", "day", "message") if k in line}]
            await self.store.execute("UPDATE signal_verdicts SET said = ? WHERE key = ? AND mark = ''", (json.dumps(known, ensure_ascii=False), line["near"]))
        await self.store.execute("UPDATE signal_verdicts SET said = ? WHERE key = ? AND mark = ''",
                                 (json.dumps(line | {"state": "same" if same else CANDIDATE}, ensure_ascii=False), row["key"]))
        if same:
            await self._count("said_again")
        return True

    async def _link(self, fact: int, lines: list[dict]) -> None:
        for line in lines:
            await self.app.memory.link_sources(fact, [line["source"]], refs={line["source"]: self._ref(line, line.get("says", "same"))})
        await self._became("kept", *(line.get("message") for line in lines))

    async def applied(self) -> bool:
        """Look once, a day later, whether work shows that a decision was carried out. Done and proven are two things: the
        source says which."""
        row = await self.store.fetchone(f"SELECT key FROM signal_verdicts WHERE {WAITS_FOR_WORK} AND at < ? ORDER BY at, rowid LIMIT 1",
                                        ((self.now - timedelta(days=1)).isoformat(),))
        if row is None:
            return False
        fact = await self.app.memory.get_fact(int(row["key"].split(":")[1])) if self.app.memory else None
        stage, vector = "", await self._vector(fact["content"]) if fact else None
        if vector:
            events = await self.store.fetchall(
                "SELECT * FROM signal_events WHERE source IN ('git', 'claude_code') AND private = 0 AND project = ? AND at >= ? AND vector IS NOT NULL",
                (fact["content"].split(":")[0], self._at(date.fromisoformat(_day(fact)))))
            score, best = max(((cosine(vector, unpack(e["vector"])), i) for i, e in enumerate(events)), default=(0.0, 0))
            if score >= ALIKE:
                said = await self._ask(self.model.stage, fact["content"], events[best]["text"])
                if said not in ("", "none", "planned"):
                    e, stage = events[best], events[best]["stage"] or said
                    await self.app.memory.link_sources(fact["id"], [e["source"]], refs={e["source"]: {
                        "kind": "note", "title": f"{e['project']}, {e['at'][:10]}", "quote": e["text"], "day": e["at"][:10], "says": stage, "ref": e["ref"]}})
        await self.note_seen(row["key"], said=stage or "no trace")
        await self._count(f"decision:{'proven' if stage in ('tested', 'live') else 'carried_out' if stage else 'no_trace'}")
        return True

    async def not_sorted(self, shown: dict[str, dict]) -> None:
        """The check-in's model said nothing about these. Shown often enough, they make room for the next ones."""
        await self._became("sent", *(line.get("message") for line in shown.values()))
        for key, line in shown.items():
            times = line.get("shown", 0) + 1
            gone = times >= SHOWN_AT_MOST
            await self.store.execute("UPDATE signal_verdicts SET said = ? WHERE key = ? AND mark = ''", (
                json.dumps(line | {"shown": times} | ({"state": "not_sorted"} if gone else {}), ensure_ascii=False), key))
            if gone:
                await self._count("note_lines_not_sorted")

    async def keep(self, shown: dict[str, dict], answers: Any) -> None:
        """Store what the check-in's model made of the lines it was shown. Its words must stand in the line; a line it
        left out was a report."""
        said = {str(a.get("id")): a for a in answers if isinstance(a, dict)} if isinstance(answers, list) else {}
        await self._became("sent", *(line.get("message") for line in shown.values()))
        for key, line in shown.items():
            answer = said.get(key.removeprefix("line:"), {})
            kind, words = answer.get("kind"), clean(answer.get("words"), 400)
            if not contains((line.get("before") or "") if kind in ANSWERED else line["text"], words):
                kind = None
            if kind in LASTING + ANSWERED:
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
            if kind:
                await self._became("kept", line.get("message"), *(a.get("message") for a in line.get("also", [])))
            await self.note_seen(key, said=line | {"state": kind or "report"})
            await self._count("note_lines_kept" if kind else "note_lines_dropped")

    async def _learn(self, line: dict, words: str, kind: str) -> None:
        """Keep a decision, rule, preference or possession as a memory, in the user's own words and with its day. What was
        said about a project holds for that project; only what the user owns is about them wherever they said it."""
        memory = self.app.memory
        if memory is None or "[hidden]" in words or "[mail]" in words:
            return
        folder = await self.store.fetchone(
            "SELECT d.id, d.scope FROM folders d WHERE ? LIKE d.path || '/%' ORDER BY LENGTH(d.path) DESC LIMIT 1", (line["path"],))
        ref = self._ref(line, kind) | ({"folder_id": folder["id"]} if folder else {})
        if kind in ("rejected", "problem", "need", "solution", *ANSWERED):
            words = say(self.app.config.assistant.language, f"kept_{kind}", words=words)
        saved = await memory.remember(f"{line['project']}: {words}", source=f"folder:{folder['id']}" if folder else line["source"],
                                      use_llm=False, scope=None if kind == "owns" else await memory_scopes.resolve(self.app, line["project"]), ref=ref)
        if saved.get("id") is not None:
            await self._link(saved["id"], line.get("also", []))
        if saved["action"] != "ADD" or saved.get("history_of"):
            return
        await self._count(f"learned:{kind}")
        if kind in ("decision", "rule", "solution", "agreed"):
            await self.note_seen(f"applied:{saved['id']}")
        near = await memory.recall(saved["content"], top_k=COMPARED + 1, min_similarity=ALIKE, track=False)
        for other in [n for n in near if n["id"] != saved["id"]][:COMPARED]:
            await self.note_seen(f"compare:{saved['id']}:{other['id']}")

    @staticmethod
    def _ref(line: dict, kind: str) -> dict:
        """Where it was said. For a yes or no also what the user answered to: the proposal stays the assistant's."""
        return {"kind": "note", "title": f"{line['project']}, {line['day']}", "path": line["path"], "quote": line["text"], "day": line["day"],
                "says": kind, **({"by": "user"} if line.get("message") else {}), **({"answers": line["before"]} if line.get("before") else {})}

    async def compare(self) -> bool:
        """Find what a new memory goes against. The model on this computer only points at it: it takes two wishes about
        one topic for a changed mind too often to put a memory out of use. The nightly pass and the user settle it."""
        if await self.unite():
            return True
        rows = await self.store.fetchall(f"SELECT key FROM signal_verdicts WHERE {WAITS_TO_COMPARE} ORDER BY at, rowid LIMIT 1")
        for row in rows:
            a, b = [await self.app.memory.get_fact(int(i)) for i in row["key"].split(":")[1:]]
            relation = "gone"
            if a and b and a.get("state", "current") == b.get("state", "current") == "current":
                older, newer = sorted((a, b), key=_day)
                relation = await self._ask(self.model.relate, f"({_day(older)}) {older['content']}", f"({_day(newer)}) {newer['content']}")
                if relation in ("replaces", "conflicts"):
                    await self._conflict(older, newer)
                await self._count(f"relation:{relation}")
            await self.note_seen(row["key"], said=relation)
        return bool(rows) or await self.applied()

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
                await self.close(row["key"], "memory", "One of the two no longer holds")

    # ------------------------------------------------------------------ progress
    async def remember(self, events: list[Event]) -> None:
        """Keep what happened, with its meaning, for duties that are open now and those learned later."""
        await self._many(
            "INSERT INTO signal_events(ref, source, project, private, at, text, stage, address, mine, first_seen) VALUES(?,?,?,?,?,?,?,?,?,?)"
            " ON CONFLICT(ref) DO UPDATE SET project = excluded.project, private = excluded.private",
            [(e.ref, e.source, e.project, int(e.private), e.at, clean(e.text, EVENT_CHARS), e.stage, e.address, int(e.mine), self.now.isoformat())
             for e in events])
        for table, key, text in (("signal_events", "ref", "text"), ("signals", "key", "text || char(10) || quote")):
            where = "" if table == "signal_events" else f" AND closed_at IS NULL AND {CAN_BE_LINKED}"
            rows = await self.store.fetchall(f"SELECT {key} AS id, {text} AS text FROM {table} WHERE vector IS NULL{where} LIMIT {VECTORS_AT_ONCE}")
            vectors = await self._vectors([r["text"] for r in rows]) or []
            await self._many(f"UPDATE {table} SET vector = ? WHERE {key} = ?",
                                         [(pack(v), r["id"]) for v, r in zip(vectors, rows, strict=False)])

    async def link(self, asking: bool = True) -> bool:
        """Find which open duty an event is about, up to the first question: each new event against the duties open now,
        then each duty learned since against the events known before it. Nothing is compared twice. Not ``asking``: only
        settle what resembles nothing, which is nearly all and costs no question."""
        asked = self.asked
        if asking and await self.recheck() and self.asked > asked:
            return True
        duties = await self.store.fetchall(f"SELECT * FROM signals WHERE closed_at IS NULL AND {CAN_BE_LINKED}")
        for row in await self.store.fetchall("SELECT * FROM signal_events WHERE checked_at IS NULL ORDER BY at"):
            e = _event(row)
            judged = {r["key"]: r["linked"] for r in await self.store.fetchall("SELECT key, linked FROM signal_evidence WHERE ref = ?", (e.ref,))}
            able = [d for d in duties if d["key"] not in judged and self._possible(d, e) and self.failures.get(f"{e.ref}|{d['key']}", 0) < TRIES]
            if able and self.by_meaning and row["vector"] is None:
                continue  # its meaning isn't known yet: that is no answer
            # the most alike first; when that is another matter, the next one gets its turn
            left = CANDIDATES_COMPARED - sum(not linked for linked in judged.values())
            best = sorted((m for d in able if (m := self._likeness(d, e, row["vector"]))), key=lambda m: m[0], reverse=True)[:max(0, left)]
            if best and not asking:
                continue
            if best and await self._try(best[0][1], e, best[0][0]) == "apart" and len(best) > 1:
                return True
            await self.store.execute("UPDATE signal_events SET checked_at = ? WHERE ref = ?", (self.now.isoformat(), e.ref))
            if self.asked > asked:
                return True
        for d in [d for d in duties if d["matched_at"] is None]:
            rows = await self.store.fetchall(
                "SELECT * FROM signal_events WHERE checked_at IS NOT NULL AND at > ? AND ref NOT IN (SELECT ref FROM signal_evidence WHERE key = ?)",
                (d["since"] or "", d["key"]))
            if self.by_meaning and d["vector"] is None:
                continue
            found = [(m[0], e) for r in rows if self._possible(d, e := _event(r)) and (m := self._likeness(d, e, r["vector"]))]
            if found and not asking:
                continue
            for score, e in sorted(found, key=lambda f: (f[0], f[1].at), reverse=True)[:LATE_COMPARED]:
                if await self._try(d, e, score) == "closed":
                    break
            await self.store.execute("UPDATE signals SET matched_at = ? WHERE key = ?", (self.now.isoformat(), d["key"]))
            if self.asked > asked:
                return True
        return False

    def _possible(self, d: Any, e: Event) -> bool:
        # what a shared duty shows a model must not come from a private event
        return ((d["since"] or "") < e.at and (d["private"] or not e.private) and not self._apart(d, e)
                and (e.mine or d["owner"] == "them") and d["key"].split(":")[1] not in e.ref.split(":"))

    @staticmethod
    def _likeness(d: Any, e: Event, vector: bytes | None) -> tuple[float, Any] | None:
        """``(score, duty)`` when the two may be one matter: 2 for a shared number, else their likeness in meaning. The
        same customer or project alone is never enough. Every project and every firm counts from one, so a number says
        something only inside one project or between the same two people; a commit is one everywhere."""
        one, other = d["project"].lower(), e.project.lower()
        shared = references(f"{d['text']} {d['quote']}") & references(e.text) if one == other or not one or not other else set()
        if shared and ((one and one == other) or (not one and not other and e.address and e.address == d["address"]) or any("#" not in n for n in shared)):
            return SAME_NUMBER, d
        score = cosine(unpack(vector), unpack(d["vector"])) if vector and d["vector"] else 0.0
        return (score, d) if score >= (SAME_ADDRESS if e.address and e.address == d["address"] else ALIKE) else None

    async def _try(self, duty: Any, e: Event, score: float) -> str:
        """Decide on one pair and keep the decision: ``closed`` (it ended the duty), ``linked`` or ``apart``."""
        name = f"{e.ref}|{duty['key']}"
        try:
            sure = score == SAME_NUMBER
            said = "none" if sure else await self._ask(self.model.stage, duty["text"], e.text)
            stage = said if e.source == "mail" and said not in ("", "none") else e.stage or said  # a mail only proves that it was written
            closed = bool(said) and stage != "planned" and await self._maybe_over(duty, e, stage)
        except (OutOfTurns, ModelAway):
            raise
        except NotJudged:
            self.failures[name] = self.failures.get(name, 0) + 1
            if self.failures[name] < TRIES:
                raise
            await self._count("links_given_up")
            return "apart"
        await self.store.execute(
            "INSERT OR REPLACE INTO signal_evidence(key, ref, source, at, stage, line, private, linked, how, score, judged_at, closed)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (duty["key"], e.ref, e.source, e.at, stage if said else "none", clean(e.text, 200), int(e.private), int(bool(said)),
             "number" if sure else "meaning", None if sure else round(score, 3), self.now.isoformat(), int(closed)))
        await self._count("linked" if said else "not_linked")
        return "closed" if closed else "linked" if said else "apart"

    @staticmethod
    def _apart(duty: Any, event: Event) -> bool:
        return bool(duty["project"] and event.project and duty["project"].lower() != event.project.lower()
                    and duty["source"] in ("journal", "claude_code") and event.source in ("journal", "git", "claude_code"))

    async def _maybe_over(self, duty: Any, event: Event, stage: str) -> bool:
        """Code that is written, tested or committed is a step. Something between two people is over once a message
        from the one who owes it to the other shows it, the user's own task once the user's own record does."""
        between = bool(event.address) and event.address == duty["address"] and event.mine is (duty["owner"] == "me")
        own_record = duty["done_when"] == "report" and stage in ("live", "told") and event.source in ("journal", "joplin", "mail")
        if not (between or own_record):
            return False
        who = self.me if event.mine else duty["person"] or event.address
        proof = await self._ask(self.model.settled, duty["text"], [Message(who, event.mine, event.at, event.text)])
        if not proof or await self._still_open(duty, proof, {event.at}):
            return False
        return await self.close(duty["key"], "link", clean(proof, 200), shown_at=event.at, ref=event.ref)


def _event(row: Any) -> Event:
    return Event(row["ref"], row["source"], row["project"], bool(row["private"]), row["at"], row["text"], row["stage"], row["address"], bool(row["mine"]))


async def judge_link(app: Any, key: str, ref: str, related: bool, now: datetime) -> bool | None:
    """The user's word on one pair. Two matters: the step no longer counts, a duty it ended is open again, and the event
    is compared with the other duties. One matter after all: it counts from now on. True when a link was undone, None when
    there is no such pair."""
    pair = await app.store.fetchone("SELECT * FROM signal_evidence WHERE key = ? AND ref = ?", (key, ref))
    if pair is None:
        return None
    await app.store.execute("UPDATE signal_evidence SET related = ?, related_at = ? WHERE key = ? AND ref = ?",
                            (int(related), now.isoformat(), key, ref))
    undone = not related and bool(pair["linked"] if pair["related"] is None else pair["related"])
    if related and pair["closed"]:
        await app.store.execute("UPDATE signal_closings SET right = 1, right_at = ? WHERE key = ? AND ref = ? AND right IS NULL", (now.isoformat(), key, ref))
    if undone:
        if pair["closed"]:
            await app.signals.reopen_duty(key, now=now)
        await app.store.execute("UPDATE signal_events SET checked_at = NULL WHERE ref = ?", (ref,))
    await app.proactivity.settle(f"link:{key}|{ref}", now)
    return undone


def _day(fact: dict) -> str:
    """The day a memory holds from, which is not the day it was learned."""
    ref = fact.get("ref") or {}
    return str(ref.get("changed_on") or ref.get("day") or fact["created_at"][:10])


async def rename(app: Any, names: list[tuple[str, str, str]]) -> None:
    """Keys of an earlier version were made of a task's words. What was kept under one moves to the record it was about, with the
    notices, links and answers that hang on it: ``(old, new, since when the task is there)``."""
    known = {r["key"]: r["since"] for r in await app.store.fetchall("SELECT key, since FROM signals")}
    heirs: dict[str, list[tuple[str, str]]] = {}
    for old, new, since in names:
        if old in known and new not in known:
            heirs.setdefault(old, []).append((new, since))
    db = app.store.db
    for old, found in heirs.items():
        new = next((n for n, since in found if since == known[old]), found[0][0])
        for table, column in (("signals", "key"), ("signal_waiting", "key"), ("signal_verdicts", "key"), ("signal_evidence", "key"), ("signal_closings", "key"), ("proactive_suggestions", "item_id")):
            await db.execute(f"UPDATE {table} SET {column} = ? WHERE {column} = ?", (new, old))
        for side in ("a", "b"):
            await db.execute(f"UPDATE links SET {side} = ? WHERE {side} = ?", (f"duty:{new}", f"duty:{old}"))
    if heirs:
        await db.commit()


async def close(app: Any, key: str, how: str, proof: str, now: datetime, *, by: str, shown_at: str = "", ref: str = "") -> bool:
    """Something is over, with what proves it and who found that. Its open notice goes away; the row stays as history."""
    done = await app.store.execute(
        "UPDATE signals SET closed_at = ?, closed_as = ?, proof = ?, next_check = NULL WHERE key = ? AND closed_at IS NULL",
        (now.isoformat(), how, proof, key))
    if not done.rowcount:
        return False
    await app.store.execute("INSERT INTO signal_closings(key, at, how, by, ref, shown_at, proof) VALUES(?,?,?,?,?,?,?)",
                            (key, now.isoformat(), how, by, ref or None, shown_at or None, proof))
    await app.signals.count(f"closed:{how}", 1, now)
    await app.proactivity.settle(key, now)
    return True

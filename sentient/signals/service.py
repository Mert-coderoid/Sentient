"""Signals: what mail, journals, tasks, coding sessions, repositories, GitHub and the browser say about the user's duties,
and the numbers that show how well proactivity works. Only models on this computer are used here: to search by meaning,
to read what a conversation or note leaves open, and to translate.

A look has four steps: read the sources, close what they show to be over, let the local model work on what waits
(``ledger``), and tell the user at most one thing whose time has come. The model's few questions are shared out: next is
the kind of work that had the least of the day, so much mail can't keep notes, links or contradictions waiting. Hearing
about something and it being over are two things: an answer to a notice only quiets the notice.

A signal is private when it comes from mail or the browser, or is about a project the user keeps from models. It is
told on this computer and the phone, but never enters a prompt of a model elsewhere. The others also go to the timed
check-in (``shared``)."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
import time
from collections import defaultdict
from collections.abc import Callable, Sequence
from datetime import UTC, date, datetime, timedelta
from itertools import pairwise
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

from sentient.llm.limits import CallLimits
from sentient.services import Service
from sentient.signals import calendar, ledger, readers, talks, unsaid, vet
from sentient.signals.behind import Behind
from sentient.signals.idle import Idle, plugged_in
from sentient.signals.judge import LocalModel, Message, ModelAway, NotJudged, copies, translate
from sentient.signals.ledger import Ledger, OutOfTurns
from sentient.signals.prepare import Prepared, prepare, subject
from sentient.signals.readers import Conversation, Event, Found, Mailbox, Signal
from sentient.signals.texts import language_name, say
from sentient.tools.builtin.time_tool import resolve_tz
from sentient.worklog.readers import Projects, Unavailable, clean

log = logging.getLogger(__name__)

USER_SAID = "The user said so"
MODEL_CLOSED = "'reply', 'link'"  # closings a local model decided on
COUNTS = "COALESCE(related, linked) = 1"  # evidence: the user's word over what was decided here
ON_REQUEST = ("mail", "phone", "meeting", "document")  # private, but the user's own question in a chat may bring them up; other private signals never
PRIVATE_SOURCE = "local"    # suggestions of private signals: never listed to a model
SHARED_SOURCE = "signals"
LEARNED = 0.04              # for each answer the user gave to this kind, up or down
CERTAIN = 0.85              # told at once; below this a shared one waits for the check-in
SAMPLE_EVERY_S = 600
KEEP_DAYS = 90
CLOSED_DAYS = 365  # what is over still answers "how did it stand in May?"
PREPARED_PER_DAY, PREPARED_LINES = 4, 3
WORK_AGAIN_DAYS = 3         # the same project's open matters are told together at most this often
EXPECTED = ("waiting_on_you", "promised", "due_task", "review", "assigned")  # somebody counts on it
OLDEST_EVERY = 4            # one in so many turns goes to what waits longest, so nothing waits for ever
SOON_SHARE = 4              # meeting notes get so much more of the day's questions while a meeting with that client is near
SETTLED_AT_ONCE = 50        # read notes looked over in one go; no question is asked for that
MEETING_DAYS = 14           # what an older meeting left open is no news
SORT_ALONE = 6              # lines that wait: half of what one check-in is shown
JUDGED_PER_LOOK = 4         # 5 to 90 s each without a graphics card; what was begun is finished
AWAY_EVERY_S, AWAY_QUESTION_MS = 60, 90_000  # booked before each question, so that a restart in the middle forgets no time
QUEUE_DAYS = 14             # the pace of so many days says how long the rest will take
SHARES = {"mail": 2, "phone": 2, "meetings": 1, "claude_code": 1, "links": 1, "checks": 3, "memory": 1, "notes": 1, "talks": 1, "documents": 1}  # of the day's questions, while all have work
EVENT_DAYS = 30
IN_TIME = "due_at >= substr(first_seen, 1, 10)"  # what was learned after its day could not be told in time
FILE_DAYS = 180             # a conversation this old isn't read any more
CATCH_UP_DAYS = 30          # after a break, look back at most so far
TELL_AGAIN_DAYS = 7
TOLD_AT_MOST = 3
WORDING_TRIES = 3
WORDING_PAUSE = timedelta(hours=1)  # after a model or the translator could not be reached
SPOKEN_LATELY = timedelta(days=2)  # one notice about a conversation is enough for so long
KEPT_FREE = 6               # one in so many of the day's questions is kept for checking words and evidence
# what the local model found in people's words, as opposed to what a source states by itself
FOUND_KINDS = ("waiting_on_you", "promised", "waiting_on_them", "promised_to_you", "agent_waiting", "todo", "research", "conflict")
LINKED_KINDS = tuple(k for k in FOUND_KINDS if k not in ("agent_waiting", "conflict"))
UNSURE_BECAUSE = {vet.WHO: "it isn't clear that this side has to do it", vet.ANSWERED: "that side wrote about it since, it may be settled",
                  vet.UNCHECKED: "not held against the later mails yet"}
DOUBTED = 0.1               # below everything that surely is open
PAGE_MATCHES = 12           # one local search by meaning each


def _matter(key: str) -> str:
    """What a key is about: the conversation, for each of the duties in it."""
    return ":".join(key.split(":")[:2])


def _kb(size: int | None) -> float:
    return round((size or 0) / 1024, 1)


def _files(folder: Path, name: str) -> dict[str, float]:
    """The database with its journal, older copies of it beside it, and everything in the folder."""
    size: dict[str, int] = defaultdict(int)
    for path in folder.rglob("*") if folder.is_dir() else []:
        try:
            if path.is_file() and not path.is_symlink():
                n = path.stat().st_size
                size["everything"] += n
                size["database" if path.name.startswith(name) else "copies" if path.suffix in (".db", ".zip") else "other"] += n
        except OSError:  # it went away while we looked
            continue
    return {k: round(v / 2**20, 1) for k, v in size.items()}


def _hours(value: timedelta) -> float:
    return round(value.total_seconds() / 3600, 1)


def _mail(name: str, *args: Any) -> Found:
    """``readers.mail``, with what was seen kept under the account's own name."""
    found = readers.mail(*args)
    found.coverage = {name: found.coverage["mail"]}
    return found


def _each_once(conversations: list[Conversation]) -> list[Conversation]:
    """A conversation that two accounts have is read in the one that knows how it went on."""
    best: dict[str, Conversation] = {}
    for c in conversations:
        if (old := best.get(c.key)) is None or (c.messages[-1].at, len(c.messages)) > (old.messages[-1].at, len(old.messages)):
            best[c.key] = c
    return list(best.values())


def _calendar(now: datetime, zone: Any) -> Found:
    found = calendar.addresses()  # none yet: nothing to read, and nothing is wrong
    return Found(meetings=calendar.read(found, now, zone) if found else None)


def _messages(projects: Projects, source: str, folder: str, places: dict[str, talks.Place], start: datetime) -> Found:
    return Found(talks=[talks.read(projects, source, folder, places, start)])


def _iso(value: datetime) -> str:
    return value.astimezone(UTC).isoformat()


class SignalService(Service):
    name = "signals"
    model_kind = "background"

    def __init__(self, app: Any):
        super().__init__(app)
        self._unsaid: dict[tuple[str, str], int] = {}
        self._no_wording_until: datetime | None = None
        self._failures: dict[str, int] = {}
        self._mailbox: Mailbox | None = None
        self._more_boxes: dict[str, Mailbox] = {}
        self.behind = Behind(app)
        self._journals: dict[Path, tuple] = {}
        self._looking = asyncio.Lock()
        self._idle: Idle | None = None
        self._watching: asyncio.Task | None = None
        self._mail_unread = False  # the last look didn't get to the mail: what it may have settled isn't known
        self._last: Found | None = None  # what the last look found: work while the user is away needs no new one

    @property
    def cfg(self) -> Any:
        return self.app.config.signals

    async def start(self) -> None:
        from sentient.ask_tools import EverythingPlugin
        from sentient.signals.tools import DutiesPlugin

        await self._upgrade()
        if self.app.registry.plugin(DutiesPlugin.id) is None:
            self.app.registry.register(DutiesPlugin())
        self.app.registry.set_hidden(DutiesPlugin.id, not self.cfg.enabled)
        if self.app.registry.plugin(EverythingPlugin.id) is None:
            self.app.registry.register(EverythingPlugin())
        self.app.registry.set_hidden(EverythingPlugin.id, not self.cfg.enabled)
        if self.app.enable_background:
            self.run_every(self.cfg.interval_minutes * 60, self._look_if_on, name="look", initial_delay=45)
            self.run_every(SAMPLE_EVERY_S, self.sample, name="resources", initial_delay=20)
            self.run_every(AWAY_EVERY_S, self.work_while_away, name="away", initial_delay=90)

    async def _upgrade(self) -> None:
        """Bring the tables of an earlier version up to date. What was only derived is read again."""
        store = self.app.store
        columns = await store.columns("signals")
        await store.ensure_column("talk_places", "work", "TEXT NOT NULL DEFAULT ''")
        await store.ensure_column("talk_places", "steps", "TEXT NOT NULL DEFAULT '{}'")
        if "postponed_to" in columns:
            await store.ensure_column("signal_closings", "withdrawn", "TEXT")
            await store.execute(  # closed before closings were kept
                "INSERT INTO signal_closings(key, at, how, by, ref, shown_at, proof) SELECT s.key, s.closed_at, s.closed_as, CASE WHEN e.ref IS NOT NULL THEN 'link'"
                " WHEN s.proof = ? THEN 'user' ELSE 'source' END, e.ref, e.at, COALESCE(s.proof, '') FROM signals s LEFT JOIN signal_evidence e ON e.key = s.key AND e.closed = 1"
                " WHERE s.closed_at IS NOT NULL AND s.closed_as != 'gone' AND s.key NOT IN (SELECT key FROM signal_closings)", (USER_SAID,))
            return
        for table, column, kind in (
                ("signals", "postponed_to", "TEXT"), ("signals", "matched_at", "TEXT"), ("signal_verdicts", "source", "TEXT NOT NULL DEFAULT ''"),
                ("signal_verdicts", "waited_s", "INTEGER"), ("signal_evidence", "linked", "INTEGER NOT NULL DEFAULT 1"),
                ("signal_evidence", "how", "TEXT NOT NULL DEFAULT ''"), ("signal_evidence", "score", "REAL"), ("signal_evidence", "judged_at", "TEXT"),
                ("signal_evidence", "closed", "INTEGER NOT NULL DEFAULT 0"), ("signal_evidence", "related", "INTEGER"), ("signal_evidence", "related_at", "TEXT")):
            await store.ensure_column(table, column, kind)
        if "owner" in columns:  # events seen before they were kept are compared again
            await store.execute("DELETE FROM signal_verdicts WHERE key LIKE 'event:%'")
            return
        for column, kind in (("owner", "TEXT NOT NULL DEFAULT 'me'"), ("person", "TEXT NOT NULL DEFAULT ''"), ("address", "TEXT NOT NULL DEFAULT ''"),
                             ("quote", "TEXT NOT NULL DEFAULT ''"), ("since", "TEXT"), ("next_check", "TEXT"), ("done_when", "TEXT NOT NULL DEFAULT ''"),
                             ("closed_as", "TEXT"), ("proof", "TEXT"), ("fields", "TEXT NOT NULL DEFAULT '{}'"), ("vector", "BLOB")):
            await store.ensure_column("signals", column, kind)
        await store.execute("UPDATE signals SET closed_at = COALESCE(closed_at, ?), closed_as = 'gone', proof = 'read again by a newer version'"
                            " WHERE kind IN ('waiting_on_you', 'waiting_on_them', 'due', 'agent_waiting')", (_iso(datetime.now(UTC)),))
        await store.execute("DROP TABLE IF EXISTS signal_verdicts")
        await store.execute("DROP TABLE IF EXISTS mail_verdicts")
        await store.db.executescript(Path(__file__).with_name("schema.sql").read_text(encoding="utf-8"))
        await store.db.commit()

    async def _look_if_on(self) -> None:
        if self.cfg.enabled:
            await self.look()

    # ------------------------------------------------------------------ while nobody is there
    async def work_while_away(self, now: datetime | None = None) -> int:
        """A few more questions to the local model on what piled up, while nobody uses the computer: how many were asked.
        They are the user's minutes, not one of the day's questions, and go to no other model."""
        cfg = self.cfg
        if not (cfg.enabled and cfg.judge_model and cfg.away_minutes_per_day):
            return 0
        if self._idle is None or self._idle.minutes != cfg.away_after_minutes:
            self._watch(cfg.away_after_minutes)
        now = now or datetime.now(UTC)
        if self._last is None or not await self._away(now):
            return 0
        async with self._looking:
            if (found := self._last) is None:  # a look went first and failed
                return 0
            asked = await self._understand(found, set(), now, away=True)
            if not asked:
                self._last = None  # nothing left to ask until the next look finds more
            return asked

    def _watch(self, minutes: int) -> None:
        if self._watching is not None:
            self._watching.cancel()
        self._idle = Idle(minutes)
        self._watching = asyncio.create_task(self._idle.listen(), name="signals:idle")

    @property
    def user_away(self) -> bool:
        return bool(self._idle and self._idle.away)

    async def _away(self, now: datetime) -> bool:
        """Whether one more question may be asked: nobody is here, no chat is being answered, there is power and time left."""
        return bool(self._idle and self._idle.away and not any(self.app.agent._busy.values())
                    and await self._used("ms:away", now) + AWAY_QUESTION_MS <= 60_000 * self.cfg.away_minutes_per_day
                    and await asyncio.to_thread(plugged_in))

    async def stop(self) -> None:
        if self._watching is not None:
            self._watching.cancel()
        await super().stop()

    def _now_local(self, now: datetime) -> datetime:
        return now.astimezone(resolve_tz(self.app.config.assistant.timezone))

    # ------------------------------------------------------------------ noticing
    async def look(self, now: datetime | None = None) -> dict:
        """Read every source once, understand what is new, and tell the user the most useful thing whose time has come."""
        async with self._looking:
            now, self._last = now or datetime.now(UTC), None
            try:
                found, failed = await self._read(now)
            except Unavailable as exc:  # without the list of secrets nothing may be shown, so nothing is read
                log.warning("signals were not read: %s", exc)
                await self.count("unread:secrets", 1, now)
                return {"found": 0, "unavailable": {"secrets": str(exc)}, "told": None}
            await ledger.rename(self.app, found.renamed)
            await self._store(found.signals, now)
            if found.meetings is not None:
                await self._keep_meetings(found.meetings, now)
            for key, (how, proof) in found.over.items():
                await ledger.close(self.app, key, how, proof, now, by="source")
            await self._understand(found, set(failed), now)
            self._last, self._mail_unread = found, "mail" in failed
            await self._cover(found, now)
            await self._upkeep(now)
            told = (await self.prepare_next(now) or await self._work_begins(found, now) or await self.tell_next(now)) if self.app.config.proactivity.enabled else None
            return {"found": len(found.signals) + len(found.conversations) + len(found.notes), "unavailable": failed, "told": told}

    async def _read(self, now: datetime) -> tuple[Found, dict[str, str]]:
        cfg, work = self.cfg, self.app.config.worklog
        projects = self.app.worklog.projects()
        assistant = self.app.config.assistant
        today, me = self._now_local(now).date(), assistant.user_name or "the user"

        waiting: dict[str, dict[str, str]] = defaultdict(dict)
        for r in await self.app.store.fetchall("SELECT key, source, written FROM signal_waiting WHERE item IS NULL"):
            waiting[r["source"]][r["key"]] = r["written"]

        def back(source: str, days: int) -> int:
            """How far to look so that nothing that still waits falls out of sight."""
            return max([since(source, days), *((now - datetime.fromisoformat(at)).days + 1 for at in waiting[source].values())])

        last = {r["name"][5:]: date.fromisoformat(r["day"]) for r in await self.app.store.fetchall(
            "SELECT name, MAX(day) AS day FROM signal_counts WHERE name LIKE 'runs:%' GROUP BY name")}

        def since(source: str, days: int) -> int:
            """``days``, or back to the day of the last look when the computer was off for longer."""
            return max(days, min(CATCH_UP_DAYS, (today - last.get(source, today)).days))

        def tell(kind: str, **fields: Any) -> str:
            return say(assistant.language, kind, **fields)

        jobs: dict[str, tuple[Callable, tuple]] = {
            "journal": (readers.journals, (projects, work.journal_names, today, cfg.due_days, since("journal", readers.NEW_DAYS), self._journals)),
            "git": (readers.repositories, (projects, tell, now, since("git", readers.NEW_DAYS))),
        }
        mail_days = self.app.config.proactivity.followups.max_age_days
        for box in self.mailboxes():
            name = "mail" if box.account == cfg.mail_account else f"mail:{box.account}"
            jobs[name] = (_mail, (name, self._client(projects), box, max(since(name, mail_days), back("mail", mail_days)), me, set(waiting["mail"]), now))
        if work.claude_code_dir:
            jobs["claude_code"] = (readers.coding, (projects, work.claude_code_dir, work.herdr, now, me, await self._open_keys("claude_code"), back("claude_code", 5)))
        if work.joplin_db:
            jobs["joplin"] = (readers.joplin, (projects, work.joplin_db, work.joplin_notebooks, tell, now, today, cfg.due_days, await self._open_keys("joplin"), since("joplin", readers.NEW_DAYS)))
        if work.odoo_database:
            jobs["odoo"] = (readers.odoo_tasks, (projects, work.odoo_database, work.odoo_projects, tell, now, today, cfg.due_days, await self._open_keys("odoo")))
        if cfg.read_sessions and cfg.judge_model:
            start = await self._talks_since(now)
            places = {r["session"]: talks.Place(**{k: v for k, v in dict(r).items() if k != "at"}) for r in await self.app.store.fetchall("SELECT * FROM talk_places")}
            for source, folder in (("claude_code", work.claude_code_dir), ("codex", work.codex_dir)):
                if folder:
                    jobs[f"{source}_messages"] = (_messages, (projects, source, folder, places, start))
        if cfg.github:
            jobs["github"] = (readers.github, (projects, tell, await self._open_keys("github")))

        if cfg.calendar:
            jobs["calendar"] = (_calendar, (now, resolve_tz(assistant.timezone)))

        def timed(fn: Callable, args: tuple) -> tuple[Found, int]:
            start = time.monotonic()
            return fn(*args), round(1000 * (time.monotonic() - start))

        found, failed = Found(), {}
        results = await asyncio.gather(*(asyncio.to_thread(timed, fn, args) for fn, args in jobs.values()), return_exceptions=True)
        for source, result in zip(jobs, results, strict=True):
            if isinstance(result, BaseException):
                failed[source] = str(result) if isinstance(result, Unavailable) else type(result).__name__
                log.warning("%s could not be read for signals: %s", source, failed[source])
                await self.count(f"unread:{source}", 1, now)
                continue
            found.add(result[0])
            await self._timed(source, result[1], now)
        found.conversations = _each_once(found.conversations)
        if any(source.startswith("mail:") for source in failed):  # what waits doesn't say which account it is from
            failed.setdefault("mail", "One of the mail accounts couldn't be read.")
        if self.app.config.handset.duties and cfg.judge_model:
            try:
                found.add(readers.phone(await self.app.handset.letters(now - timedelta(days=readers.PHONE_DAYS)), me, now))
            except Exception as exc:
                failed["phone"] = str(exc) if isinstance(exc, Unavailable) else type(exc).__name__
                await self.count("unread:phone", 1, now)
        if cfg.browser_histories:
            found.signals += await self._pages(projects, tell, now)
        return found, failed

    async def _talks_since(self, now: datetime) -> datetime:
        """The start of the day the user turned this on: what was said before isn't read."""
        if not (since := await self.app.store.get_meta("signals.talks_since")):
            since = _iso(self._now_local(now).replace(hour=0, minute=0, second=0, microsecond=0))
            await self.app.store.set_meta("signals.talks_since", since)
        return max(datetime.fromisoformat(since), now - timedelta(days=KEEP_DAYS - 1))  # older ids aren't known any more

    async def _cover(self, found: Found, now: datetime) -> None:
        """Keep how much of each source was seen, read, left out, still waits or can't be read: the last look of a day."""
        store = self.app.store
        waiting = {r["key"]: r["tries"] for r in await store.fetchall("SELECT key, tries FROM signal_waiting")}
        for source, c in found.coverage.items():
            here = c.keys & set(waiting)
            stuck = sum(waiting[k] >= ledger.TRIES for k in here)
            read = c.done + len(c.keys - set(waiting))
            numbers = {"unit": c.unit, "days": c.days, "seen": read + len(here) + c.failed + sum(c.filtered.values()), "read": read,
                       "filtered": dict(sorted(c.filtered.items())), "waiting": len(here) - stuck, "failed": c.failed + stuck}
            await store.execute("INSERT OR REPLACE INTO signal_coverage(day, source, at, numbers) VALUES(?,?,?,?)",
                                (self._now_local(now).date().isoformat(), source, _iso(now), json.dumps(numbers)))

    async def coverage(self) -> dict[str, dict]:
        """The last look at each source: everything ``seen`` was read, left out on purpose, still waits or failed.
        ``read_share`` is of what was not left out."""
        out = {}
        for r in await self.app.store.fetchall("SELECT source, at, numbers, MAX(day) FROM signal_coverage GROUP BY source ORDER BY source"):
            n = json.loads(r["numbers"])
            wanted = n["seen"] - sum(n["filtered"].values())
            out[r["source"]] = n | {"read_share": round(n["read"] / wanted, 2) if wanted else None, "at": r["at"]}
        return out

    async def sight(self, now: datetime) -> dict:
        """What the assistant's answers can rest on, in counts only: sources read in full, read in part with what is missing,
        unreadable today, and turned off."""
        out: dict[str, Any] = {"whole": [], "in_part": {}, "unreadable_at_times_today": [], "turned_off": [s for s, on in {
            "mail": self.cfg.mail_account or self.cfg.more_mail_accounts, "calendar": self.cfg.calendar, "github": self.cfg.github,
            "phone": self.app.config.handset.enabled, "meeting notes": self.app.config.meeting_texts.enabled, "coding sessions": self.cfg.read_sessions}.items() if not on]}
        for name, c in (await self.coverage()).items():
            short = {k: c[k] for k in ("waiting", "failed") if c[k]} | ({"left_out_by_rule": n} if (n := sum(c["filtered"].values())) else {})
            if short:
                out["in_part"][name] = {"unit": c["unit"], "seen": c["seen"], "read": c["read"], **short}
            else:
                out["whole"].append(name)
        notes, read = await self.app.meeting_texts.read_so_far()
        if notes > read:
            out["in_part"]["meeting notes"] = {"seen": notes, "read": read, "waiting": notes - read}
        day = self._now_local(now).date().isoformat()
        out["unreadable_at_times_today"] = [r["name"].split(":", 1)[1] for r in await self.app.store.fetchall(
            "SELECT name FROM signal_counts WHERE day = ? AND name LIKE 'unread:%' AND n > 0", (day,))]
        return out

    async def _open_keys(self, source: str) -> set[str]:
        """What this source said is open and can take back itself, not what the user noted there."""
        return {r["key"] for r in await self.app.store.fetchall(
            "SELECT key FROM signals WHERE source = ? AND closed_at IS NULL AND key NOT LIKE 'note:%'", (source,))}

    async def _timed(self, what: str, ms: int, now: datetime) -> None:
        await self.count(f"ms:{what}", ms, now)
        await self.count(f"runs:{what}", 1, now)

    def mailbox(self) -> Mailbox:
        cfg = self.cfg
        if self._mailbox is None or (self._mailbox.config, self._mailbox.account) != (cfg.mail_config, cfg.mail_account):
            self._mailbox = Mailbox(cfg.mail_config, cfg.mail_account)
        return self._mailbox

    def mailboxes(self) -> list[Mailbox]:
        """Every account to watch, the main one first."""
        cfg = self.cfg
        more = [a for a in dict.fromkeys(cfg.more_mail_accounts) if a and a != cfg.mail_account]
        self._more_boxes = {a: box if (box := self._more_boxes.get(a)) and box.config == cfg.mail_config else Mailbox(cfg.mail_config, a) for a in more}
        return [*([self.mailbox()] if cfg.mail_account else []), *self._more_boxes.values()]

    def whole_mail(self, m: Message, most: int) -> bytes | None:
        """A message with its files, from the account it lies in: two accounts may use the same folder and number."""
        boxes = [b for b in (self._mailbox, *self._more_boxes.values()) if b is not None]
        box = next((b for b in boxes if len(boxes) > 1 and b.headers.get(m.place, {}).get("message_id") == m.id), boxes[0])
        return box.whole(m.place, most)

    def _ollama(self) -> str:
        """The model server on this computer. An address elsewhere is refused: mail must not leave."""
        provider = self.app.config.models.providers.get("ollama")
        return self._here((provider.api_base if provider and provider.api_base else "http://127.0.0.1:11434").rstrip("/"))

    @staticmethod
    def _here(url: str) -> str:
        if urlsplit(url).hostname not in ("localhost", "127.0.0.1", "::1"):
            raise Unavailable("The model server is not on this computer.")
        return url

    async def _allowed(self, now: datetime, reading: bool = False) -> bool:
        """Count one question to the local model, unless today's number is used up. ``reading`` leaves some of them for
        checking notices, or a day full of mail would silence the ones it leads to."""
        most = self.cfg.judgements_per_day
        if reading:
            most -= most // KEPT_FREE
            if self._now_local(now).hour < 12 and self.app.proactivity._quiet(now):
                most //= 2  # the night works on what piled up: what comes in by day needs its turn too
        if await self._used("judged", now) >= most:
            return False
        await self.count("judged", 1, now)
        return True

    async def _understand(self, found: Found, failed: set[str], now: datetime, away: bool = False) -> int:
        """Let the local model work on what waits: how many questions it was asked. What it doesn't get to waits for the
        next look, whatever its age. ``away``: on the user's extra minutes, with what an earlier look found."""
        if not self.cfg.judge_model:
            return 0
        left, start, lane = JUDGED_PER_LOOK, time.monotonic(), ""
        began: float | None = None

        async def book_time() -> None:
            """Put the time the last question really took in place of what was booked for it."""
            nonlocal began
            if began is not None:
                took, began = round(1000 * (time.monotonic() - began)), None
                await self.count("ms:away", took - AWAY_QUESTION_MS, now)

        async def allow() -> bool:
            nonlocal left, began
            if away:
                await book_time()
                if not await self._away(now):
                    return False
                await self.count("ms:away", AWAY_QUESTION_MS, now)
                await self.count("judged_away", 1, now)
                began = time.monotonic()
            elif not await self._allowed(now, reading=True):
                return False
            left -= 1
            used[lane] += 1
            await self.count(f"asked:{lane}", 1, now)
            return True

        async with httpx.AsyncClient(trust_env=False) as client:
            try:
                book = Ledger(self.app, LocalModel(client, self._ollama(), self.cfg.judge_model), allow, now, self._failures)
            except Unavailable as exc:
                log.warning("nothing was read by the local model: %s", exc)
                return 0
            if not away:
                await self._take_in(book, found, failed, now)
            await book.weigh_projects()
            here = {c.key: c for c in found.conversations}
            lanes: dict[str, Callable] = {
                "mail": lambda: book.read_next("mail", here), "phone": lambda: book.read_next("phone", here), "claude_code": lambda: book.read_next("claude_code", here),
                "links": book.link, "checks": lambda: vet.vet_next(book, found.events), "memory": book.compare, "notes": book.pick_lines, "talks": book.read_talk}
            if self.app.config.meeting_texts.enabled and self.app.config.meeting_texts.points_days:
                lanes["meetings"] = lambda: self._agreed(book, now)
            if self.app.config.documents.enabled:
                lanes["documents"] = lambda: self.app.documents.read_next(book)
            used = {name: await self._used(f"asked:{name}", now) for name in lanes}
            while left > 0 and lanes:
                lane = min(lanes, key=lambda name: used[name] / (SHARES[name] * (SOON_SHARE if name == "meetings" and book.meets_soon else 1)))
                try:
                    if not await lanes[lane]():
                        del lanes[lane]
                    elif lane in ("notes", "talks"):  # what was picked may repeat a memory
                        lanes["memory"] = book.compare
                except OutOfTurns:  # the others may still have work without a question
                    del lanes[lane]
                except ModelAway as exc:
                    log.warning("the local model can't be reached: %s", exc)
                    await self.count("judged_away" if away else "judged", -1, now)
                    await self.count(f"asked:{lane}", -1, now)
                    await self.count("model_away", 1, now)
                    break
                except NotJudged as exc:
                    log.warning("the local model gave no usable answer: %s", exc)
                    await self.count("not_judged", 1, now)
                    del lanes[lane]  # the same question at once gets the same answer
        await book_time()
        if left < JUDGED_PER_LOOK and not away:
            await self.count("ms:local_model", round(1000 * (time.monotonic() - start)), now)
        return JUDGED_PER_LOOK - left

    async def _take_in(self, book: Ledger, found: Found, failed: set[str], now: datetime) -> None:
        """Write down what a look found, before anything is asked about it."""
        await book.settle_conflicts()
        await book.queue(found.conversations, found.notes, failed)
        for talk in found.talks:
            await book.take(talk)
        await book.remember(found.events + [
            Event(f"line:{line.key(n.project)}", n.source, n.project, n.private, _iso(min(now, book.end_of(line.said))), line.text)
            for n in found.notes for line in n.lines if (book.today - line.said).days <= n.days])
        await book.link(asking=False)

    async def _agreed(self, book: Ledger, now: datetime) -> bool:
        """Read one stretch of meeting notes. Tasks of a recent meeting that name somebody become private duties; the rest
        is only shown with its meeting."""
        texts, today = self.app.meeting_texts, self._now_local(now).date()
        for _ in range(SETTLED_AT_ONCE):
            if (over := await texts.read_to_end(today)) is None:
                break
            await book.no_longer_in_notes(*over)
            if not await texts.settle(over[0]):
                break
        in_turn = await self._used_ever("read:meetings") % OLDEST_EVERY == OLDEST_EVERY - 1
        rank = (lambda m: m.day) if in_turn else (lambda m: (book.urgency(m.project), -date.fromisoformat(m.day).toordinal()))
        if (new := await texts.unread(today, rank)) is None:
            return False
        meeting, part, lines = new
        try:
            found = await book.points(lines)
        except (OutOfTurns, ModelAway):
            raise
        except NotJudged:
            await texts.keep_points(meeting, part, None)
            raise
        await texts.keep_points(meeting, part, found)
        await self.count("read:meetings", 1, now)
        day = date.fromisoformat(meeting.day)
        if (today - day).days <= MEETING_DAYS:
            here = await texts.lines_of(meeting)
            for n, p in enumerate(found):
                if p.owner in ("me", "them"):
                    await book.from_meeting(f"meeting:{part}:{n}", p, meeting, here)
        return True

    async def _used_ever(self, name: str) -> int:
        return (await self.app.store.fetchone("SELECT COALESCE(SUM(n), 0) AS n FROM signal_counts WHERE name = ?", (name,)))["n"]

    async def _used(self, name: str, now: datetime) -> int:
        row = await self.app.store.fetchone("SELECT n FROM signal_counts WHERE day = ? AND name = ?", (self._now_local(now).date().isoformat(), name))
        return row["n"] if row else 0

    async def _pages(self, projects: Projects, tell: Callable, now: datetime) -> list[Signal]:
        """The user is reading about something they have a note on."""
        titles = await asyncio.to_thread(readers.pages, self.cfg.browser_histories, now - timedelta(minutes=2 * self.cfg.interval_minutes))
        await self.count("pages", len(titles), now)
        out: dict[str, Signal] = {}
        for title in titles[:PAGE_MATCHES]:
            result, by_meaning = await self.app.folders._search(title, limit=5, window=False)
            pieces = [r for r in result.get("results") or [] if by_meaning and (r.get("similarity") or 0) >= self.cfg.page_similarity]
            if not pieces:
                continue
            best = max(pieces, key=lambda r: r["similarity"])
            heading = clean((best.get("heading") or best["file"]).split(" > ")[-1], 120)
            key = f"page:{readers._hash(best['file'], heading)}"
            out.setdefault(key, Signal("seen_before", key, "browser", projects.of(best["file"]), tell(
                "seen_before", project=projects.of(best["file"]), day=best.get("date") or "-", line=heading),
                True, 0.76, mark=heading, fields={"subject": heading}))
        return list(out.values())

    def _client(self, projects: Projects) -> Callable[[str], str]:
        """Which client a text names, called like the client's project: "" when none, and also when it names several, because then
        the text alone doesn't say whose it is. A name inside a longer word is another word, except in a mail domain."""
        names = "|".join(re.escape(c.strip()) for c in sorted(self.cfg.clients, key=len, reverse=True) if c.strip())
        pattern = re.compile(rf"(?<![^\W_])({names})(?:s?(?![^\W_])|(?=[\w-]*\.[a-z]{{2,}}))", re.IGNORECASE) if names else None

        def client(text: str) -> str:
            found = {projects.named(re.sub(r"[\W_]", "", m[1].lower())) for m in pattern.finditer(text or "")} if pattern else set()
            return found.pop() if len(found) == 1 else ""
        return client

    async def _store(self, found: list[Signal], now: datetime) -> None:
        """What a source states by itself. One the user closed opens again only when something new happened; one its source
        closed, as soon as the source lists it again."""
        store, stamp = self.app.store, _iso(now)
        taken_back = {r["key"] for r in await store.fetchall(
            "SELECT s.key FROM signals s WHERE s.closed_at IS NOT NULL AND (SELECT by FROM signal_closings c WHERE c.key = s.key ORDER BY c.id DESC LIMIT 1) = 'source'")}
        for s in found:
            if s.key in taken_back:
                await store.execute("UPDATE signals SET closed_at = NULL, closed_as = NULL, proof = NULL, next_check = ? WHERE key = ?", (stamp, s.key))
        before = {r["key"]: r["mark"] for r in await store.fetchall("SELECT key, mark FROM signals")}
        for s in found:
            if before.get(s.key) != s.mark:
                await self.count(f"event:{s.source}", 1, now)
            await store.execute(
                "INSERT INTO signals(key, kind, source, project, text, private, value, mark, due_at, first_seen, last_seen, next_check, done_when, fields, since)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,'source',?,?) ON CONFLICT(key) DO UPDATE SET kind = excluded.kind, source = excluded.source,"
                " project = excluded.project, text = excluded.text, private = excluded.private, value = excluded.value, due_at = excluded.due_at,"
                " last_seen = excluded.last_seen, fields = excluded.fields, since = excluded.since,"
                " next_check = CASE WHEN mark = excluded.mark THEN next_check ELSE excluded.next_check END,"
                " closed_at = CASE WHEN mark = excluded.mark THEN closed_at END, closed_as = CASE WHEN mark = excluded.mark THEN closed_as END,"
                " proof = CASE WHEN mark = excluded.mark THEN proof END, mark = excluded.mark",
                (s.key, s.kind, s.source, s.project, s.text, int(s.private), s.value, s.mark, s.due_at, stamp, stamp, stamp,
                 json.dumps(s.fields, ensure_ascii=False), s.since))

    async def _rename_projects(self) -> None:
        """The settings may have learned since that two names are one project: what is kept under the old one moves."""
        store, projects = self.app.store, self.app.worklog.projects()
        for table in ("signals", "signal_events"):
            for r in await store.fetchall(f"SELECT DISTINCT project FROM {table} WHERE project != ''"):
                if (name := projects.named(r["project"])) != r["project"]:
                    await store.execute(f"UPDATE {table} SET project = ? WHERE project = ?", (name, r["project"]))

    async def _keep_meetings(self, meetings: list[calendar.Meeting], now: datetime) -> None:
        """What the calendars say replaces what they said before. How long a change took to arrive is measured."""
        store = self.app.store
        known = {r["id"]: r["mark"] for r in await store.fetchall("SELECT id, mark FROM signal_meetings")}
        last = await store.get_meta("signals.calendar_read")
        await store.db.executemany(
            "INSERT INTO signal_meetings(id, start, end, all_day, title, private, people, mark, first_seen) VALUES(?,?,?,?,?,?,?,?,?)"
            " ON CONFLICT(id) DO UPDATE SET start = excluded.start, end = excluded.end, all_day = excluded.all_day, title = excluded.title,"
            " private = excluded.private, people = excluded.people, mark = excluded.mark",
            [(m.id, _iso(m.start), _iso(m.end), int(m.all_day), m.title, int(m.private), json.dumps(m.people), m.mark, _iso(now)) for m in meetings])
        here = {m.id for m in meetings}
        await store.db.executemany("DELETE FROM signal_meetings WHERE id = ? AND end > ?", [(i, _iso(now)) for i in known if i not in here])
        await store.db.commit()
        waits = [(now - m.changed).total_seconds() / 60 for m in meetings if last and m.changed and known.get(m.id) != m.mark and _iso(m.changed) > last]
        if waits:
            await self.count("calendar_changes", len(waits), now)
            await self.count("calendar_minutes", round(sum(waits)), now)
        await store.set_meta("signals.calendar_read", _iso(now))

    async def upcoming(self, now: datetime, hours: int = 12, limit: int = 8) -> list[dict]:
        """The next meetings as a model may see them: time and title, or only that the user is busy."""
        if not (self.cfg.calendar and self.cfg.calendar_titles):
            return []
        rows = await self.app.store.fetchall(
            "SELECT * FROM signal_meetings WHERE start > ? AND start <= ? ORDER BY start LIMIT ?", (_iso(now), _iso(now + timedelta(hours=hours)), limit))
        projects, out = self.app.worklog.projects(), []
        client = self._client(projects)
        for r in rows:
            about = await prepare(self.app, r["title"], json.loads(r["people"]), now=now)
            # a client's name may be seen; a project of the user's own that isn't shared may not
            kept = about.project and not projects.is_shared(about.project) and not client(about.project)
            hidden = r["private"] or projects.mentions_private(r["title"]) or kept
            out.append({"summary": say(self.app.config.assistant.language, "busy") if hidden else clean(r["title"], 120),
                        "start": self._now_local(datetime.fromisoformat(r["start"])).isoformat(), "end": self._now_local(datetime.fromisoformat(r["end"])).isoformat()}
                       | ({"all_day": True} if r["all_day"] else {}))
        return out

    async def prepare_next(self, now: datetime) -> str | None:
        """Tell what is open with a client in time before a meeting with them. Nothing known: nothing told."""
        cfg, store, pro = self.cfg, self.app.store, self.app.proactivity
        if not (cfg.calendar and cfg.prepare_minutes) or pro._quiet(now):
            return None
        if await self._used("prepared", now) >= PREPARED_PER_DAY:
            return None
        rows = await store.fetchall(
            "SELECT * FROM signal_meetings WHERE start > ? AND start <= ? AND all_day = 0 AND COALESCE(prepared, '') NOT IN (mark, 'nothing ' || mark) ORDER BY start",
            (_iso(now), _iso(now + timedelta(days=1))))
        for r in rows:
            begins = datetime.fromisoformat(r["start"])
            when = begins - timedelta(minutes=cfg.prepare_minutes)
            for _ in range(96):  # out of the quiet hours, to the evening before
                if not pro._quiet(when):
                    break
                when -= timedelta(minutes=cfg.interval_minutes)
            if when > now:
                continue
            about = await prepare(self.app, r["title"], json.loads(r["people"]), now=now)
            await store.execute("UPDATE signal_meetings SET prepared = ? WHERE id = ?", (r["mark"] if about else f"nothing {r['mark']}", r["id"]))
            if not about:
                await self.count("nothing_to_prepare", 1, now)
                continue
            text = await self._preparation(r, about, now)
            await self.count("prepared", 1, now)
            await pro.tell(key=f"meeting:{r['id']}", kind="meeting_prep", text=text, value=0.95, now=now, source=PRIVATE_SOURCE,
                           why=say(self.app.config.assistant.language, "why_prepare"))
            return f"meeting:{r['id']}"
        return None

    async def _sides(self, about: Prepared, now: datetime) -> list[str]:
        """What each side waits for, a line each in the user's language. Raises :class:`NotJudged` when that can't be said."""
        language, mine = self.app.config.assistant.language, about.mine[:PREPARED_LINES]
        duties, out = mine + about.theirs[:PREPARED_LINES], []
        said = await self._in_words([subject(d) for d in duties], "\n".join(d["quote"] for d in duties if d["private"] and d["done_when"] != "report"), now) if duties else []
        for kind, all_of, lines in (("mine", about.mine, said[:len(mine)]), ("theirs", about.theirs, said[len(mine):])):
            if lines:
                more = [say(language, "prepare_more", count=len(all_of) - len(lines))] if len(all_of) > len(lines) else []
                out.append(say(language, f"prepare_{kind}", lines="; ".join([line.rstrip(" .") for line in lines] + more)))
        return out

    async def _work_begins(self, found: Found, now: datetime) -> str | None:
        """The user has just begun to work on a project: the moment to hear what its people wait for, all at once instead
        of one by one at any hour."""
        cfg, store, pro, language = self.cfg, self.app.store, self.app.proactivity, self.app.config.assistant.language
        fresh = _iso(now - timedelta(minutes=2 * cfg.interval_minutes))
        projects = list(dict.fromkeys(s.project for t in found.talks for s in sorted(t.said, key=lambda s: s.at, reverse=True) if s.project and s.at >= fresh))
        if not (projects and cfg.work_notices_per_day) or pro._quiet(now):
            return None
        day = await store.fetchone(
            "SELECT COUNT(*) AS n, COALESCE(SUM(item_id LIKE 'work:%'), 0) AS work FROM proactive_suggestions WHERE source IN (?,?) AND created_at >= ?",
            (PRIVATE_SOURCE, SHARED_SOURCE, pro._local_midnight_iso(now)))
        liked = (await pro.preference_scores()).get("work_begins", 0)
        if day["n"] >= cfg.notices_per_day or day["work"] >= cfg.work_notices_per_day or LEARNED * liked + CERTAIN < cfg.min_value:
            return None
        for project in projects:
            key = f"work:{project}"
            again = await store.fetchone(
                "SELECT 1 FROM proactive_suggestions s LEFT JOIN proactive_feedback f ON f.suggestion_id = s.id WHERE s.item_id = ? AND (s.created_at >= ?"
                " OR (f.value IN ('useless','known','wrong','dismiss') AND f.created_at >= ?))",
                (key, _iso(now - timedelta(days=WORK_AGAIN_DAYS)), _iso(now - timedelta(days=self.app.config.proactivity.dismissed_quiet_days))))
            if again or self._unsaid.get((key, ""), 0) >= WORDING_TRIES:
                continue
            about = await prepare(self.app, project, now=now)
            # one alone is told at its own time, and so is one the user heard of or put off
            about.mine = [d for d in about.mine if d["kind"] in EXPECTED and (d["next_check"] or "9") <= _iso(now)]
            about.theirs = []
            if about.project != project or len(about.mine) < 2:
                continue
            try:
                lines = await self._sides(about, now)
            except (NotJudged, Unavailable) as exc:
                log.warning("what waits in a project could not be put into words: %s", exc)
                self._tried((key, ""), exc)
                continue
            await pro.tell(key=key, kind="work_begins", text="\n".join([say(language, "work_begins", project=project), *lines, say(language, "prepare_all", project=project)]),
                           value=CERTAIN, now=now, why=say(language, "why_work"), source=PRIVATE_SOURCE)
            today = self._now_local(now).date()
            for d in about.mine[:PREPARED_LINES]:
                await store.execute("UPDATE signals SET told_mark = mark, told_at = ?, next_check = ? WHERE key = ?", (_iso(now), self._again(d, today), d["key"]))
            return key
        return None

    async def _preparation(self, meeting: Any, about: Prepared, now: datetime) -> str:
        """The notice: each side's most pressing matters in the user's language, or only how many when they can't be put
        into words that aren't somebody else's."""
        language = self.app.config.assistant.language
        begins = self._now_local(datetime.fromisoformat(meeting["start"]))
        at = f"{begins:%H:%M}" if begins.date() == self._now_local(now).date() else f"{begins:%d.%m. %H:%M}"
        out = [say(language, "prepare", at=at, title=meeting["title"], project=about.project or ", ".join(json.loads(meeting["people"])))]
        try:
            out += await self._sides(about, now)
        except (NotJudged, Unavailable) as exc:
            log.warning("a preparation could not be put into words: %s", exc)
            out.append(say(language, "prepare_counts", mine=len(about.mine), theirs=len(about.theirs)))
        if about.decided:
            out.append(say(language, "prepare_decided", lines="; ".join(clean(d["text"], 160).rstrip(" .") for d in about.decided[:PREPARED_LINES])))
        if about.project:
            out.append(say(language, "prepare_all", project=about.project))
        return "\n".join(out)

    async def _upkeep(self, now: datetime) -> None:
        if (find := getattr(self.app, "find", None)) is not None:
            await find.learn()
        store, today, old_day = self.app.store, self._now_local(now).date().isoformat(), _iso(now - timedelta(days=KEEP_DAYS))
        await self._rename_projects()
        await store.execute("UPDATE signals SET missed = 'The day passed and nothing was said' WHERE due_at < ? AND told_at IS NULL"
                            f" AND missed IS NULL AND closed_at IS NULL AND owner = 'me' AND {IN_TIME}", (today,))
        # a page the user read yesterday is no news; everything else waits for proof
        await store.execute("DELETE FROM signals WHERE kind = 'seen_before' AND last_seen < ? AND told_at IS NULL", (_iso(now - timedelta(days=1)),))
        # what a chat with one side only left open is a guess: it ends by itself
        await store.execute("UPDATE signals SET closed_at = ?, closed_as = 'faded', proof = 'Nothing more was heard of it' WHERE closed_at IS NULL"
                            " AND json_extract(fields, '$.partly') AND due_at IS NULL AND postponed_to IS NULL AND since < ?", (_iso(now), _iso(now - timedelta(days=readers.PHONE_DAYS))))
        await store.execute("DELETE FROM signals WHERE closed_at < ? OR (done_when = 'source' AND closed_at IS NULL AND last_seen < ?)", (_iso(now - timedelta(days=CLOSED_DAYS)), old_day))
        for table in ("signal_evidence", "signal_closings"):
            await store.execute(f"DELETE FROM {table} WHERE key NOT IN (SELECT key FROM signals)")
        await store.execute(f"DELETE FROM signal_verdicts WHERE at < ? AND NOT ({ledger.WAITS_FOR_CHECK_IN}) AND NOT ({ledger.WAITS_TO_COMPARE})", (old_day,))
        await store.execute("DELETE FROM talk_messages WHERE at < ? AND id NOT IN (SELECT json_extract(item, '$.message') FROM signal_waiting WHERE item IS NOT NULL AND "
                            f"{ledger.FROM_TALKS})", (old_day,))
        await store.execute("DELETE FROM talk_places WHERE at < ?", (old_day,))
        for table in ("signal_mail_files", "signal_files"):
            await store.execute(f"DELETE FROM {table} WHERE at < ?", (_iso(now - timedelta(days=FILE_DAYS)),))
        await store.execute("DELETE FROM signal_meetings WHERE end < ?", (_iso(now - timedelta(days=30)),))
        await store.execute("DELETE FROM signal_events WHERE at < ? AND checked_at IS NOT NULL", (_iso(now - timedelta(days=EVENT_DAYS)),))
        await store.execute("DELETE FROM resource_samples WHERE at < ?", (old_day,))
        await store.execute("DELETE FROM signal_coverage WHERE at < ?", (old_day,))

    # ------------------------------------------------------------------ telling
    async def tell_next(self, now: datetime) -> str | None:
        """Tell the most useful open thing whose time has come, one at a time, within the daily number."""
        cfg, store, pro = self.cfg, self.app.store, self.app.proactivity
        if pro._quiet(now):
            return None
        told = await store.fetchone(
            "SELECT COUNT(*) AS n, MAX(created_at) AS last FROM proactive_suggestions WHERE source IN (?,?) AND created_at >= ?",
            (PRIVATE_SOURCE, SHARED_SOURCE, pro._local_midnight_iso(now)),
        )
        if told["n"] >= cfg.notices_per_day or (told["last"] or "") > _iso(now - timedelta(minutes=cfg.gap_minutes)):
            return None
        if key := await unsaid.after_meeting(self, now):
            return key
        scores = await pro.preference_scores()
        # an unwanted notice stays quiet for a while; what it was about stays open
        unwanted = {r["item_id"] for r in await store.fetchall(
            "SELECT s.item_id FROM proactive_suggestions s JOIN proactive_feedback f ON f.suggestion_id = s.id"
            " WHERE s.source IN (?,?) AND f.value IN ('useless','known','wrong','dismiss') AND f.created_at >= ?",
            (PRIVATE_SOURCE, SHARED_SOURCE, _iso(now - timedelta(days=self.app.config.proactivity.dismissed_quiet_days))))}
        times = {r["item_id"]: r["n"] for r in await store.fetchall(
            "SELECT item_id, COUNT(*) AS n FROM proactive_suggestions WHERE source IN (?,?) GROUP BY item_id", (PRIVATE_SOURCE, SHARED_SOURCE))}
        lately = {_matter(r["item_id"]) for r in await store.fetchall(
            "SELECT item_id FROM proactive_suggestions WHERE source IN (?,?) AND created_at >= ?",
            (PRIVATE_SOURCE, SHARED_SOURCE, _iso(now - SPOKEN_LATELY)))}
        rows = await store.fetchall("SELECT * FROM signals WHERE closed_at IS NULL AND next_check <= ?", (_iso(now),))
        today, ranked = self._now_local(now).date(), []
        letters = [e for e in self._last.events if e.source == "mail"] if self._last else []
        for r in rows:
            stated = r["kind"] not in FOUND_KINDS
            put_off = bool(r["postponed_to"]) and r["postponed_to"] <= _iso(now)  # the user chose this moment
            if (r["key"] in unwanted and not put_off) or (stated and r["last_seen"] < _iso(now)):
                continue
            if vet.vetted(r) and not put_off and (self._mail_unread or vet.doubt(r) or vet.wanted(r, letters)):
                continue  # not sure that it is open: silence costs less than a wrong word
            # what was done about it may be known already: look there first, unless its day is here
            if self.cfg.judge_model and r["kind"] in LINKED_KINDS and r["matched_at"] is None and (r["due_at"] or "9") > (today + timedelta(days=1)).isoformat():
                continue
            if not stated and not put_off and r["kind"] != "agent_waiting" and (times.get(r["key"], 0) >= TOLD_AT_MOST or _matter(r["key"]) in lately):
                continue
            value = self._worth(r, today) + LEARNED * max(-5, min(5, scores.get(f"signal_{r['kind']}", 0)))
            if value >= cfg.min_value and (r["private"] or not stated or r["value"] >= CERTAIN):
                ranked.append((value, r))
        for value, r in sorted(ranked, key=lambda v: v[0], reverse=True):
            this = (r["key"], r["mark"])
            if self._unsaid.get(this, 0) >= WORDING_TRIES:
                continue
            # one mail is one notice, however many things it asks for
            beside = [d for v, d in ranked if d["key"] != r["key"] and r["source"] == "mail" and _matter(d["key"]) == _matter(r["key"])
                      and (d["since"], d["owner"]) == (r["since"], r["owner"])][:2]
            try:
                text, why = await self._words(r, now, beside)
            except (NotJudged, Unavailable) as exc:
                log.warning("a notice could not be put into words: %s", exc)
                self._tried(this, exc)
                await self.count("wording_away" if isinstance(exc, ModelAway) else "not_worded", 1, now)
                continue
            await pro.tell(key=r["key"], kind=f"signal_{r['kind']}", text=text, value=min(1.0, value), now=now, why=why,
                           source=PRIVATE_SOURCE if r["private"] else SHARED_SOURCE)
            for d in (r, *beside):
                await store.execute("UPDATE signals SET told_mark = mark, told_at = ?, next_check = ?, postponed_to = NULL WHERE key = ?", (_iso(now), self._again(d, today), d["key"]))
            return r["key"]
        return await unsaid.weekly(self, now) or await self._ask_back(now)

    async def _ask_back(self, now: datetime) -> str | None:
        """When there is nothing else to say: was something closed rightly, were two things really one matter? The user's
        answers are the only measure of that. First what a model closed, then links and rejected pairs by turns."""
        cfg, store, pro = self.cfg, self.app.store, self.app.proactivity
        asked = await store.fetchone("SELECT COUNT(*) AS n FROM proactive_suggestions WHERE (item_id LIKE 'link:%' OR item_id LIKE 'closing:%') AND created_at >= ?", (pro._local_midnight_iso(now),))
        if not cfg.judge_model or asked["n"] >= cfg.link_checks_per_day:
            return None
        fields = "s.text AS duty, s.quote, s.private AS duty_private, s.person, s.address AS theirs, s.source AS duty_source, v.address FROM"
        new = "NOT EXISTS (SELECT 1 FROM proactive_suggestions p WHERE p.item_id ="
        pair = await store.fetchone(
            f"SELECT 'closing:' || c.id AS item, c.by, COALESCE(c.shown_at, c.at) AS at, v.source, v.text AS line, v.private, 1 AS closed, 1 AS linked, {fields}"
            " signal_closings c JOIN signals s ON s.key = c.key LEFT JOIN signal_events v ON v.ref = c.ref"
            f" WHERE c.by IN ({MODEL_CLOSED}) AND c.right IS NULL AND c.withdrawn IS NULL AND {new} 'closing:' || c.id) ORDER BY c.at DESC LIMIT 1") or await store.fetchone(
            f"SELECT 'link:' || e.key || '|' || e.ref AS item, '' AS by, e.at, e.source, e.line, e.private, 0 AS closed, e.linked, {fields}"
            " signal_evidence e JOIN signals s ON s.key = e.key LEFT JOIN signal_events v ON v.ref = e.ref WHERE e.related IS NULL AND e.closed = 0"
            f" AND e.how != '' AND {new} 'link:' || e.key || '|' || e.ref) ORDER BY (SELECT COUNT(*) FROM signal_evidence o"
            " WHERE o.related IS NOT NULL AND o.linked = e.linked), e.linked DESC, e.score DESC, e.judged_at DESC LIMIT 1")
        if pair is None or self._unsaid.get((pair["item"], ""), 0) >= WORDING_TRIES:
            return None
        key, source = pair["item"], pair["source"] or pair["duty_source"]
        language, day = self.app.config.assistant.language, self._now_local(datetime.fromisoformat(pair["at"])).date()
        letter = source in ("mail", "phone") or not pair["line"]
        try:
            # a mail is named by its day and person only: its words are somebody else's
            task, *line = await self._in_words([pair["duty"]] if letter else [pair["duty"], clean(pair["line"], 200)], pair["quote"] if pair["duty_private"] and pair["duty_source"] != "meeting" else "", now)
        except (NotJudged, Unavailable) as exc:
            log.warning("a question to the user could not be put into words: %s", exc)
            self._tried((key, ""), exc)
            return None
        same_person = pair["address"] is None or pair["address"] == pair["theirs"]
        event = say(language, "a_message" if source == "phone" else "a_letter", person=pair["person"] if pair["person"] and same_person else pair["address"] or "?", day=day) if letter else say(
            language, "a_record", source=source, day=day, line=line[0].rstrip(" ."))
        text = say(language, "closed_by_link" if pair["closed"] else "linked" if pair["linked"] else "not_linked", task=task.rstrip(" ."), event=event)
        await pro.tell(key=key, kind="closing_check" if pair["closed"] else "link_check", text=text, value=cfg.min_value, now=now,
                       why=say(language, "why_closing" if pair["closed"] else "why_link"),
                       source=PRIVATE_SOURCE if pair["private"] or pair["duty_private"] else SHARED_SOURCE)
        await self.count("asked_back", 1, now)
        return key

    @staticmethod
    def _worth(r: Any, today: date) -> float:
        if r["kind"] not in FOUND_KINDS:
            return r["value"]
        if vet.doubt(r) and not r["postponed_to"]:  # what the user put off themselves is worth what it was
            return DOUBTED
        if r["due_at"] and r["owner"] == "me":
            return readers.nearness(date.fromisoformat(r["due_at"]), today)
        return 0.86 if r["owner"] == "me" and r["since"] and (today - date.fromisoformat(r["since"][:10])).days >= 5 else r["value"]

    def _again(self, r: Any, today: date) -> str | None:
        """When to come back to it: around its day, else after a week. Something without a day that a source states is
        told once for each thing that happens to it."""
        if r["due_at"]:
            due = date.fromisoformat(r["due_at"])
            day = next((d for d in (due - timedelta(days=1), due + timedelta(days=1)) if d > today), None)
        else:
            day = today + timedelta(days=TELL_AGAIN_DAYS) if r["kind"] in FOUND_KINDS else None
        zone = resolve_tz(self.app.config.assistant.timezone)
        return _iso(datetime(day.year, day.month, day.day, tzinfo=zone)) if day else None

    async def _words(self, r: Any, now: datetime, beside: Sequence[Any] = ()) -> tuple[str, str]:
        """``(notice, reason)`` in the user's language. Other people's text goes in only rewritten and translated.
        ``beside``: what else the same mail asks for."""
        language, fields = self.app.config.assistant.language, json.loads(r["fields"])
        about = {"person": r["person"], "project": r["project"], "days": max(0, (now - datetime.fromisoformat(r["since"] or r["first_seen"])).days)}
        own_note = r["done_when"] == "report"
        text = fields.get("subject") or (r["text"] if r["kind"] in FOUND_KINDS else "")
        if not self.cfg.judge_model and r["kind"] in ("due_task", "seen_before"):
            text = ""  # the user's own words: the rule's sentence is fine as it is
        if text:
            said, *more = await self._in_words([text, *(d["text"] for d in beside)], "" if own_note else "\n".join(d["quote"] for d in (r, *beside)), now)
            how = "note" if own_note else "chat" if fields.get("partly") and r["kind"] in ("waiting_on_you", "promised_to_you") else "tell"
            notice = say(language, f"{how}_{r['kind']}", task=said.rstrip(" ."), **about)
            if r["due_at"]:
                notice += " " + say(language, "deadline", day=date.fromisoformat(r["due_at"]))
            notice += "".join(" " + say(language, "same_mail", task=other.rstrip(" .")) for other in more)
        else:
            notice = r["text"].split("\n")[0]
        if fields.get("like") and (like := await self.app.store.fetchone(
                "SELECT source, since, first_seen FROM signals WHERE key = ? AND closed_at IS NULL", (fields["like"],))):
            notice += " " + say(language, "may_be_same", source=like["source"], day=self._now_local(datetime.fromisoformat(like["since"] or like["first_seen"])).date())
        step = await self.app.store.fetchone(
            f"SELECT stage, source FROM signal_evidence WHERE key = ? AND stage != 'none' AND {COUNTS} ORDER BY at DESC LIMIT 1", (r["key"],))
        if step:
            notice += " " + say(language, "step", stage=step["stage"], source=step["source"])
        return notice, say(language, "why", source=r["source"], day=self._now_local(datetime.fromisoformat(r["since"] or r["first_seen"])).date())

    def _tried(self, what: tuple[str, str], exc: Exception) -> None:
        """Count a wording that failed by itself. One nobody could be asked for keeps all its tries."""
        if not isinstance(exc, ModelAway):
            self._unsaid[what] = self._unsaid.get(what, 0) + 1

    async def _in_words(self, texts: list[str], source: str, now: datetime) -> list[str]:
        """``texts`` in the user's language. Raises :class:`ModelAway` when nobody can be asked, and for a while after."""
        if self._no_wording_until and now < self._no_wording_until:
            raise ModelAway("a model or the translator was away a moment ago")
        try:
            return await self._worded(texts, source, now)
        except ModelAway:
            self._no_wording_until = now + WORDING_PAUSE
            raise

    async def _worded(self, texts: list[str], source: str, now: datetime) -> list[str]:
        """Checked: a local model must agree on the language, and it must not repeat ``source``, the other person's own words."""
        url, language = self.cfg.translator_url, language_name(self.app.config.assistant.language)
        async with httpx.AsyncClient(trust_env=False) as client:
            if not self.cfg.judge_model:
                raise NotJudged("no local model to check the wording")
            model = LocalModel(client, self._ollama(), self.cfg.judge_model)

            async def fits() -> bool:
                if not await self._allowed(now):
                    raise ModelAway("today's questions are used up")
                return await model.in_language("\n".join(texts), language)

            if not await fits():
                if not url:
                    raise NotJudged(f"the wording isn't {language}")
                texts = [await translate(client, self._here(url), text, language) for text in texts]
                if not await fits():
                    raise NotJudged(f"the translation isn't {language}")
        if source and any(copies(text, source) for text in texts):
            raise NotJudged("the wording repeats the source")
        return texts

    async def shared(self, limit: int = 8, *, asked: bool = False) -> list[dict]:
        """What is open and a model may see, with ``asked`` also what ``ON_REQUEST`` allows. Most pressing first: whose duty it is,
        since when, until when, and how far it has come. What the local model found to need nobody isn't open, so it isn't here."""
        if not self.cfg.enabled:
            return []
        now = datetime.now(UTC)
        rows = await self.app.store.fetchall(
            "SELECT * FROM signals WHERE closed_at IS NULL AND (private = 0 AND source NOT IN ('mail', 'browser') OR ? AND source IN ('mail', 'phone', 'meeting', 'document'))"
            " AND (done_when != 'source' OR last_seen >= ?)", (int(asked), _iso(now - timedelta(days=2))))
        today = self._now_local(now).date()
        held = {f"document:{d}" for d in await self.app.documents.held("to_claude")}
        rows = [r for r in rows if r["key"] not in held]
        out = []
        for r in sorted(rows, key=lambda r: (self._worth(r, today), r["since"] or r["first_seen"]), reverse=True)[:limit]:
            steps = await self.app.store.fetchall(
                f"SELECT stage, source, at FROM signal_evidence WHERE key = ? AND (private = 0 OR ? AND source IN ('mail', 'phone', 'meeting', 'document')) AND {COUNTS} ORDER BY at", (r["key"], int(asked)))
            out.append({k: v for k, v in {
                "key": r["key"], "kind": r["kind"], "source": r["source"], "project": r["project"], "person": r["person"] if asked else None, "text": r["text"],
                "who_acts": "the user" if r["owner"] == "me" else "somebody else", "since": (r["since"] or r["first_seen"])[:10],
                "due_at": r["due_at"], "progress": [f"{e['at'][:10]} {e['stage']} ({e['source']})" for e in steps],
                "value": self._worth(r, today), "mark": r["mark"], "unsure": UNSURE_BECAUSE.get(vet.doubt(r)), "time_has_come": not vet.doubt(r) and bool(r["next_check"] and r["next_check"] <= _iso(now)),
            }.items() if v not in (None, "", [])})
        return out

    async def duties(self) -> list[dict]:
        """Everything open, private ones too: for the user's own window, never for a model."""
        rows = await self.app.store.fetchall(
            "SELECT key, kind, source, project, person, text, private, owner, since, first_seen, last_seen, due_at, next_check, postponed_to, done_when, told_at, mark, fields"
            " FROM signals WHERE closed_at IS NULL ORDER BY COALESCE(due_at, next_check, '9999'), first_seen")
        return [{k: v for k, v in dict(r).items() if k not in ("mark", "fields")} | {"private": bool(r["private"]), "unsure": vet.doubt(r)} for r in rows]

    async def close_duty(self, key: str, how: str = "done", *, only_shared: bool = False, asked: bool = False) -> bool:
        """The user says it is done, or not needed any more (``dropped``)."""
        if how not in ("done", "dropped"):
            raise ValueError("how must be done or dropped")
        row = await self.app.store.fetchone("SELECT private, source FROM signals WHERE key = ?", (key,))
        if row is None or (row["private"] and (only_shared or (asked and row["source"] not in ON_REQUEST))):
            return False
        return await ledger.close(self.app, key, how, USER_SAID, datetime.now(UTC), by="user")

    async def reopen_duty(self, key: str, *, now: datetime | None = None) -> bool:
        """The user says it isn't over. Counted when it wasn't the user who closed it: that was a mistake."""
        now, store = now or datetime.now(UTC), self.app.store
        row = await store.fetchone("SELECT proof FROM signals WHERE key = ? AND closed_at IS NOT NULL", (key,))
        if row is None:
            return False
        await store.execute("UPDATE signals SET closed_at = NULL, closed_as = NULL, proof = NULL, next_check = ? WHERE key = ?", (_iso(now + timedelta(days=1)), key))
        await store.execute("UPDATE signal_evidence SET closed = 0 WHERE key = ?", (key,))
        await store.execute("UPDATE signal_closings SET right = 0, right_at = ? WHERE by != 'user' AND id = (SELECT MAX(id) FROM signal_closings WHERE key = ?)", (_iso(now), key))
        if row["proof"] != USER_SAID:
            await self.count("closed_by_mistake", 1, now)
        return True

    async def postpone_duty(self, key: str, days: int, *, now: datetime | None = None) -> date | None:
        """The user wants to hear of it again in so many days. It stays open; its notice goes away."""
        now = now or datetime.now(UTC)
        if not 1 <= days <= 90:
            raise ValueError("days must be between 1 and 90")
        day = self._now_local(now).date() + timedelta(days=days)
        at = _iso(datetime(day.year, day.month, day.day, tzinfo=resolve_tz(self.app.config.assistant.timezone)))
        done = await self.app.store.execute("UPDATE signals SET postponed_to = ?, next_check = ? WHERE key = ? AND closed_at IS NULL", (at, at, key))
        if not done.rowcount:
            return None
        await self.count("postponed", 1, now)
        await self.app.proactivity.settle(key, now)
        return day

    async def about(self, notification_id: str) -> tuple[str, str]:
        """What a notice is about: ``("duty", key)``, ``("link", "<duty>|<event>")``, ``("closing", id)`` or ``("", "")``."""
        row = await self.app.store.fetchone(
            "SELECT s.item_id, d.key FROM proactive_suggestions s LEFT JOIN signals d ON d.key = s.item_id"
            " WHERE s.notification_id = ? AND s.source IN (?,?)", (notification_id, PRIVATE_SOURCE, SHARED_SOURCE))
        if row is None:
            return "", ""
        kind, _, what = row["item_id"].partition(":")
        if kind in ("link", "closing"):
            return kind, what
        return ("duty", row["key"]) if row["key"] else ("", "")

    async def judge_link(self, key: str, ref: str, related: bool, *, now: datetime | None = None) -> bool | None:
        """The user says whether a duty and an event are one matter. A wrong link is undone."""
        return await ledger.judge_link(self.app, key, ref, related, now or datetime.now(UTC))

    async def judge_closing(self, number: int, right: bool, *, now: datetime | None = None) -> bool:
        """The user says whether something was rightly closed. If not, it is open again."""
        now, store = now or datetime.now(UTC), self.app.store
        row = await store.fetchone("SELECT c.*, s.closed_at FROM signal_closings c JOIN signals s ON s.key = c.key WHERE c.id = ? AND c.by != 'user'", (number,))
        if row is None:
            return False
        await store.execute("UPDATE signal_closings SET right = ?, right_at = ? WHERE id = ?", (int(right), _iso(now), number))
        if not right and row["closed_at"] == row["at"]:  # not when it was closed once more since
            await self.reopen_duty(row["key"], now=now)
        if right and row["ref"]:
            await store.execute("UPDATE signal_evidence SET related = 1, related_at = ? WHERE key = ? AND ref = ? AND related IS NULL", (_iso(now), row["key"], row["ref"]))
        await self.app.proactivity.settle(f"closing:{number}", now)
        return True

    async def closings(self, days: int = 30) -> list[dict]:
        """What was closed without the user, newest first, with the words that proved it. Private ones too: for the user's
        own window, never for a model."""
        rows = await self.app.store.fetchall(
            "SELECT c.id, c.key, c.at, c.how, c.by, c.shown_at, c.proof, c.right, c.withdrawn, s.kind, s.source, s.project, s.person, s.text AS duty, s.quote, s.since, s.due_at,"
            " s.closed_at IS NULL AS open_again, v.source AS event_source, v.text AS event, e.score, e.stage, MAX(s.private, COALESCE(v.private, 0)) AS private"
            " FROM signal_closings c JOIN signals s ON s.key = c.key LEFT JOIN signal_events v ON v.ref = c.ref"
            " LEFT JOIN signal_evidence e ON e.key = c.key AND e.ref = c.ref WHERE c.by != 'user' AND c.at >= ? ORDER BY c.at DESC, c.id DESC",
            (_iso(datetime.now(UTC) - timedelta(days=days)),))
        return [dict(r) | {"open_again": bool(r["open_again"]), "private": bool(r["private"]), "right": None if r["right"] is None else bool(r["right"])} for r in rows]

    async def links(self, days: int = 30) -> list[dict]:
        """Pairs that were decided on, newest first, private ones too: for the user's own window, never for a model."""
        rows = await self.app.store.fetchall(
            "SELECT e.key, e.ref, s.text AS duty, e.line AS event, e.source, e.at, e.stage, e.linked, e.how, e.score, e.closed, e.related,"
            " e.judged_at, MAX(e.private, s.private) AS private FROM signal_evidence e JOIN signals s ON s.key = e.key"
            " WHERE COALESCE(e.judged_at, e.at) >= ? ORDER BY COALESCE(e.judged_at, e.at) DESC", (_iso(datetime.now(UTC) - timedelta(days=days)),))
        return [dict(r) | {k: bool(r[k]) for k in ("linked", "closed", "private")} | {"related": None if r["related"] is None else bool(r["related"])} for r in rows]

    async def note_lines(self, now: datetime) -> dict[str, dict]:
        """Lines of shareable notes that wait to be sorted by the check-in."""
        return await Ledger(self.app, None, None, now).candidates() if self.cfg.enabled else {}

    @staticmethod
    def worth_sorting(lines: dict[str, dict], now: datetime) -> bool:
        """Whether they are worth a request of their own: enough of them, or one that waits since yesterday."""
        return len(lines) >= SORT_ALONE or any(n.get("since", "") < _iso(now - timedelta(days=1)) for n in lines.values())

    async def sort_notes(self, shown: dict[str, dict], answers: Any, now: datetime) -> None:
        """``answers``: what the check-in's model said about the lines; anything but a list means it said nothing."""
        book = Ledger(self.app, None, None, now)
        await (book.keep(shown, answers) if isinstance(answers, list) else book.not_sorted(shown))

    async def unproven(self, claims: list[tuple[str, str]]) -> str:
        """The first claim its passage doesn't prove, by the local model's word; "" when all hold or none is set up."""
        if not self.cfg.judge_model:
            return ""
        now = datetime.now(UTC)
        async with httpx.AsyncClient(trust_env=False) as client:
            for claim, passage in claims:
                if not await self._allowed(now):
                    raise NotJudged("today's questions are used up")
                if not await LocalModel(client, self._ollama(), self.cfg.judge_model).proven(passage, claim):
                    return claim
        return ""

    # ------------------------------------------------------------------ measuring
    async def count(self, name: str, n: int = 1, now: datetime | None = None) -> None:
        if n:
            await self.app.store.execute(
                "INSERT INTO signal_counts(day, name, n) VALUES(?,?,?) ON CONFLICT(day, name) DO UPDATE SET n = n + excluded.n",
                (self._now_local(now or datetime.now(UTC)).date().isoformat(), name, n))

    async def sample(self) -> None:
        """What Sentient and the local model server use right now."""
        mine, models = await asyncio.to_thread(_processes)
        vram = None
        try:
            async with httpx.AsyncClient(trust_env=False, timeout=5) as client:
                loaded = (await client.get(f"{self._ollama()}/api/ps")).json()
                vram = sum(m.get("size_vram") or 0 for m in loaded.get("models") or []) / 2**20
        except (httpx.HTTPError, Unavailable, ValueError):
            pass
        await self.app.store.execute(
            "INSERT OR REPLACE INTO resource_samples VALUES(?,?,?,?,?,?)", (_iso(datetime.now(UTC)), *mine, *models, vram))

    async def report(self, days: int = 7) -> dict:
        """The numbers of the last days. Read from what is stored: no model, no source is asked."""
        now, store = datetime.now(UTC), self.app.store
        first = self._now_local(now).date() - timedelta(days=days - 1)
        since = _iso(self._now_local(now).replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=days - 1))
        counts = {r["name"]: r["n"] for r in await store.fetchall(
            "SELECT name, SUM(n) AS n FROM signal_counts WHERE day >= ? GROUP BY name ORDER BY name", (first.isoformat(),))}
        suggestions = await store.fetchall(
            "SELECT source, status, reason, COUNT(*) AS n FROM proactive_suggestions WHERE created_at >= ?"
            " GROUP BY source, status, reason", (since,))
        made: dict[str, int] = defaultdict(int)
        dropped: dict[str, int] = defaultdict(int)
        for r in suggestions:
            if r["status"] == "dropped":
                dropped[r["reason"] or "-"] += r["n"]
            else:
                made[{PRIVATE_SOURCE: "rules", SHARED_SOURCE: "rules", "heartbeat": "check_in"}.get(r["source"], r["source"])] += r["n"]
        feedback = {r["value"]: r["n"] for r in await store.fetchall(
            "SELECT value, COUNT(*) AS n FROM proactive_feedback WHERE created_at >= ? GROUP BY value", (since,))}
        unanswered = await store.fetchone(
            "SELECT COUNT(*) AS n FROM proactive_suggestions s WHERE created_at >= ? AND status NOT IN ('dropped', 'replaced')"
            " AND NOT EXISTS (SELECT 1 FROM proactive_feedback f WHERE f.suggestion_id = s.id)", (since,))
        missed = await store.fetchall(f"SELECT kind, source, due_at, missed FROM signals WHERE missed IS NOT NULL AND due_at >= ? AND {IN_TIME}", (first.isoformat(),))
        samples = await store.fetchall("SELECT * FROM resource_samples WHERE at >= ? ORDER BY at", (since,))
        limits = self.app.config.models.limits
        return {
            "since": first.isoformat(),
            "events": {k.split(":", 1)[1]: n for k, n in counts.items() if k.startswith("event:")},
            "unread_sources": {k.split(":", 1)[1]: n for k, n in counts.items() if k.startswith("unread:")},
            "pages_compared": counts.get("pages", 0),
            "judged_locally": {k: counts.get(k, 0) for k in (
                "judged", "needs_user", "waits_for_others", "needs_nobody", "notes_read", "note_lines_kept", "note_lines_dropped", "note_lines_not_sorted", "not_judged", "model_away", "not_worded")},
            "asked_for": {k.split(":", 1)[1]: n for k, n in counts.items() if k.startswith("asked:")},
            "waiting": await self._waiting(now), "queues": await self.queues(now), "delays": await self._delays(since),
            "withdrawn": {k.split(":", 1)[1]: n for k, n in counts.items() if k.startswith("withdrawn:")},
            "quality": await unsaid.quality(self, since), "coverage": await self.coverage(), "names_to_check": await self._names_to_check(),
            "typed_to_assistants": await self._talk_numbers(since), "decisions": {k.split(":", 1)[1]: n for k, n in counts.items() if k.startswith("decision:")},
            "files": {"read": counts.get("files_read", 0), "known_already": counts.get("files_known", 0), "seconds": round(counts.get("ms:files", 0) / 1000, 1),
                      "skipped": {k.split(":", 1)[1]: n for k, n in counts.items() if k.startswith("files_skipped:")}, "mails_not_fetched": counts.get("files_unfetched", 0)},
            "meetings": {"prepared": counts.get("prepared", 0), "nothing_known": counts.get("nothing_to_prepare", 0),
                         "minutes_until_seen": round(counts["calendar_minutes"] / counts["calendar_changes"]) if counts.get("calendar_changes") else None},
            "said_again": counts.get("said_again", 0), "tokens_per_call": await self._call_sizes(since),
            "links": await self._link_numbers(since), "closings": await self._closing_numbers(since), "storage": await self._storage(),
            "duties": await self._duty_numbers(counts, now),
            "learned": {k.split(":", 1)[1]: n for k, n in counts.items() if k.startswith("learned:")},
            "relations": {k.split(":", 1)[1]: n for k, n in counts.items() if k.startswith("relation:")},
            "ms_per_look": {k[3:]: round(n / max(1, counts.get(f"runs:{k[3:]}", 0))) for k, n in counts.items()
                            if k.startswith("ms:") and k not in ("ms:local_model", "ms:away")},
            "local_model_seconds": round(counts.get("ms:local_model", 0) / 1000),
            "while_away": {"minutes": round(counts.get("ms:away", 0) / 60_000, 1), "questions": counts.get("judged_away", 0), "minutes_today": round(await self._used("ms:away", now) / 60_000, 1),
                           "minutes_per_day": self.cfg.away_minutes_per_day, "desktop_answers": bool(self._idle and self._idle.known), "away_now": bool(self._idle and self._idle.away)},
            "check_ins": {k.split(":", 1)[1]: n for k, n in counts.items() if k.startswith("check:")},
            "open_signals": (await store.fetchone("SELECT COUNT(*) AS n FROM signals WHERE closed_at IS NULL"))["n"],
            # only an answer says whether one was any good
            "suggestions": dict(made), "dropped": dict(dropped), "feedback": feedback, "unanswered": unanswered["n"],
            "pressed_on_phone": {k.split(":", 1)[1]: n for k, n in counts.items() if k.startswith("pressed:")},
            "missed": [dict(r) for r in missed],
            "models": await asyncio.to_thread(CallLimits(limits).usage, first.isoformat()) if limits.enabled else [],
            "resources": _use(samples),
        }

    async def _talk_numbers(self, since: str) -> dict[str, dict]:
        """What became of the messages typed since then. ``seen`` is sifted, waiting and judged together; picked, sent and
        remembered are parts of judged."""
        out: dict[str, dict] = {}
        for r in await self.app.store.fetchall(
                "SELECT source, COUNT(DISTINCT session) AS sessions, COUNT(*) AS seen, SUM(sifted = '' AND judged_at IS NULL) AS waiting,"
                " COUNT(judged_at) AS judged, COUNT(picked_at) AS picked, COUNT(sent_at) AS sent, COUNT(kept_at) AS remembered"
                " FROM talk_messages WHERE at >= ? GROUP BY source", (since,)):
            sifted = {s["sifted"]: s["n"] for s in await self.app.store.fetchall(
                "SELECT sifted, COUNT(*) AS n FROM talk_messages WHERE at >= ? AND source = ? AND sifted != '' GROUP BY 1", (since, r["source"]))}
            out[r["source"]] = {k: v for k, v in dict(r).items() if k != "source"} | {"sifted": sifted}
        return out

    async def _call_sizes(self, since: str) -> dict[str, dict]:
        """Input tokens of the calls to paid models: how many calls, the usual and the largest one."""
        return {r["model"]: {"calls": r["n"], "usual": round(r["usual"] or 0), "largest": r["largest"]} for r in await self.app.store.fetchall(
            "SELECT model, COUNT(*) AS n, AVG(prompt_tokens) AS usual, MAX(prompt_tokens) AS largest FROM usage WHERE created_at >= ? AND model NOT LIKE 'ollama/%' GROUP BY model", (since,))}

    async def _names_to_check(self) -> list[str]:
        """Folders that may belong to another project: until the settings say so, they count as projects of their own."""
        if not self.app.config.worklog.enabled:
            return []
        try:
            found = await asyncio.to_thread(self.app.worklog.projects().look_alikes)
        except (Unavailable, OSError):
            return []
        return [f"{folder}: part of {project}?" for folder, project in found]

    async def _duty_numbers(self, counts: dict[str, int], now: datetime) -> dict:
        rows = await self.app.store.fetchall("SELECT owner, due_at, last_seen FROM signals WHERE closed_at IS NULL")
        today, stale = self._now_local(now).date().isoformat(), _iso(now - timedelta(days=2))
        return {
            "open_mine": sum(r["owner"] == "me" for r in rows), "open_theirs": sum(r["owner"] == "them" for r in rows),
            "overdue": sum(bool(r["due_at"]) and r["due_at"] < today for r in rows),
            "not_seen_lately": sum(r["last_seen"] < stale for r in rows),  # still open: nothing proves they are over
            "closed": {k.split(":", 1)[1]: n for k, n in counts.items() if k.startswith("closed:")},
            "closed_by_mistake": counts.get("closed_by_mistake", 0), "postponed": counts.get("postponed", 0),
        }

    async def _waiting(self, now: datetime) -> dict[str, dict]:
        """What isn't done yet, by kind of work: how many, how long the oldest has waited, and how many keep failing."""
        out = {}
        for name, table, since, where, stuck in (
                ("", "signal_waiting", "since", "1", f"tries >= {ledger.TRIES}"),
                ("links:", "signal_events", "first_seen", "checked_at IS NULL", "0"),
                ("late duties", "signals", "first_seen", f"closed_at IS NULL AND matched_at IS NULL AND {ledger.CAN_BE_LINKED}", "0"),
                ("memory", "signal_verdicts", "at", ledger.WAITS_TO_COMPARE, "0"),
                ("check-in", "signal_verdicts", "at", ledger.WAITS_FOR_CHECK_IN, "0")):
            group = "source" if name.endswith(":") or not name else "''"
            for r in await self.app.store.fetchall(
                    f"SELECT {group} AS source, COUNT(*) AS n, MIN({since}) AS oldest, SUM({stuck}) AS stuck FROM {table} WHERE {where} GROUP BY 1"):
                if r["n"]:
                    out[name + r["source"]] = {"count": r["n"], "oldest_hours": _hours(now - datetime.fromisoformat(r["oldest"])), "failing": r["stuck"]}
        return out

    async def queues(self, now: datetime) -> dict[str, dict]:
        """What waits for the local model, by kind of work: how much, the oldest, how long one takes, and in how many days it is
        done at the pace of the last days, with and without the extra minutes. What comes in meanwhile isn't in it."""
        store, first = self.app.store, self._now_local(now).date() - timedelta(days=QUEUE_DAYS - 1)
        since = _iso(now - timedelta(days=QUEUE_DAYS))
        counts = {r["name"]: r["n"] for r in await store.fetchall("SELECT name, SUM(n) AS n FROM signal_counts WHERE day >= ? GROUP BY name", (first.isoformat(),))}
        waits = {r["lane"]: (r["n"], r["oldest"]) for r in await store.fetchall(
            f"SELECT CASE WHEN item IS NULL THEN source WHEN {ledger.FROM_TALKS} THEN 'talks' ELSE 'notes' END AS lane, COUNT(*) AS n, MIN(written) AS oldest"
            " FROM signal_waiting GROUP BY 1 UNION ALL SELECT 'links', COUNT(*), MIN(first_seen) FROM signal_events WHERE checked_at IS NULL"
            f" UNION ALL SELECT 'memory', COUNT(*), MIN(at) FROM signal_verdicts WHERE {ledger.WAITS_TO_COMPARE}") if r["n"]}
        if (notes := await self.app.meeting_texts.parts_to_read(self._now_local(now).date()))[0]:
            waits["meetings"] = notes
        if (papers := await self.app.documents.to_read_closely())[0]:
            waits["documents"] = papers
        done = {name[5:]: n for name, n in counts.items() if name.startswith("read:")} | {r["lane"]: r["n"] for r in await store.fetchall(
            "SELECT 'notes' AS lane, COUNT(*) AS n FROM signal_verdicts WHERE key LIKE 'line:%' AND waited_s IS NOT NULL AND at >= ?"
            " UNION ALL SELECT 'talks', COUNT(*) FROM talk_messages WHERE judged_at >= ?"
            " UNION ALL SELECT 'links', COUNT(*) FROM signal_events WHERE checked_at >= ?"
            " UNION ALL SELECT 'memory', COUNT(*) FROM signal_verdicts WHERE key LIKE 'compare:%' AND said != 'null' AND at >= ?", (since,) * 4)}
        asked = {lane: counts.get(f"asked:{lane}", 0) for lane in SHARES}
        each = (counts.get("ms:local_model", 0) + counts.get("ms:away", 0)) / 1000 / sum(asked.values()) if sum(asked.values()) else None
        need = {lane: n * (asked[lane] / done[lane] if asked.get(lane) and done.get(lane) else 1) for lane, (n, _) in waits.items() if lane in SHARES}
        daily = self.cfg.judgements_per_day - self.cfg.judgements_per_day // KEPT_FREE
        slow, fast = _days_left(need, daily), _days_left(need, daily + (60 * self.cfg.away_minutes_per_day / each if each else 0))
        return {lane: {"waiting": n, "oldest": oldest[:10], "questions": round(need.get(lane, n)), "seconds_each": round(each) if each else None,
                       "days_left": fast.get(lane), "days_left_without_extra": slow.get(lane)} for lane, (n, oldest) in sorted(waits.items())}

    async def _delays(self, since: str) -> dict[str, dict]:
        """How long things waited until they were done, by kind of work."""
        out = {}
        for sql in (
                "SELECT source, waited_s AS s FROM signal_verdicts WHERE waited_s IS NOT NULL AND at >= ?",
                "SELECT 'links:' || source AS source, (julianday(checked_at) - julianday(first_seen)) * 86400 AS s FROM signal_events WHERE checked_at >= ?",
                "SELECT 'check-in' AS source, (julianday(at) - julianday(json_extract(said, '$.since'))) * 86400 AS s FROM signal_verdicts"
                " WHERE key LIKE 'line:%' AND json_extract(said, '$.since') IS NOT NULL AND json_extract(said, '$.state') != 'candidate' AND at >= ?"):
            for r in await self.app.store.fetchall(
                    f"SELECT source, COUNT(*) AS n, AVG(s) AS mean, MAX(s) AS longest FROM ({sql}) GROUP BY source", (since,)):
                out[r["source"]] = {"done": r["n"], "mean_hours": round(r["mean"] / 3600, 1), "longest_hours": round(r["longest"] / 3600, 1)}
        return out

    async def _closing_numbers(self, since: str) -> dict[str, dict]:
        """How often something was closed wrongly, by who closed it. Only the user's answers count: ``wrong_share`` is
        None without any. ``by_models`` sums up what a local model decided."""
        out: dict[str, dict] = {}
        for r in await self.app.store.fetchall(
                "SELECT by, COUNT(*) AS closed, SUM(right = 1) AS right, SUM(right = 0) AS wrong, SUM(right IS NULL AND withdrawn IS NOT NULL) AS withdrawn FROM signal_closings WHERE at >= ? GROUP BY by", (since,)):
            for name in [r["by"], *(["by_models"] if f"'{r['by']}'" in MODEL_CLOSED else [])]:
                n = out.setdefault(name, {"closed": 0, "right": 0, "wrong": 0, "withdrawn": 0})
                for k in n:
                    n[k] += r[k] or 0
        out.pop("user", None) if not out.get("user", {}).get("closed") else None
        for name, n in out.items():
            answered = n["right"] + n["wrong"]
            if name != "user":
                n |= {"unanswered": n["closed"] - answered - n["withdrawn"], "wrong_share": round(n["wrong"] / answered, 2) if answered else None}
        return out

    async def _storage(self) -> dict:
        """What Sentient keeps on the disk. ``not_processed``: what still waits; ``kept``: texts and vectors by table, in KB."""
        store = self.app.store
        path = Path((await store.fetchone("SELECT file FROM pragma_database_list WHERE name = 'main'"))["file"] or "-")
        kept = {}
        for name, table, text, vector in (
                ("events", "signal_events", "text", "vector"), ("duties", "signals", "text || quote || COALESCE(proof, '')", "vector"),
                ("links", "signal_evidence", "line", "NULL"), ("read", "signal_verdicts", "said", "NULL"),
                ("folders", "folder_chunks", "text", None), ("memories", "facts", "content", None)):
            if "vector" not in await store.columns(table) and vector == "vector":
                continue
            r = await store.fetchone(f"SELECT COUNT(*) AS n, SUM(LENGTH(CAST({text} AS BLOB))) AS text, SUM(LENGTH({vector or 'NULL'})) AS vectors FROM {table}")
            kept[name] = {"rows": r["n"], "text_kb": _kb(r["text"]), "vectors_kb": _kb(r["vectors"])}
        try:  # searchable vectors live in tables of their own; not every SQLite can say how big a table is
            sizes = {r["name"]: r["size"] for r in await store.fetchall("SELECT name, pgsize AS size FROM dbstat WHERE aggregate = 1")}
        except Exception:
            sizes = {}
        for name, prefix in (("folders", "folder_vec"), ("memories", "facts_vec")):
            kept[name]["vectors_kb"] = _kb(sum(size for table, size in sizes.items() if table.startswith(prefix))) if sizes else None
        lines = await store.fetchone("SELECT COUNT(*) AS n, SUM(LENGTH(CAST(COALESCE(item, '') AS BLOB))) AS text FROM signal_waiting")
        events = await store.fetchone("SELECT COUNT(*) AS n, SUM(LENGTH(CAST(text AS BLOB)) + LENGTH(COALESCE(vector, ''))) AS text FROM signal_events WHERE checked_at IS NULL")
        check = await store.fetchone(f"SELECT COUNT(*) AS n, SUM(LENGTH(CAST(said AS BLOB))) AS text FROM signal_verdicts WHERE {ledger.WAITS_FOR_CHECK_IN}")
        files = await asyncio.to_thread(_files, path.parent, path.name)
        return {
            "not_processed": {k: {"rows": r["n"], "kb": _kb(r["text"])} for k, r in (("to_read", lines), ("to_link", events), ("for_check_in", check))},
            "kept": kept, "largest_tables_kb": {k: _kb(v) for k, v in sorted(sizes.items(), key=lambda t: t[1], reverse=True)[:8]},
            "files_mb": files,
        }

    async def _link_numbers(self, since: str) -> dict[str, dict]:
        """How often a link was right, by how it was found. Only the user's answers count; without any there is no share."""
        out = {}
        for r in await self.app.store.fetchall(
                "SELECT how, SUM(linked) AS linked, SUM(linked AND closed) AS closed, SUM(linked AND related = 1) AS confirmed, SUM(linked AND related = 0) AS wrong,"
                " SUM(NOT linked) AS rejected, SUM(NOT linked AND related = 0) AS rightly_rejected, SUM(NOT linked AND related = 1) AS missed"
                " FROM signal_evidence WHERE judged_at >= ? GROUP BY how", (since,)):
            n = {k: r[k] or 0 for k in ("linked", "closed", "confirmed", "wrong", "rejected", "rightly_rejected", "missed")}
            answered = n["confirmed"] + n["wrong"]
            out[r["how"]] = n | {"right_share": round(n["confirmed"] / answered, 2) if answered else None}
        return out


def _processes(proc: Path = Path("/proc")) -> tuple[tuple[float, float], tuple[float | None, float | None]]:
    """``(cpu seconds, resident MB)`` of this process, and of the local Ollama server with its model runners, whatever those
    are called. The time of runners that have ended is in the server's own count of its children."""
    tick, page = os.sysconf("SC_CLK_TCK"), os.sysconf("SC_PAGE_SIZE")

    def one(fields: list[str], ended: bool = False) -> tuple[float, float]:
        return sum(map(int, fields[11:15 if ended else 13])) / tick, int(fields[21]) * page / 2**20

    found: dict[str, tuple[str, list[str]]] = {}
    for folder in proc.glob("[0-9]*"):
        with contextlib.suppress(OSError):  # it ended while we looked
            name, rest = (folder / "stat").read_text().split("(", 1)[1].rsplit(")", 1)
            found[folder.name] = (name, rest.split())
    servers = {pid for pid, (name, _) in found.items() if name.startswith("ollama")}
    used = [one(fields, ended=pid in servers) for pid, (_, fields) in found.items() if pid in servers or fields[1] in servers]
    own = one((proc / "self/stat").read_text().rsplit(")", 1)[1].split())
    return own, (sum(u[0] for u in used), sum(u[1] for u in used)) if used else (None, None)


def _days_left(need: dict[str, float], daily: float) -> dict[str, float]:
    """When each kind of work is done, while those with work left share the day's questions as ``SHARES`` says."""
    left, day, out = {k: n for k, n in need.items() if n > 0}, 0.0, {}
    while left and daily > 0:
        pace = {k: daily * SHARES[k] / sum(SHARES[o] for o in left) for k in left}
        step = min(left[k] / pace[k] for k in left)
        day += step
        left = {k: n - step * pace[k] for k, n in left.items()}
        for k in [k for k, n in left.items() if n < 1e-6]:
            out[k] = round(day, 1)
            del left[k]
    return out


def _use(samples: list[Any]) -> dict:
    """Averages. CPU is the share of one core over the time measured; a restart starts the counter again."""
    if not samples:
        return {}

    def cpu(key: str) -> float | None:
        used = seconds = 0.0
        for a, b in pairwise(samples):
            if a[key] is not None and b[key] is not None and b[key] >= a[key]:
                took = (datetime.fromisoformat(b["at"]) - datetime.fromisoformat(a["at"])).total_seconds()
                if b[key] - a[key] > took * (os.cpu_count() or 1) + 1:  # more than the computer has: counted in another way before
                    continue
                used, seconds = used + b[key] - a[key], seconds + took
        return round(100 * used / seconds, 2) if seconds else None

    def mb(key: str, how: Callable) -> int | None:
        values = [s[key] for s in samples if s[key] is not None]
        return round(how(values)) if values else None

    def mean(values: list[float]) -> float:
        return sum(values) / len(values)

    return {"samples": len(samples), "cpu_percent_of_one_core": cpu("cpu_seconds"), "memory_mb": mb("memory_mb", mean),
            "memory_mb_highest": mb("memory_mb", max), "local_models_cpu_percent": cpu("model_cpu_seconds"),
            "local_models_memory_mb": mb("model_memory_mb", mean), "local_models_gpu_mb_highest": mb("gpu_memory_mb", max)}


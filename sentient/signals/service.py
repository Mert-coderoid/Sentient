"""Signals: what mail, journals, tasks, coding sessions, repositories, GitHub and the browser say about the user's duties,
and the numbers that show how well proactivity works. Only models on this computer are used here: to search by meaning,
to read what a conversation or note leaves open, and to translate.

A look has four steps: read the sources, let the local model read what is new (``ledger``), close what is proven to be
over, and tell the user at most one thing whose time has come. Hearing about something and it being over are two
things: an answer to a notice only quiets the notice.

A signal is private when it comes from mail or the browser, or is about a project the user keeps from models. It is
told on this computer and the phone, but never enters a prompt of a model elsewhere. The others also go to the timed
check-in (``shared``)."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
from collections import defaultdict
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from itertools import pairwise
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

from sentient.llm.limits import CallLimits
from sentient.services import Service
from sentient.signals import ledger, readers
from sentient.signals.judge import LocalModel, NotJudged, copies, translate
from sentient.signals.ledger import Ledger, OutOfTurns
from sentient.signals.readers import Event, Found, Mailbox, Signal
from sentient.signals.texts import language_name, say
from sentient.tools.builtin.time_tool import resolve_tz
from sentient.worklog.readers import Projects, Unavailable, clean

log = logging.getLogger(__name__)

PRIVATE_SOURCE = "local"    # suggestions of private signals: never listed to a model
SHARED_SOURCE = "signals"
LEARNED = 0.04              # for each answer the user gave to this kind, up or down
CERTAIN = 0.85              # told at once; below this a shared one waits for the check-in
SAMPLE_EVERY_S = 600
KEEP_DAYS = 90
JUDGED_PER_LOOK = 4         # 5 to 90 s each without a graphics card
TELL_AGAIN_DAYS = 7
TOLD_AT_MOST = 3
WORDING_TRIES = 3
READING_TRIES = 3
SPOKEN_LATELY = timedelta(days=2)  # one notice about a conversation is enough for so long
KEPT_FREE = 6               # one in so many of the day's questions is kept for checking words and evidence
# what the local model found in people's words, as opposed to what a source states by itself
FOUND_KINDS = ("waiting_on_you", "promised", "waiting_on_them", "promised_to_you", "agent_waiting", "todo", "research", "conflict")
PAGE_MATCHES = 12           # one local search by meaning each


def _matter(key: str) -> str:
    """What a key is about: the conversation, for each of the duties in it."""
    return ":".join(key.split(":")[:2])


def _iso(value: datetime) -> str:
    return value.astimezone(UTC).isoformat()


class SignalService(Service):
    name = "signals"
    model_kind = "background"

    def __init__(self, app: Any):
        super().__init__(app)
        self._unsaid: dict[tuple[str, str], int] = {}
        self._unread: dict[tuple[str, str], int] = {}
        self._mailbox: Mailbox | None = None
        self._looking = asyncio.Lock()

    @property
    def cfg(self) -> Any:
        return self.app.config.signals

    async def start(self) -> None:
        from sentient.signals.tools import DutiesPlugin

        await self._upgrade()
        if self.app.registry.plugin(DutiesPlugin.id) is None:
            self.app.registry.register(DutiesPlugin())
        self.app.registry.set_hidden(DutiesPlugin.id, not self.cfg.enabled)
        if self.app.enable_background:
            self.run_every(self.cfg.interval_minutes * 60, self._look_if_on, name="look", initial_delay=45)
            self.run_every(SAMPLE_EVERY_S, self.sample, name="resources", initial_delay=20)

    async def _upgrade(self) -> None:
        """Bring the tables of an earlier version up to date. What was only derived is read again."""
        store = self.app.store
        columns = await store.columns("signals")
        if "owner" in columns:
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

    def _now_local(self, now: datetime) -> datetime:
        return now.astimezone(resolve_tz(self.app.config.assistant.timezone))

    # ------------------------------------------------------------------ noticing
    async def look(self, now: datetime | None = None) -> dict:
        """Read every source once, understand what is new, and tell the user the most useful thing whose time has come."""
        async with self._looking:
            now = now or datetime.now(UTC)
            try:
                found, failed = await self._read(now)
            except Unavailable as exc:  # without the list of secrets nothing may be shown, so nothing is read
                log.warning("signals were not read: %s", exc)
                await self.count("unread:secrets", 1, now)
                return {"found": 0, "unavailable": {"secrets": str(exc)}, "told": None}
            await self._store(found.signals, now)
            for key, (how, proof) in found.over.items():
                await ledger.close(self.app, key, how, proof, now)
            await self._understand(found, now)
            await self._upkeep(now)
            told = await self.tell_next(now) if self.app.config.proactivity.enabled else None
            return {"found": len(found.signals) + len(found.conversations) + len(found.notes), "unavailable": failed, "told": told}

    async def _read(self, now: datetime) -> tuple[Found, dict[str, str]]:
        cfg, work = self.cfg, self.app.config.worklog
        projects = self.app.worklog.projects()
        assistant = self.app.config.assistant
        today, me = self._now_local(now).date(), assistant.user_name or "the user"

        def tell(kind: str, **fields: Any) -> str:
            return say(assistant.language, kind, **fields)

        jobs: dict[str, tuple[Callable, tuple]] = {
            "journal": (readers.journals, (projects, today, cfg.due_days)),
            "git": (readers.repositories, (projects, tell, now)),
        }
        if cfg.mail_account:
            if self._mailbox is None or (self._mailbox.config, self._mailbox.account) != (cfg.mail_config, cfg.mail_account):
                self._mailbox = Mailbox(cfg.mail_config, cfg.mail_account)
            jobs["mail"] = (readers.mail, (self._client(), self._mailbox, self.app.config.proactivity.followups.max_age_days, me))
        if work.claude_code_dir:
            jobs["claude_code"] = (readers.coding, (projects, work.claude_code_dir, work.herdr, now, me, await self._open_keys("claude_code")))
        if work.joplin_db:
            jobs["joplin"] = (readers.joplin, (projects, work.joplin_db, work.joplin_notebooks, today, cfg.due_days))
        if work.odoo_database:
            jobs["odoo"] = (readers.odoo_due, (projects, work.odoo_database, work.odoo_projects, tell, now, today, cfg.due_days))
        if cfg.github:
            jobs["github"] = (readers.github, (projects, tell, await self._open_keys("github")))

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
        if cfg.browser_histories:
            found.signals += await self._pages(projects, tell, now)
        return found, failed

    async def _open_keys(self, source: str) -> set[str]:
        return {r["key"] for r in await self.app.store.fetchall("SELECT key FROM signals WHERE source = ? AND closed_at IS NULL", (source,))}

    async def _timed(self, what: str, ms: int, now: datetime) -> None:
        await self.count(f"ms:{what}", ms, now)
        await self.count(f"runs:{what}", 1, now)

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
        used = await self.app.store.fetchone(
            "SELECT n FROM signal_counts WHERE day = ? AND name = 'judged'", (self._now_local(now).date().isoformat(),))
        if (used["n"] if used else 0) >= (most - most // KEPT_FREE if reading else most):
            return False
        await self.count("judged", 1, now)
        return True

    async def _understand(self, found: Found, now: datetime) -> None:
        """Let the local model read what is new: conversations first, then what belongs to open duties, then notes."""
        if not self.cfg.judge_model:
            return
        left, start = JUDGED_PER_LOOK, time.monotonic()

        async def allow() -> bool:
            nonlocal left
            if left <= 0 or not await self._allowed(now, reading=True):
                return False
            left -= 1
            return True

        async with httpx.AsyncClient(trust_env=False) as client:
            try:
                book = Ledger(self.app, LocalModel(client, self._ollama(), self.cfg.judge_model), allow, now)
            except Unavailable as exc:
                log.warning("nothing was read by the local model: %s", exc)
                return
            await book.settle_conflicts()
            fresh = [c for c in found.conversations if self._unread.get((c.key, c.mark), 0) < READING_TRIES and not await book.seen(c.key, c.mark)]

            async def read(c: Any) -> None:
                try:
                    await book.conversation(c)
                except NotJudged:
                    self._unread[c.key, c.mark] = self._unread.get((c.key, c.mark), 0) + 1
                    raise

            jobs: list[Callable] = [lambda c=c: read(c) for c in sorted(fresh, key=lambda c: c.messages[-1].at, reverse=True)]
            written = [Event(f"line:{line.key(n.project)}", n.source, n.project, n.private, _iso(min(now, book.end_of(line.said))), line.text)
                       for n in found.notes for line in n.lines if (book.today - line.said).days <= readers.NEW_DAYS]
            jobs.append(lambda: book.link(found.events + written))
            jobs.append(book.compare)
            # today's entries before older lines that only name a close day
            jobs += [lambda n=n: book.notes(n) for n in sorted(found.notes, key=lambda n: max(line.said for line in n.lines), reverse=True)]
            for job in jobs:
                try:
                    await job()
                except OutOfTurns:
                    break
                except (NotJudged, httpx.HTTPError) as exc:
                    log.warning("the local model gave no usable answer: %s", exc)
                    await self.count("not_judged", 1, now)
        if left < JUDGED_PER_LOOK:
            await self.count("ms:local_model", round(1000 * (time.monotonic() - start)), now)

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

    def _client(self) -> Callable[[str], str]:
        """Which client a text names: "" when none."""
        names = [re.escape(c.strip()) for c in self.cfg.clients if c.strip()]
        pattern = re.compile("|".join(names), re.IGNORECASE) if names else None
        return lambda text: re.sub(r"[\W_]", "", m[0].lower()) if pattern and (m := pattern.search(text or "")) else ""

    async def _store(self, found: list[Signal], now: datetime) -> None:
        """What a source states by itself. One the user or its source closed opens again only when something new happened."""
        store, stamp = self.app.store, _iso(now)
        before = {r["key"]: r["mark"] for r in await store.fetchall("SELECT key, mark FROM signals")}
        for s in found:
            if before.get(s.key) != s.mark:
                await self.count(f"event:{s.source}", 1, now)
            await store.execute(
                "INSERT INTO signals(key, kind, source, project, text, private, value, mark, due_at, first_seen, last_seen, next_check, done_when, fields)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,'source',?) ON CONFLICT(key) DO UPDATE SET kind = excluded.kind, source = excluded.source,"
                " project = excluded.project, text = excluded.text, private = excluded.private, value = excluded.value, due_at = excluded.due_at,"
                " last_seen = excluded.last_seen, fields = excluded.fields,"
                " next_check = CASE WHEN mark = excluded.mark THEN next_check ELSE excluded.next_check END,"
                " closed_at = CASE WHEN mark = excluded.mark THEN closed_at END, closed_as = CASE WHEN mark = excluded.mark THEN closed_as END,"
                " proof = CASE WHEN mark = excluded.mark THEN proof END, mark = excluded.mark",
                (s.key, s.kind, s.source, s.project, s.text, int(s.private), s.value, s.mark, s.due_at, stamp, stamp, stamp,
                 json.dumps(s.fields, ensure_ascii=False)))

    async def _upkeep(self, now: datetime) -> None:
        store, today, old_day = self.app.store, self._now_local(now).date().isoformat(), _iso(now - timedelta(days=KEEP_DAYS))
        await store.execute("UPDATE signals SET missed = 'The day passed and nothing was said' WHERE due_at < ? AND told_at IS NULL"
                            " AND missed IS NULL AND closed_at IS NULL AND owner = 'me'", (today,))
        # a page the user read yesterday is no news; everything else waits for proof
        await store.execute("DELETE FROM signals WHERE kind = 'seen_before' AND last_seen < ? AND told_at IS NULL", (_iso(now - timedelta(days=1)),))
        await store.execute("DELETE FROM signals WHERE closed_at < ? OR (done_when = 'source' AND last_seen < ?)", (old_day, old_day))
        await store.execute("DELETE FROM signal_evidence WHERE key NOT IN (SELECT key FROM signals)")
        await store.execute("DELETE FROM signal_verdicts WHERE at < ?", (old_day,))
        await store.execute("DELETE FROM resource_samples WHERE at < ?", (old_day,))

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
        for r in rows:
            stated = r["kind"] not in FOUND_KINDS
            if r["key"] in unwanted or (stated and r["last_seen"] < _iso(now)):
                continue
            if not stated and r["kind"] != "agent_waiting" and (times.get(r["key"], 0) >= TOLD_AT_MOST or _matter(r["key"]) in lately):
                continue
            value = self._worth(r, today) + LEARNED * max(-5, min(5, scores.get(f"signal_{r['kind']}", 0)))
            if value >= cfg.min_value and (r["private"] or not stated or r["value"] >= CERTAIN):
                ranked.append((value, r))
        for value, r in sorted(ranked, key=lambda v: v[0], reverse=True):
            unsaid = (r["key"], r["mark"])
            if self._unsaid.get(unsaid, 0) >= WORDING_TRIES:
                continue
            try:
                text, why = await self._words(r, now)
            except (NotJudged, Unavailable) as exc:
                log.warning("a notice could not be put into words: %s", exc)
                self._unsaid[unsaid] = self._unsaid.get(unsaid, 0) + 1
                await self.count("not_worded", 1, now)
                continue
            await pro.tell(key=r["key"], kind=f"signal_{r['kind']}", text=text, value=min(1.0, value), now=now, why=why,
                           source=PRIVATE_SOURCE if r["private"] else SHARED_SOURCE)
            await store.execute("UPDATE signals SET told_mark = mark, told_at = ?, next_check = ? WHERE key = ?", (_iso(now), self._again(r, today), r["key"]))
            return r["key"]
        return None

    @staticmethod
    def _worth(r: Any, today: date) -> float:
        if r["kind"] not in FOUND_KINDS:
            return r["value"]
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

    async def _words(self, r: Any, now: datetime) -> tuple[str, str]:
        """``(notice, reason)`` in the user's language. Other people's text goes in only rewritten and translated."""
        language, fields = self.app.config.assistant.language, json.loads(r["fields"])
        about = {"person": r["person"], "project": r["project"], "days": max(0, (now - datetime.fromisoformat(r["since"] or r["first_seen"])).days)}
        own_note = r["done_when"] == "report"
        text = fields.get("subject") or (r["text"] if r["kind"] in FOUND_KINDS else "")
        if not self.cfg.judge_model and r["kind"] in ("due_task", "seen_before"):
            text = ""  # the user's own words: the rule's sentence is fine as it is
        if text:
            said = await self._in_words(text, "" if own_note else r["quote"], now)
            notice = say(language, f"{'note' if own_note else 'tell'}_{r['kind']}", task=said.rstrip(" ."), **about)
            if r["due_at"]:
                notice += " " + say(language, "deadline", day=date.fromisoformat(r["due_at"]))
        else:
            notice = r["text"].split("\n")[0]
        step = await self.app.store.fetchone(
            "SELECT stage, source FROM signal_evidence WHERE key = ? AND stage != 'none' ORDER BY at DESC LIMIT 1", (r["key"],))
        if step:
            notice += " " + say(language, "step", stage=step["stage"], source=step["source"])
        return notice, say(language, "why", source=r["source"], day=self._now_local(datetime.fromisoformat(r["since"] or r["first_seen"])).date())

    async def _in_words(self, text: str, source: str, now: datetime) -> str:
        """``text`` in the user's language, checked: a local model must agree on the language, and it must not repeat
        ``source``, the other person's own words."""
        url, language = self.cfg.translator_url, language_name(self.app.config.assistant.language)
        async with httpx.AsyncClient(trust_env=False) as client:
            if not self.cfg.judge_model:
                raise NotJudged("no local model to check the wording")
            model = LocalModel(client, self._ollama(), self.cfg.judge_model)

            async def fits() -> bool:
                if not await self._allowed(now):
                    raise NotJudged("today's questions are used up")
                return await model.in_language(text, language)

            if not await fits():
                if not url:
                    raise NotJudged(f"the wording isn't {language}")
                text = await translate(client, self._here(url), text, language)
                if not await fits():
                    raise NotJudged(f"the translation isn't {language}")
        if source and copies(text, source):
            raise NotJudged("the wording repeats the source")
        return text

    async def shared(self, limit: int = 8) -> list[dict]:
        """What is open and a model may see, most pressing first: whose duty it is, since when, until when, and how far
        it has come. What the local model found to need nobody isn't open, so it isn't here."""
        if not self.cfg.enabled:
            return []
        now = datetime.now(UTC)
        rows = await self.app.store.fetchall(
            "SELECT * FROM signals WHERE closed_at IS NULL AND private = 0 AND source NOT IN ('mail', 'browser')"
            " AND (done_when != 'source' OR last_seen >= ?)", (_iso(now - timedelta(days=2)),))
        today = self._now_local(now).date()
        out = []
        for r in sorted(rows, key=lambda r: (self._worth(r, today), r["since"] or r["first_seen"]), reverse=True)[:limit]:
            steps = await self.app.store.fetchall(
                "SELECT stage, source, at FROM signal_evidence WHERE key = ? AND private = 0 ORDER BY at", (r["key"],))
            out.append({k: v for k, v in {
                "key": r["key"], "kind": r["kind"], "source": r["source"], "project": r["project"], "text": r["text"],
                "who_acts": "the user" if r["owner"] == "me" else "somebody else", "since": (r["since"] or r["first_seen"])[:10],
                "due_at": r["due_at"], "progress": [f"{e['at'][:10]} {e['stage']} ({e['source']})" for e in steps],
                "value": self._worth(r, today), "mark": r["mark"], "time_has_come": bool(r["next_check"] and r["next_check"] <= _iso(now)),
            }.items() if v not in (None, "", [])})
        return out

    async def duties(self) -> list[dict]:
        """Everything open, private ones too: for the user's own window, never for a model."""
        rows = await self.app.store.fetchall(
            "SELECT key, kind, source, project, person, text, private, owner, since, first_seen, last_seen, due_at, next_check, done_when, told_at"
            " FROM signals WHERE closed_at IS NULL ORDER BY COALESCE(due_at, next_check, '9999'), first_seen")
        return [dict(r) | {"private": bool(r["private"])} for r in rows]

    async def close_duty(self, key: str, how: str = "done", *, only_shared: bool = False) -> bool:
        """The user says it is done, or not needed any more (``dropped``)."""
        if how not in ("done", "dropped"):
            raise ValueError("how must be done or dropped")
        row = await self.app.store.fetchone("SELECT private FROM signals WHERE key = ?", (key,))
        if row is None or (only_shared and row["private"]):
            return False
        return await ledger.close(self.app, key, how, "The user said so", datetime.now(UTC))

    async def reopen_duty(self, key: str) -> bool:
        """The user says it isn't over. Counted: something was closed by mistake."""
        now = datetime.now(UTC)
        done = await self.app.store.execute(
            "UPDATE signals SET closed_at = NULL, closed_as = NULL, proof = NULL, next_check = ? WHERE key = ? AND closed_at IS NOT NULL",
            (_iso(now + timedelta(days=1)), key))
        if done.rowcount:
            await self.count("closed_by_mistake", 1, now)
        return bool(done.rowcount)

    async def note_lines(self, now: datetime) -> dict[str, dict]:
        """Lines of shareable notes that wait to be sorted by the check-in."""
        return await Ledger(self.app, None, None, now).candidates() if self.cfg.enabled else {}

    async def sort_notes(self, shown: dict[str, dict], answers: Any, now: datetime) -> None:
        await Ledger(self.app, None, None, now).keep(shown, answers)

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
        missed = await store.fetchall("SELECT kind, source, due_at, missed FROM signals WHERE missed IS NOT NULL AND due_at >= ?", (first.isoformat(),))
        samples = await store.fetchall("SELECT * FROM resource_samples WHERE at >= ? ORDER BY at", (since,))
        limits = self.app.config.models.limits
        return {
            "since": first.isoformat(),
            "events": {k.split(":", 1)[1]: n for k, n in counts.items() if k.startswith("event:")},
            "unread_sources": {k.split(":", 1)[1]: n for k, n in counts.items() if k.startswith("unread:")},
            "pages_compared": counts.get("pages", 0),
            "judged_locally": {k: counts.get(k, 0) for k in (
                "judged", "needs_user", "waits_for_others", "needs_nobody", "notes_read", "note_lines_kept", "note_lines_dropped", "not_judged", "not_worded")},
            "duties": await self._duty_numbers(counts, now),
            "learned": {k.split(":", 1)[1]: n for k, n in counts.items() if k.startswith("learned:")},
            "relations": {k.split(":", 1)[1]: n for k, n in counts.items() if k.startswith("relation:")},
            "ms_per_look": {k[3:]: round(n / max(1, counts.get(f"runs:{k[3:]}", 0))) for k, n in counts.items()
                            if k.startswith("ms:") and k != "ms:local_model"},
            "local_model_seconds": round(counts.get("ms:local_model", 0) / 1000),
            "check_ins": {k.split(":", 1)[1]: n for k, n in counts.items() if k.startswith("check:")},
            "open_signals": (await store.fetchone("SELECT COUNT(*) AS n FROM signals WHERE closed_at IS NULL"))["n"],
            # only an answer says whether one was any good
            "suggestions": dict(made), "dropped": dict(dropped), "feedback": feedback, "unanswered": unanswered["n"],
            "missed": [dict(r) for r in missed],
            "models": await asyncio.to_thread(CallLimits(limits).usage, first.isoformat()) if limits.enabled else [],
            "resources": _use(samples),
        }

    async def _duty_numbers(self, counts: dict[str, int], now: datetime) -> dict:
        rows = await self.app.store.fetchall("SELECT owner, due_at, last_seen FROM signals WHERE closed_at IS NULL")
        today, stale = self._now_local(now).date().isoformat(), _iso(now - timedelta(days=2))
        return {
            "open_mine": sum(r["owner"] == "me" for r in rows), "open_theirs": sum(r["owner"] == "them" for r in rows),
            "overdue": sum(bool(r["due_at"]) and r["due_at"] < today for r in rows),
            "not_seen_lately": sum(r["last_seen"] < stale for r in rows),  # still open: nothing proves they are over
            "closed": {k.split(":", 1)[1]: n for k, n in counts.items() if k.startswith("closed:")},
            "closed_by_mistake": counts.get("closed_by_mistake", 0),
            "events_linked": counts.get("linked", 0), "events_not_linked": counts.get("not_linked", 0),
        }


def _processes() -> tuple[tuple[float, float], tuple[float | None, float | None]]:
    """``(cpu seconds, resident MB)`` of this process, and of the local Ollama server with its model runners."""
    tick, page = os.sysconf("SC_CLK_TCK"), os.sysconf("SC_PAGE_SIZE")

    def one(folder: Path) -> tuple[float, float]:
        fields = (folder / "stat").read_text().rsplit(")", 1)[1].split()
        return (int(fields[11]) + int(fields[12])) / tick, int(fields[21]) * page / 2**20

    cpu, memory, seen = 0.0, 0.0, False
    for folder in Path("/proc").glob("[0-9]*"):
        try:
            if (folder / "comm").read_text().strip().startswith("ollama"):
                used = one(folder)
                cpu, memory, seen = cpu + used[0], memory + used[1], True
        except OSError:  # it ended while we looked
            continue
    return one(Path("/proc/self")), (cpu, memory) if seen else (None, None)


def _use(samples: list[Any]) -> dict:
    """Averages. CPU is the share of one core over the time measured; a restart starts the counter again."""
    if not samples:
        return {}

    def cpu(key: str) -> float | None:
        used = seconds = 0.0
        for a, b in pairwise(samples):
            if a[key] is not None and b[key] is not None and b[key] >= a[key]:
                used += b[key] - a[key]
                seconds += (datetime.fromisoformat(b["at"]) - datetime.fromisoformat(a["at"])).total_seconds()
        return round(100 * used / seconds, 2) if seconds else None

    def mb(key: str, how: Callable) -> int | None:
        values = [s[key] for s in samples if s[key] is not None]
        return round(how(values)) if values else None

    def mean(values: list[float]) -> float:
        return sum(values) / len(values)

    return {"samples": len(samples), "cpu_percent_of_one_core": cpu("cpu_seconds"), "memory_mb": mb("memory_mb", mean),
            "memory_mb_highest": mb("memory_mb", max), "local_models_cpu_percent": cpu("model_cpu_seconds"),
            "local_models_memory_mb": mb("model_memory_mb", mean), "local_models_gpu_mb_highest": mb("gpu_memory_mb", max)}


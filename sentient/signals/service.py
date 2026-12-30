"""Signals: what local rules notice in mail, journals, tasks, coding sessions, repositories, GitHub and the browser, and
the numbers that show how well proactivity works. Only models on this computer are used: for search by meaning, to judge whether the user has to act, and to translate.

A signal is private when it comes from mail or the browser, or is about a project the user keeps from models. A private
one is told by these rules alone, as written; it never enters a prompt. The others also go to the timed check-in
(``shared``), which can connect them."""

from __future__ import annotations

import asyncio
import logging
import os
import re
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
from sentient.signals import readers
from sentient.signals.judge import NotJudged, copies, judge, translate
from sentient.signals.readers import Mailbox, Signal
from sentient.signals.texts import language_name, say
from sentient.tools.builtin.time_tool import resolve_tz
from sentient.worklog.readers import Projects, Unavailable, clean

log = logging.getLogger(__name__)

PRIVATE_SOURCE = "local"    # suggestions of private signals: never listed to a model
SHARED_SOURCE = "signals"
TOGETHER = 0.06             # a second source about the same project makes both matter more
LEARNED = 0.04              # for each answer the user gave to this kind, up or down
CERTAIN = 0.85              # told by the rules at once; below this a shared one waits for the check-in
SAMPLE_EVERY_S = 600
KEEP_DAYS = 90
JUDGED_PER_LOOK = 4         # 10 to 20 s each without a graphics card
# kinds a rule can be sure of: they need no judgement, and their subject only a translation
PLAIN_KINDS = {"waiting_on_them", "review", "assigned", "unfinished", "seen_before", "due_task"}
PAGE_MATCHES = 12           # one local search by meaning each


def _iso(value: datetime) -> str:
    return value.astimezone(UTC).isoformat()


class SignalService(Service):
    name = "signals"
    model_kind = "background"

    def __init__(self, app: Any):
        super().__init__(app)
        self._copied: set[tuple[str, str]] = set()
        self._mailbox: Mailbox | None = None
        self._looking = asyncio.Lock()

    @property
    def cfg(self) -> Any:
        return self.app.config.signals

    async def start(self) -> None:
        if self.app.enable_background:
            self.run_every(self.cfg.interval_minutes * 60, self._look_if_on, name="look", initial_delay=45)
            self.run_every(SAMPLE_EVERY_S, self.sample, name="resources", initial_delay=20)

    async def _look_if_on(self) -> None:
        if self.cfg.enabled:
            await self.look()

    def _now_local(self, now: datetime) -> datetime:
        return now.astimezone(resolve_tz(self.app.config.assistant.timezone))

    # ------------------------------------------------------------------ noticing
    async def look(self, now: datetime | None = None) -> dict:
        """Read every source once, store what changed, and tell the user the most useful new thing."""
        async with self._looking:
            now = now or datetime.now(UTC)
            found, read, failed = await self._read(now)
            new = await self._store(found, read, now)
            await self._judge(found, now)
            told = await self.tell_next(found, now) if self.app.config.proactivity.enabled else None
            return {"found": len(found), "new": new, "unavailable": failed, "told": told}

    async def _read(self, now: datetime) -> tuple[list[Signal], set[str], dict[str, str]]:
        cfg, work = self.cfg, self.app.config.worklog
        projects = self.app.worklog.projects()
        today, language = self._now_local(now).date(), self.app.config.assistant.language

        def tell(kind: str, **fields: Any) -> str:
            return say(language, kind, **fields)

        client = self._client()
        jobs: dict[str, tuple[Callable, tuple]] = {
            "journal": (readers.journals, (projects, tell, today, cfg.due_days)),
            "git": (readers.unfinished, (projects, tell, now)),
        }
        if cfg.mail_account:
            if self._mailbox is None or (self._mailbox.config, self._mailbox.account) != (cfg.mail_config, cfg.mail_account):
                self._mailbox = Mailbox(cfg.mail_config, cfg.mail_account)
            jobs["mail"] = (readers.mail, (client, self._mailbox, self.app.config.proactivity.followups, tell, now, today, cfg.due_days))
        if work.claude_code_dir:
            jobs["claude_code"] = (readers.waiting_agents, (projects, work.claude_code_dir, work.herdr, tell, now))
        if work.odoo_database:
            jobs["odoo"] = (readers.odoo_due, (projects, work.odoo_database, work.odoo_projects, tell, today, cfg.due_days))
        if cfg.github:
            jobs["github"] = (readers.github, (projects, tell))
        found, read, failed = [], set(), {}
        results = await asyncio.gather(*(asyncio.to_thread(fn, *args) for fn, args in jobs.values()), return_exceptions=True)
        for source, result in zip(jobs, results, strict=True):
            if isinstance(result, BaseException):
                failed[source] = str(result) if isinstance(result, Unavailable) else type(result).__name__
                log.warning("%s could not be read for signals: %s", source, failed[source])
                await self.count(f"unread:{source}", 1, now)
                continue
            read.add(source)
            found += result
        if cfg.browser_histories:
            found += await self._pages(projects, tell, now)
        self._connect(client, found, tell)
        return found, read, failed

    def _ollama(self) -> str:
        """The model server on this computer. An address elsewhere is refused: mail must not leave."""
        provider = self.app.config.models.providers.get("ollama")
        return self._here((provider.api_base if provider and provider.api_base else "http://127.0.0.1:11434").rstrip("/"))

    @staticmethod
    def _here(url: str) -> str:
        if urlsplit(url).hostname not in ("localhost", "127.0.0.1", "::1"):
            raise Unavailable("The model server is not on this computer.")
        return url

    async def _judge(self, found: list[Signal], now: datetime) -> None:
        """Let the local model decide about the most promising signals it hasn't seen in this version."""
        cfg, store, assistant = self.cfg, self.app.store, self.app.config.assistant
        waiting = [s for s in found if s.kind not in PLAIN_KINDS and s.value >= cfg.min_value]
        if not (cfg.judge_model and waiting):
            return
        known = {(r["key"], r["mark"]) for r in await store.fetchall("SELECT key, mark FROM signal_verdicts")}
        used = await store.fetchone("SELECT n FROM signal_counts WHERE day = ? AND name = 'judged'", (self._now_local(now).date().isoformat(),))
        left = min(JUDGED_PER_LOOK, cfg.judgements_per_day - (used["n"] if used else 0))
        me, today = assistant.user_name or "the user", self._now_local(now).date()
        wanted = language_name(assistant.language)
        waiting = sorted((s for s in waiting if (s.key, s.mark) not in known | self._copied), key=lambda s: s.value, reverse=True)
        async with httpx.AsyncClient(trust_env=False) as client:
            for s in waiting[:max(0, left)]:
                await self.count("judged", 1, now)
                try:
                    verdict = await judge(
                        client, self._ollama(), cfg.judge_model, about=s.about.format(me=me), item=s.item, me=me, today=today,
                        language="English" if cfg.translator_url else wanted)
                    if verdict.needs_user:
                        verdict.action = await self._in_words(client, verdict.action)
                        verdict.summary = await self._in_words(client, verdict.summary)
                except (NotJudged, Unavailable) as exc:
                    log.warning("a signal could not be judged on this computer: %s", exc)
                    await self.count("not_judged", 1, now)
                    continue
                if verdict.needs_user and (copies(verdict.action, s.item) or copies(verdict.summary, s.item)):
                    self._copied.add((s.key, s.mark))  # it would answer the same again
                    await self.count("not_judged", 1, now)
                    continue
                await self.count("needs_user" if verdict.needs_user else "needs_nobody", 1, now)
                await store.execute(
                    "INSERT OR REPLACE INTO signal_verdicts VALUES(?,?,?,?,?,?,?)",
                    (s.key, s.mark, int(verdict.needs_user), verdict.action if verdict.needs_user else "",
                     verdict.summary if verdict.needs_user else "", verdict.deadline if verdict.deadline in s.dates else "", _iso(now)))

    async def _in_words(self, client: httpx.AsyncClient, text: str) -> str:
        """``text`` in the user's language, when a translator is set."""
        url, language = self.cfg.translator_url, language_name(self.app.config.assistant.language)
        if not url or language == "English":
            return text
        return await translate(client, self._here(url), text, language)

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
                True, 0.76, mark=heading))
        return list(out.values())

    def _client(self) -> Callable[[str], str]:
        """Which client a text names: "" when none."""
        names = [re.escape(c.strip()) for c in self.cfg.clients if c.strip()]
        pattern = re.compile("|".join(names), re.IGNORECASE) if names else None
        return lambda text: re.sub(r"[\W_]", "", m[0].lower()) if pattern and (m := pattern.search(text or "")) else ""

    def _connect(self, client: Callable[[str], str], found: list[Signal], tell: Callable) -> None:
        """Two sources that speak of one project support each other, and the stronger one mentions the other."""
        groups: dict[str, list[Signal]] = defaultdict(list)
        for s in found:
            if s.project:
                groups[client(s.project) or s.project.lower()].append(s)
        for group in groups.values():
            if len({s.source for s in group}) < 2:
                continue
            group.sort(key=lambda s: s.value, reverse=True)
            first = group[0]
            other = next(s for s in group if s.source != first.source)
            for s in group:
                s.value = min(1.0, s.value + TOGETHER)
            if other.private and not first.private:
                first, other = other, first  # what a model may see must not quote what it may not
            first.text += "\n" + tell("also", line=other.text.split("\n")[0])

    async def _store(self, found: list[Signal], read: set[str], now: datetime) -> int:
        store, stamp = self.app.store, _iso(now)
        before = {r["key"]: r for r in await store.fetchall("SELECT key, mark, source, due_at, told_at, closed_at FROM signals")}
        new = 0
        for s in found:
            old = before.get(s.key)
            if old is None or old["mark"] != s.mark or old["closed_at"]:
                new += 1
                await self.count(f"event:{s.source}", 1, now)
            await store.execute(
                "INSERT INTO signals(key, kind, source, project, text, private, value, mark, due_at, first_seen, last_seen)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(key) DO UPDATE SET kind = excluded.kind, text = excluded.text,"
                " private = excluded.private, value = excluded.value, mark = excluded.mark, due_at = excluded.due_at,"
                " last_seen = excluded.last_seen, closed_at = NULL, missed = NULL",
                (s.key, s.kind, s.source, s.project, s.text, int(s.private), s.value, s.mark, s.due_at, stamp, stamp),
            )
        here, today = {s.key for s in found}, self._now_local(now).date().isoformat()
        for key, old in before.items():
            if key in here or old["closed_at"] or old["source"] not in read | {"browser"}:
                continue  # a source that couldn't be read says nothing about what became of it
            missed = "The day passed and nothing was said" if old["due_at"] and old["due_at"] < today and not old["told_at"] else None
            await store.execute("UPDATE signals SET closed_at = ?, missed = ? WHERE key = ?", (stamp, missed, key))
            await self.app.proactivity.settle(key, now)
        old_day = _iso(now - timedelta(days=KEEP_DAYS))
        await store.execute("DELETE FROM signals WHERE closed_at < ?", (old_day,))
        await store.execute("DELETE FROM signal_verdicts WHERE at < ?", (old_day,))
        await store.execute("DELETE FROM resource_samples WHERE at < ?", (old_day,))
        return new

    # ------------------------------------------------------------------ telling
    async def tell_next(self, found: list[Signal], now: datetime) -> str | None:
        """Tell the most useful signal that hasn't been told, one at a time, within the daily number. What rests on other
        people's words is told only after the local model found that the user has to act."""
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
        unwanted = {r["item_id"] for r in await store.fetchall(
            "SELECT s.item_id FROM proactive_suggestions s JOIN proactive_feedback f ON f.suggestion_id = s.id"
            " WHERE s.source IN (?,?) AND f.value IN ('useless','known','wrong','dismiss') AND f.created_at >= ?",
            (PRIVATE_SOURCE, SHARED_SOURCE, _iso(now - timedelta(days=self.app.config.proactivity.dismissed_quiet_days))))}
        told_marks = {r["key"]: r["told_mark"] for r in await store.fetchall("SELECT key, told_mark FROM signals WHERE told_mark IS NOT NULL")}
        verdicts = {(r["key"], r["mark"]): r for r in await store.fetchall("SELECT * FROM signal_verdicts WHERE needs_user = 1")}
        today, ranked = self._now_local(now).date(), []
        for s in found:
            verdict = verdicts.get((s.key, s.mark))
            if s.key in unwanted or told_marks.get(s.key) == s.mark or not (verdict or s.kind in PLAIN_KINDS):
                continue
            value = s.value
            if verdict and verdict["deadline"]:
                value = max(value, readers.nearness(date.fromisoformat(verdict["deadline"]), today))
            value += LEARNED * max(-5, min(5, scores.get(f"signal_{s.kind}", 0)))
            if value >= cfg.min_value and (s.private or verdict or s.value >= CERTAIN):
                ranked.append((value, s, verdict))
        for value, s, verdict in sorted(ranked, key=lambda r: r[0], reverse=True):
            try:
                text, why = await self._words(s, verdict)
            except (NotJudged, Unavailable) as exc:
                log.warning("a notice could not be put into words: %s", exc)
                await self.count("not_worded", 1, now)
                continue
            await pro.tell(key=s.key, kind=f"signal_{s.kind}", text=text, value=min(1.0, value), now=now, why=why,
                           source=PRIVATE_SOURCE if s.private else SHARED_SOURCE)
            await store.execute("UPDATE signals SET told_mark = mark, told_at = ? WHERE key = ?", (_iso(now), s.key))
            return s.key
        return None

    async def _words(self, s: Signal, verdict: Any) -> tuple[str, str]:
        """``(notice, reason)`` in the user's language. Other people's text goes in only rewritten or translated."""
        language = self.app.config.assistant.language
        fields: dict[str, Any] = {"project": s.project, **s.fields}
        if verdict:
            text = say(language, f"tell_{s.kind}", action=verdict["action"], **fields)
            if verdict["deadline"]:
                text += " " + say(language, "deadline", day=date.fromisoformat(verdict["deadline"]))
        elif s.item:
            async with httpx.AsyncClient(trust_env=False) as client:
                text = say(language, f"tell_{s.kind}", subject=await self._in_words(client, s.item), **fields)
        else:
            text = s.text.split("\n")[0]
        return text, say(language, "why", source=s.source, summary=verdict["summary"] if verdict else "").strip()

    async def shared(self, limit: int = 8) -> list[dict]:
        """Open signals a model may see, most useful first."""
        if not self.cfg.enabled:
            return []
        rows = await self.app.store.fetchall(
            "SELECT s.kind, s.source, s.project, s.text, s.value, s.mark, s.due_at, v.needs_user FROM signals s"
            " LEFT JOIN signal_verdicts v ON v.key = s.key AND v.mark = s.mark WHERE s.closed_at IS NULL AND s.private = 0"
            " AND s.source NOT IN ('mail', 'browser') ORDER BY s.value DESC, s.first_seen DESC LIMIT ?", (limit,))
        return [{k: r[k] for k in r.keys() if r[k] is not None} for r in rows]  # noqa: SIM118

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
        missed = await store.fetchall("SELECT kind, source, due_at, missed FROM signals WHERE missed IS NOT NULL AND closed_at >= ?", (since,))
        samples = await store.fetchall("SELECT * FROM resource_samples WHERE at >= ? ORDER BY at", (since,))
        limits = self.app.config.models.limits
        return {
            "since": first.isoformat(),
            "events": {k.split(":", 1)[1]: n for k, n in counts.items() if k.startswith("event:")},
            "unread_sources": {k.split(":", 1)[1]: n for k, n in counts.items() if k.startswith("unread:")},
            "pages_compared": counts.get("pages", 0),
            "judged_locally": {k: counts.get(k, 0) for k in ("judged", "needs_user", "needs_nobody", "not_judged", "not_worded")},
            "check_ins": {k.split(":", 1)[1]: n for k, n in counts.items() if k.startswith("check:")},
            "open_signals": (await store.fetchone("SELECT COUNT(*) AS n FROM signals WHERE closed_at IS NULL"))["n"],
            "suggestions": dict(made), "dropped": dict(dropped), "feedback": feedback,
            "missed": [dict(r) for r in missed],
            "models": await asyncio.to_thread(CallLimits(limits).usage, first.isoformat()) if limits.enabled else [],
            "resources": _use(samples),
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


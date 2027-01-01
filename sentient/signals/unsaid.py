"""What the rules kept to themselves, and what a meeting left behind.

A notice the user never got can't be rated, so silence would always look right. Once a week a few open things that were
not told are put on the page of open matters, half of them the nearest misses and half by chance, with the reason for the
silence. The user's answers are the only measure of what should have been said. Nothing here asks a model."""

from __future__ import annotations

import hashlib
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING, Any

from sentient.signals.texts import say

if TYPE_CHECKING:  # pragma: no cover
    from sentient.signals.service import SignalService

SHOWN, LEAST, LEAST_OLD = 4, 2, timedelta(days=1)
AFTER_DAYS = 3  # a meeting longer ago is no news
TABLE = """CREATE TABLE IF NOT EXISTS signal_samples (
    key         TEXT NOT NULL,
    week        TEXT NOT NULL,            -- its Monday
    reason      TEXT NOT NULL,            -- why it was not told: low | later | full
    value       REAL NOT NULL,
    should      INTEGER,                  -- the user's word: 1 should have been told, 0 rightly not; NULL: not answered
    answered_at TEXT,
    PRIMARY KEY (key, week)
)"""


def _monday(day: date) -> str:
    return (day - timedelta(days=day.weekday())).isoformat()


async def _untold(svc: SignalService, now: datetime) -> list[tuple[float, str, Any]]:
    """``(worth, reason, row)`` of everything open that was never told, best first."""
    today, out = svc._now_local(now).date(), []
    for r in await svc.app.store.fetchall(
            "SELECT * FROM signals WHERE closed_at IS NULL AND told_at IS NULL AND first_seen < ? AND kind != 'seen_before'", ((now - LEAST_OLD).isoformat(),)):
        worth = svc._worth(r, today)
        out.append((worth, "low" if worth < svc.cfg.min_value else "later" if (r["next_check"] or "9") > now.isoformat() else "full", r))
    return sorted(out, key=lambda u: (-u[0], u[2]["key"]))


async def sample(svc: SignalService, now: datetime) -> bool:
    """Choose this week's, once. Something rated before isn't asked about again."""
    store, week = svc.app.store, _monday(svc._now_local(now).date())
    await store.execute(TABLE)
    if await store.fetchone("SELECT 1 FROM signal_samples WHERE week = ?", (week,)):
        return False
    rated = {r["key"] for r in await store.fetchall("SELECT key FROM signal_samples WHERE should IS NOT NULL")}
    untold = [u for u in await _untold(svc, now) if u[2]["key"] not in rated]
    near, rest = untold[:SHOWN // 2], untold[SHOWN // 2:]
    rest.sort(key=lambda u: hashlib.sha256(f"{week}{u[2]['key']}".encode()).digest())
    for worth, reason, r in [*near, *rest[:SHOWN - len(near)]]:
        await store.execute("INSERT OR IGNORE INTO signal_samples(key, week, reason, value) VALUES(?,?,?,?)", (r["key"], week, reason, worth))
    return bool(untold)


async def listed(svc: SignalService, now: datetime | None = None) -> list[dict]:
    """This week's, for the user's own window: private ones too."""
    now = now or datetime.now(UTC)
    await svc.app.store.execute(TABLE)
    rows = await svc.app.store.fetchall(
        "SELECT s.key, s.kind, s.source, s.project, s.person, s.text, s.private, s.owner, s.since, s.first_seen, s.due_at, u.reason FROM signal_samples u"
        " JOIN signals s ON s.key = u.key WHERE u.week = ? AND u.should IS NULL AND s.closed_at IS NULL ORDER BY u.value DESC", (_monday(svc._now_local(now).date()),))
    return [dict(r) | {"private": bool(r["private"])} for r in rows]


async def rate(svc: SignalService, key: str, should: bool, now: datetime | None = None) -> bool:
    """The user's word. What should have been told counts for its kind as a wanted notice does, and the other way round."""
    now = now or datetime.now(UTC)
    await svc.app.store.execute(TABLE)
    row = await svc.app.store.fetchone("SELECT s.kind FROM signal_samples u JOIN signals s ON s.key = u.key WHERE u.key = ? AND u.should IS NULL", (key,))
    if row is None:
        return False
    await svc.app.store.execute("UPDATE signal_samples SET should = ?, answered_at = ? WHERE key = ? AND should IS NULL", (int(should), now.isoformat(), key))
    if should:
        await svc.app.proactivity.record_feedback(f"signal_{row['kind']}", True)
    return True


async def after_meeting(svc: SignalService, now: datetime) -> str | None:
    """One notice for what a meeting left open, once its notes are read to the end, in place of one per task."""
    store, pro, language = svc.app.store, svc.app.proactivity, svc.app.config.assistant.language
    if pro._quiet(now):
        return None
    for file, project, day in await svc.app.meeting_texts.read_since(svc._now_local(now).date() - timedelta(days=AFTER_DAYS)):
        key = f"after:{hashlib.sha256(file.encode()).hexdigest()[:16]}"
        left = await store.fetchall("SELECT key, owner FROM signals WHERE source = 'meeting' AND closed_at IS NULL AND told_at IS NULL"
                                    " AND EXISTS (SELECT 1 FROM json_each(signals.fields, '$.notes') WHERE value = ?)", (file,))
        mine = sum(r["owner"] == "me" for r in left)
        if not mine or len(left) < 2 or await store.fetchone("SELECT 1 FROM proactive_suggestions WHERE item_id = ?", (key,)):
            continue  # a single task is told as itself
        await pro.tell(key=key, kind="after_meeting", value=svc.cfg.min_value, now=now, source="local", why=say(language, "why_after"),
                       text=say(language, "after_meeting", day=date.fromisoformat(day), project=project, mine=mine, theirs=len(left) - mine))
        tomorrow = (now + timedelta(days=1)).isoformat()  # one by one only when they come near
        for r in left:
            await store.execute("UPDATE signals SET next_check = MAX(COALESCE(next_check, ''), ?) WHERE key = ?", (tomorrow, r["key"]))
        return key
    return None


async def weekly(svc: SignalService, now: datetime) -> str | None:
    """Say once a week that there is something to look at, when nothing else is to be said."""
    key = f"unsaid:{_monday(svc._now_local(now).date())}"
    if await svc.app.store.fetchone("SELECT 1 FROM proactive_suggestions WHERE item_id = ?", (key,)):
        return None
    await sample(svc, now)
    if len(rows := await listed(svc, now)) < LEAST:
        return None
    language = svc.app.config.assistant.language
    await svc.app.proactivity.tell(key=key, kind="unsaid", value=svc.cfg.min_value, now=now, source="local",
                                   text=say(language, "unsaid", count=len(rows)), why=say(language, "why_unsaid"))
    return key


def _share(part: int, whole: int) -> float | None:
    return round(part / whole, 2) if whole else None


async def quality(svc: SignalService, since: str) -> dict[str, dict]:
    """Three questions that must not be mixed: did it get at the sources, did it understand them, and was it worth saying.
    The last two come from the user's answers alone; without any, the share is empty, not good."""
    store = svc.app.store
    await store.execute(TABLE)
    cover = await svc.coverage()
    wanted = sum(c["seen"] - sum(c["filtered"].values()) for c in cover.values())
    read = sum(c["read"] for c in cover.values())
    checks = [r["right"] for r in await store.fetchall("SELECT right FROM signal_closings WHERE right IS NOT NULL AND right_at >= ?", (since,))]
    checks += [int(r["related"] == r["linked"]) for r in await store.fetchall("SELECT related, linked FROM signal_evidence WHERE related IS NOT NULL AND at >= ?", (since,))]
    said = {r["value"]: r["n"] for r in await store.fetchall(
        "SELECT value, COUNT(DISTINCT suggestion_id) AS n FROM proactive_feedback WHERE created_at >= ? GROUP BY value", (since,))}
    wrong, rated = said.get("wrong", 0), sum(said.get(v, 0) for v in ("useful", "useless", "known", "wrong"))
    kept = [r["should"] for r in await store.fetchall("SELECT should FROM signal_samples WHERE should IS NOT NULL AND answered_at >= ?", (since,))]
    answers = len(checks) + rated
    return {
        "access": {"wanted": wanted, "read": read, "failed": sum(c["failed"] for c in cover.values()), "share": _share(read, wanted)},
        "understanding": {"answers": answers, "right": sum(checks) + rated - wrong, "share": _share(sum(checks) + rated - wrong, answers)},
        "usefulness": {"answers": rated, "useful": said.get("useful", 0), "share": _share(said.get("useful", 0), rated),
                       "kept_back_answers": len(kept), "should_have_been_told": sum(kept)},
    }

"""What really happened between the assistant and its user, counted from what is stored. Numbers only, never a text.

Nobody's silence counts as praise: a notice without an answer is "unrated", and a share is given only once there are enough."""

from __future__ import annotations

import sqlite3
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

ENOUGH = 10  # with fewer answers a share would be chance


def share(part: int, whole: int) -> float | str:
    return round(part / whole, 2) if whole >= ENOUGH else f"too few ({whole})"


def counted(home: Path, days: int = 30) -> dict[str, Any]:
    since = (datetime.now(UTC) - timedelta(days=days)).isoformat()
    con = sqlite3.connect(f"file:{home / 'sentient.db'}?mode=ro", uri=True)
    try:
        def by(sql: str, *more: Any) -> dict[str, int]:
            return {str(k or "-"): n for k, n in con.execute(sql, more)}

        def one(sql: str, *more: Any) -> tuple:
            return con.execute(sql, more).fetchone()

        told = one("SELECT COUNT(*) FROM proactive_suggestions WHERE created_at >= ?", since)[0]
        rated = by("SELECT value, COUNT(*) FROM proactive_feedback WHERE created_at >= ? GROUP BY value", since)
        good = sum(n for v, n in rated.items() if v == "useful")
        closed = by("SELECT CASE WHEN withdrawn THEN 'withdrawn' WHEN \"right\" IS NULL THEN 'not judged' WHEN \"right\" THEN 'right' ELSE 'wrong' END, COUNT(*) FROM signal_closings WHERE at >= ? GROUP BY 1", since)
        judged = closed.get("right", 0) + closed.get("wrong", 0)
        used = one("SELECT COUNT(*), COALESCE(SUM(prompt_tokens), 0), COALESCE(SUM(completion_tokens), 0), COALESCE(SUM(cost_usd), 0) FROM usage WHERE created_at >= ?", since)
        load = one("SELECT COUNT(*), MAX(memory_mb), MAX(model_memory_mb) FROM resource_samples WHERE at >= ?", since)
        ties = Counter[str]()
        for origin, over, by_whom, n in con.execute("SELECT origin, ended_at IS NOT NULL, COALESCE(ended_by, ''), COUNT(*) FROM links GROUP BY 1, 2, 3"):
            ties[f"{origin}{f', taken back by {by_whom or chr(63)}' if over else ''}"] += n
        return {
            "data": "what really happened", "days": days,
            "notices": {"told": told, "rated": rated, "unrated": max(0, told - sum(rated.values())), "useful_share": share(good, sum(rated.values()))},
            "duties_closed_by_itself": {**closed, "right_share": share(closed.get("right", 0), judged)},
            "fields_corrected_by_the_user": one("SELECT COUNT(*) FROM document_fields WHERE origin = 'user' AND at >= ?", since)[0], "ties": dict(ties),
            "chats": {"questions": one("SELECT COUNT(*) FROM messages WHERE role = 'user' AND created_at >= ?", since)[0], "tool_calls": one("SELECT COUNT(*) FROM messages WHERE role = 'tool' AND created_at >= ?", since)[0]},
            "tasks": by("SELECT status, COUNT(*) FROM task_runs WHERE created_at >= ? AND NOT COALESCE(dry_run, 0) GROUP BY 1", since),
            "given_to_coding_agents": by("SELECT CASE WHEN looked_at IS NOT NULL THEN 'checked' ELSE state END, COUNT(*) FROM handed_work WHERE begun_at >= ? GROUP BY 1", since),
            "models": {"calls": used[0], "read": used[1], "written": used[2], "usd": round(used[3], 4)}, "load": {"samples": load[0], "most_memory_mb": load[1], "most_model_memory_mb": load[2]},
        }
    finally:
        con.close()

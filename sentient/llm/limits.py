"""Hard limits for paid models (``models.limits``): money is set aside before a request leaves, not counted after.

The monthly budget in ``spending`` adds up finished calls whose price LiteLLM knows. That leaves three gaps: a model
missing from LiteLLM's list counts as free, calls running at the same time can pass the limit together, and a call
that timed out is never seen. Here every call first *reserves* the most it could cost, in one SQLite transaction with
the checks, and is *settled* with its real cost afterwards. A call that is never settled keeps its reservation.

**Fails closed.** A model that is not listed, content whose size can't be judged, or a ledger that is missing or can't
be read: the request is refused. The ledger is created only by ``python -m sentient limits-init``, so a deleted file
never looks like an empty month. It is a file of its own, so a restored backup can't take spending back and every data
folder on this computer (live, development, tests) shares one budget.

Token counts before a call are estimates from the text's size: ``bytes_per_token`` for the size limit, and one token per
byte for the reservation, which no text can exceed.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sentient import paths
from sentient.llm.provider import (
    BudgetReached,
    DailyLimitReached,
    LimitsUnavailable,
    RequestTooLong,
)

if TYPE_CHECKING:  # pragma: no cover
    from sentient.config.schema import LimitsConfig, ModelLimit

log = logging.getLogger(__name__)

OVERHEAD_TOKENS = 1000  # what the provider adds itself around tools and messages
IMAGE_TOKENS = 5000
LEDGER_VERSION = 1
_SCHEMA = """
CREATE TABLE calls (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    month        TEXT NOT NULL,
    day          TEXT NOT NULL,
    started_at   TEXT NOT NULL,
    environment  TEXT NOT NULL,
    model        TEXT NOT NULL,
    role         TEXT NOT NULL,
    purpose      TEXT NOT NULL,
    component    TEXT NOT NULL,
    automatic    INTEGER NOT NULL,
    estimated    INTEGER NOT NULL,
    reserved_usd REAL NOT NULL,
    status       TEXT NOT NULL DEFAULT 'open',
    input        INTEGER,
    output       INTEGER,
    cache_read   INTEGER,
    cache_write  INTEGER,
    cost_usd     REAL,
    duration_ms  INTEGER,
    error        TEXT
);
CREATE INDEX idx_calls_month ON calls(month);
CREATE INDEX idx_calls_day ON calls(day, model);
"""


@dataclass
class Ticket:
    id: int
    model: str
    limit: ModelLimit
    reserved_usd: float
    started: float
    done: bool = False


def ledger_path(cfg: LimitsConfig) -> Path:
    return Path(cfg.ledger).expanduser() if cfg.ledger else paths.home() / "model-limits.db"


def create_ledger(path: Path) -> bool:
    """Create an empty ledger. False when there is one already: it is never replaced."""
    if path.exists():
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as db:
        db.executescript(_SCHEMA + f"PRAGMA user_version = {LEDGER_VERSION};")
    path.chmod(0o600)
    return True


def _open(path: Path) -> sqlite3.Connection:
    try:
        db = sqlite3.connect(f"{path.resolve().as_uri()}?mode=rw", uri=True, timeout=10, isolation_level=None)
        if db.execute("PRAGMA user_version").fetchone()[0] != LEDGER_VERSION:
            db.close()
            raise LimitsUnavailable("The spending ledger has an unknown version, so paid models are paused.")
        return db
    except sqlite3.Error as exc:
        raise LimitsUnavailable(f"The spending ledger can't be read ({exc}), so paid models are paused.") from exc


def measure(messages: list[dict], tools: list[dict] | None) -> tuple[int, int]:
    """``(bytes of text, images)`` in a request. Raises when a part's size can't be judged."""
    images = 0
    plain = []
    for m in messages:
        content = m.get("content")
        if isinstance(content, list):
            kept = []
            for part in content:
                kind = part.get("type") if isinstance(part, dict) else None
                if kind == "image_url":
                    images += 1
                elif kind == "text":
                    kept.append(part)
                else:
                    raise LimitsUnavailable(f"A message part of type {kind} has no known size, so it isn't sent.")
            m = {**m, "content": kept}
        plain.append(m)
    # ensure_ascii off: an escaped letter would count as six bytes
    return len(json.dumps([plain, tools or []], ensure_ascii=False, default=str).encode()), images


class CallLimits:
    def __init__(self, cfg: LimitsConfig):
        self.cfg = cfg

    def limit_for(self, model: str) -> ModelLimit:
        limit = self.cfg.models.get(model)
        if limit is None:
            raise LimitsUnavailable(f"{model} is not on the list of allowed paid models (models.limits), so nothing was sent.")
        return limit

    def reserve(
        self, model: str, role: str, messages: list[dict], tools: list[dict] | None, *, purpose: str, component: str,
        automatic: bool,
    ) -> Ticket:
        """Check every limit and set the call's highest possible cost aside, or raise ``BudgetReached``."""
        limit = self.limit_for(model)
        size, images = measure(messages, tools)
        estimated = int(size / self.cfg.bytes_per_token) + images * IMAGE_TOKENS
        if estimated > limit.max_input_tokens:
            raise RequestTooLong(
                f"This request is about {estimated:,} tokens long; {model} may read {limit.max_input_tokens:,} per call. "
                "That is your own limit for one request, not the monthly budget. Shorten the message or start a new chat."
            )
        most_input = size + images * IMAGE_TOKENS + OVERHEAD_TOKENS
        reserved = (most_input * max(limit.input_usd, limit.cache_write_usd) + limit.max_output_tokens * limit.output_usd) / 1e6
        now = datetime.now().astimezone()
        month, day = now.strftime("%Y-%m"), now.strftime("%Y-%m-%d")
        env = self.cfg.environment
        with closing(_open(ledger_path(self.cfg))) as db:
            try:
                db.execute("BEGIN IMMEDIATE")  # checks and reservation are one step for every process
                spent = db.execute("SELECT COALESCE(SUM(COALESCE(cost_usd, reserved_usd)), 0) FROM calls WHERE month = ?", (month,)).fetchone()[0]
                if spent + reserved > self.cfg.monthly_usd:
                    raise BudgetReached(
                        f"${spent:.2f} of ${self.cfg.monthly_usd:.2f} is used or set aside this month, and this call could "
                        f"cost up to ${reserved:.2f}, so it wasn't sent."
                    )
                if automatic:
                    n = db.execute("SELECT COUNT(*) FROM calls WHERE day = ? AND model = ? AND automatic = 1", (day, model)).fetchone()[0]
                    if n >= limit.daily_automatic_calls:
                        raise DailyLimitReached(f"{model} has made its {n} automatic calls for today.")
                if env != "live":
                    self._check_test_share(db, limit, model, month, day, reserved, automatic)
                number = db.execute(
                    "INSERT INTO calls(month, day, started_at, environment, model, role, purpose, component, automatic,"
                    " estimated, reserved_usd) VALUES(?,?,?,?,?,?,?,?,?,?,?) RETURNING id",
                    (month, day, now.isoformat(timespec="seconds"), env, model, role, purpose, component, int(automatic),
                     estimated, reserved),
                ).fetchone()[0]
                db.execute("COMMIT")
            except sqlite3.Error as exc:
                raise LimitsUnavailable(f"The spending ledger can't be written ({exc}), so paid models are paused.") from exc
        return Ticket(int(number), model, limit, reserved, time.monotonic())

    def planned_call_refused(self, model: str) -> str:
        """Why an automatic call would not be sent today, before anything is gathered for it. "" when one is left."""
        limit, day = self.limit_for(model), datetime.now().astimezone().strftime("%Y-%m-%d")
        try:
            with closing(_open(ledger_path(self.cfg))) as db:
                n = db.execute("SELECT COUNT(*) FROM calls WHERE day = ? AND model = ? AND automatic = 1", (day, model)).fetchone()[0]
        except sqlite3.Error as exc:
            raise LimitsUnavailable(f"The spending ledger can't be read ({exc}), so paid models are paused.") from exc
        return f"{model} has made its {n} automatic calls for today." if n >= limit.daily_automatic_calls else ""

    def _check_test_share(self, db: sqlite3.Connection, limit: ModelLimit, model: str, month: str, day: str, reserved: float, automatic: bool) -> None:
        """Tests count toward the same totals as live use, but only up to a share of their own, so they never take a
        planned live call away."""
        tests = "FROM calls WHERE environment != 'live' AND"
        spent = db.execute(f"SELECT COALESCE(SUM(COALESCE(cost_usd, reserved_usd)), 0) {tests} month = ?", (month,)).fetchone()[0]
        if spent + reserved > self.cfg.monthly_test_usd:
            raise BudgetReached(
                f"test setups may spend ${self.cfg.monthly_test_usd:.2f} a month (models.limits.monthly_test_usd); ${spent:.2f} is used "
                f"and this call could cost up to ${reserved:.2f}, so it wasn't sent."
            )
        n = db.execute(f"SELECT COUNT(*) {tests} day = ?", (day,)).fetchone()[0]
        if n >= self.cfg.daily_test_calls:
            raise DailyLimitReached(f"The {n} test calls for today are used up.")
        if automatic:
            n = db.execute(f"SELECT COUNT(*) {tests} day = ? AND model = ? AND automatic = 1", (day, model)).fetchone()[0]
            if n >= limit.daily_test_automatic_calls:
                raise DailyLimitReached(f"The other automatic calls of {model} are kept for live use today.")

    def settle(self, ticket: Ticket, usage: dict | None) -> float:
        """Replace the reservation with the real cost. Without token counts the reservation stays."""
        limit, usage = ticket.limit, usage or {}
        ticket.done = True
        if not usage.get("prompt_tokens"):
            self._finish(ticket, "ok", None, {}, "no token counts")
            return ticket.reserved_usd
        read, write = int(usage.get("cache_read") or 0), int(usage.get("cache_write") or 0)
        fresh, out = max(0, int(usage["prompt_tokens"]) - read - write), int(usage.get("completion_tokens") or 0)
        cost = (fresh * limit.input_usd + read * limit.cache_read_usd + write * limit.cache_write_usd + out * limit.output_usd) / 1e6
        if usage["prompt_tokens"] > limit.max_input_tokens:
            log.error("%s read %d tokens, over its limit of %d: lower models.limits.bytes_per_token",
                      ticket.model, usage["prompt_tokens"], limit.max_input_tokens)
        self._finish(ticket, "ok", cost, {"input": fresh, "output": out, "cache_read": read, "cache_write": write}, None)
        return cost

    def fail(self, ticket: Ticket, exc: BaseException | None) -> None:
        """A call that didn't finish. Free only when the provider refused it; anything else may have been billed."""
        if ticket.done:
            return
        ticket.done = True
        refused = getattr(exc, "status_code", None) in {400, 401, 403, 404, 413, 422, 429}
        self._finish(ticket, "error", 0.0 if refused else None, {}, type(exc).__name__ if exc else "stopped")

    def _finish(self, ticket: Ticket, status: str, cost: float | None, tokens: dict[str, int], error: str | None) -> None:
        try:
            with closing(_open(ledger_path(self.cfg))) as db:
                db.execute(
                    "UPDATE calls SET status = ?, cost_usd = ?, input = ?, output = ?, cache_read = ?, cache_write = ?,"
                    " duration_ms = ?, error = ? WHERE id = ?",
                    (status, cost, tokens.get("input"), tokens.get("output"), tokens.get("cache_read"),
                     tokens.get("cache_write"), int((time.monotonic() - ticket.started) * 1000), error, ticket.id),
                )
        except (BudgetReached, sqlite3.Error):  # the reservation stays, so nothing is undercounted
            log.exception("could not settle model call %d", ticket.id)

    def usage(self, first_day: str) -> list[dict[str, Any]]:
        """Calls, tokens and cost for each model since that day."""
        keys = ("model", "environment", "automatic", "calls", "input", "output", "cache_read", "cache_write", "unfinished", "usd")
        with closing(_open(ledger_path(self.cfg))) as db:
            rows = db.execute(
                "SELECT model, environment, automatic, COUNT(*), COALESCE(SUM(input), 0), COALESCE(SUM(output), 0),"
                " COALESCE(SUM(cache_read), 0), COALESCE(SUM(cache_write), 0), SUM(status != 'ok'),"
                " ROUND(SUM(COALESCE(cost_usd, reserved_usd)), 5) FROM calls WHERE day >= ? GROUP BY 1, 2, 3", (first_day,)
            ).fetchall()
        return [dict(zip(keys, r, strict=True)) for r in rows]

    def report(self) -> dict[str, Any]:
        now = datetime.now().astimezone()
        with closing(_open(ledger_path(self.cfg))) as db:
            spent = db.execute("SELECT COALESCE(SUM(COALESCE(cost_usd, reserved_usd)), 0) FROM calls WHERE month = ?", (now.strftime("%Y-%m"),)).fetchone()[0]
            rows = db.execute(
                "SELECT model, environment, automatic, COUNT(*), COALESCE(SUM(input), 0), COALESCE(SUM(output), 0),"
                " COALESCE(SUM(cache_read), 0), COALESCE(SUM(cache_write), 0), SUM(status != 'ok'),"
                " SUM(COALESCE(cost_usd, reserved_usd)) FROM calls WHERE day = ? GROUP BY 1, 2, 3", (now.strftime("%Y-%m-%d"),)
            ).fetchall()
        keys = ("model", "environment", "automatic", "calls", "input", "output", "cache_read", "cache_write", "unfinished", "usd")
        return {"month_usd": round(spent, 4), "monthly_limit_usd": self.cfg.monthly_usd,
                "today": [dict(zip(keys, r, strict=True)) for r in rows]}

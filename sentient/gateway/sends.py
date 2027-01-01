"""A message the user sends is carried out once, however often it arrives.

The window gives every message an id of its own (``op``) and keeps it when it sends the message again: after a lost
connection, over the other way in, or from a phone that was out of reach. The engine writes the id down before it does
anything, so the second copy only gets told what became of the first, also after a restart. A message that waited for
long isn't carried out until the user says so once more: what was right then may not be right now."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

KEPT_DAYS = 30
LATE_S = 600
OP_CHARS = 80
TABLE = """CREATE TABLE IF NOT EXISTS chat_sends (
    op          TEXT PRIMARY KEY,
    session_id  TEXT,
    state       TEXT NOT NULL,  -- running | done | failed | stopped | cut (the engine ended meanwhile) | steered
    at          TEXT NOT NULL
)"""

Send = Callable[[dict], Awaitable[None]]


class Sends:
    def __init__(self, store: Any) -> None:
        self.store = store
        self._ready, self._making = False, asyncio.Lock()
        self._watching: dict[str, set[Send]] = {}
        self._asked: dict[str, dict[str, dict]] = {}  # op: the approval requests its turn sent, by id

    async def _table(self) -> None:
        async with self._making:
            if self._ready:
                return
            await self.store.execute(TABLE)
            await self.store.execute("UPDATE chat_sends SET state = 'cut' WHERE state = 'running'")
            await self.store.execute("DELETE FROM chat_sends WHERE at < ?", ((datetime.now(UTC) - timedelta(days=KEPT_DAYS)).isoformat(),))
            self._ready = True

    async def refused(self, op: str, *, waited_s: float = 0, confirmed: bool = False) -> dict | None:
        """None: this is the first time, go ahead. Otherwise ``{op, state, session_id}`` to tell the window instead."""
        if not op:
            return None
        await self._table()
        if waited_s > LATE_S and not confirmed and await self._row(op) is None:
            return {"type": "send_known", "op": op, "state": "late", "session_id": None}
        done = await self.store.execute("INSERT OR IGNORE INTO chat_sends (op, state, at) VALUES (?, 'running', ?)", (op, datetime.now(UTC).isoformat()))
        return None if done.rowcount else await self.known(op)

    async def _row(self, op: str) -> Any:
        return await self.store.fetchone("SELECT session_id, state FROM chat_sends WHERE op = ?", (op,))

    async def known(self, op: str) -> dict:
        await self._table()
        row = await self._row(op)
        return {"type": "send_known", "op": op, "state": row["state"] if row else "unknown", "session_id": row["session_id"] if row else None}

    async def note(self, op: str, session_id: str, state: str = "running") -> None:
        if op:
            await self.store.execute("UPDATE chat_sends SET session_id = ?, state = ? WHERE op = ?", (session_id, state, op))
        if state != "running":
            self._watching.pop(op, None)
            self._asked.pop(op, None)

    # ------------------------------------------------------------------ a window that came back while the reply runs
    async def watch(self, op: str, send: Send, is_waiting: Callable[[str], bool]) -> None:
        """Send what the running turn says from now on to this connection too, and the approvals it still waits for."""
        self._watching.setdefault(op, set()).add(send)
        for approval_id, event in list(self._asked.get(op, {}).items()):
            if is_waiting(approval_id):
                await send(event)

    async def tell(self, op: str, event: dict, sender: Send) -> None:
        if op and event.get("type") == "approval_request":
            self._asked.setdefault(op, {})[str(event.get("approval_id"))] = event
        for send in {sender, *self._watching.get(op, ())}:
            await send(event)

    def watched(self, op: str) -> bool:
        return bool(self._watching.get(op))

    def left(self, send: Send) -> None:
        for watching in self._watching.values():
            watching.discard(send)


def sends_of(app: Any) -> Sends:
    """The one guard of this engine; both ways in share it."""
    store = app.state.sentient.store
    if app.state.sends is None or app.state.sends.store is not store:
        app.state.sends = Sends(store)
    return app.state.sends


def of(msg: dict) -> tuple[str, float, bool]:
    """``(op, seconds it waited, confirmed by the user)`` of a message as it came in."""
    try:
        waited = float(msg.get("waited_s") or 0)
    except (TypeError, ValueError):
        waited = 0.0
    return str(msg.get("op") or "")[:OP_CHARS], waited, msg.get("confirmed") is True

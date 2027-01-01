"""What a notice rests on: the mails behind it, the open matters, and what has happened with them since."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from typing import Any

from sentient.outgoing.secret_text import mask
from sentient.signals import attachments, readers
from sentient.signals.judge import Message
from sentient.signals.prepare import prepare, subject
from sentient.worklog.readers import Unavailable

THREADS, FILE_CHARS = 2, 6000


class Behind:
    def __init__(self, app: Any) -> None:
        self.app = app

    async def notice(self, notification_id: str) -> dict | None:
        from sentient.signals.service import PRIVATE_SOURCE, SHARED_SOURCE

        row = await self.app.store.fetchone(
            "SELECT n.id, n.body, n.created_at, s.item_id FROM notifications n JOIN proactive_suggestions s ON s.notification_id = n.id"
            " WHERE n.id = ? AND s.source IN (?,?)", (notification_id, PRIVATE_SOURCE, SHARED_SOURCE))
        return dict(row) if row else None

    async def _about(self, item: str) -> tuple[list[str], list[dict]]:
        """``(mail conversations, matters)`` a notice speaks of."""
        store, (kind, _, rest) = self.app.store, item.partition(":")
        if kind == "closing":
            row = await store.fetchone("SELECT key, ref FROM signal_closings WHERE id = ?", (rest,))
            names = [row["key"], row["ref"] or ""] if row else []
        elif kind == "link":
            names = rest.split("|")
        elif kind == "meeting":
            row = await store.fetchone("SELECT title, people FROM signal_meetings WHERE id = ?", (rest,))
            return self._mails(await prepare(self.app, row["title"], json.loads(row["people"])) if row else None)
        elif kind == "work":
            return self._mails(await prepare(self.app, rest))
        else:
            names = [item]
        duties = [dict(r) for n in names if (r := await store.fetchone("SELECT * FROM signals WHERE key = ?", (n,)))]
        return list(dict.fromkeys(":".join(n.split(":")[:2]) for n in names if n.startswith("mail:"))), duties

    @staticmethod
    def _mails(about: Any) -> tuple[list[str], list[dict]]:
        duties = [*about.mine, *about.theirs][:8] if about else []
        return list(dict.fromkeys(":".join(d["key"].split(":")[:2]) for d in duties if d["key"].startswith("mail:")))[:THREADS], duties

    async def messages(self, notification_id: str) -> list[Message]:
        """The mails behind a notice, oldest first. Read-only: nothing is marked as read."""
        row = await self.notice(notification_id)
        keys, _ = await self._about(row["item_id"]) if row else ([], [])
        return sorted([m for key in keys for m in await self.conversation(key)], key=lambda m: m.at)

    async def conversation(self, key: str) -> list[Message]:
        """One mail conversation with the words of its files. Empty when no account holds it any more."""
        name, away = self.app.config.assistant.user_name or "the user", None
        for box in self.app.signals.mailboxes():
            try:
                found = await asyncio.to_thread(readers.one_mail, box, key, name)
            except Unavailable as exc:
                away = exc
                continue
            if found is not None:
                if self.app.config.signals.read_attachments:
                    await attachments.attach(self.app, found, datetime.now(UTC), FILE_CHARS)
                for m in found.messages:
                    m.text = mask(m.text)
                return found.messages
        if away is not None:
            raise away
        return []

    async def told(self, notification_id: str) -> dict | None:
        """Everything about a notice for a model: its words, how each matter stands today, and the mails themselves."""
        row = await self.notice(notification_id)
        if row is None:
            return None
        keys, duties = await self._about(row["item_id"])
        out: dict[str, Any] = {"notice": mask(row["body"]), "sent": row["created_at"], "matters": [self._stands(d) for d in duties]}
        try:
            out["mails"] = [written(await self.conversation(k)) for k in keys]
        except Unavailable as exc:
            out["mails_unavailable"] = str(exc)
        return out

    @staticmethod
    def _stands(d: dict) -> dict:
        return {k: v for k, v in {
            "key": d["key"], "what": subject(d), "quote": d["quote"], "who_acts": "the user" if d["owner"] == "me" else "somebody else", "since": (d["since"] or "")[:10], "due": d["due_at"],
            "open": not d["closed_at"], "closed": d["closed_at"], "closed_because": d["proof"] if d["closed_at"] else None}.items() if v not in (None, "")}


def written(messages: list[Message]) -> dict:
    """A mail conversation as plain data, and who wrote last: the answer to "did I reply?" is a fact, not a reading."""
    mine, theirs = (max((m.at for m in messages if m.mine is side), default="") for side in (True, False))
    return {"messages": [{"from": m.who, "by_the_user": m.mine, "to": m.to, "at": m.at, "text": m.text,
                          **({"files": [{"name": n, "text": mask(t)} for n, t in m.attached]} if m.attached else {})} for m in messages],
            "user_last_wrote": mine or None, "others_last_wrote": theirs or None,
            "user_answered_the_last_message": bool(mine and mine > theirs) if theirs else None}

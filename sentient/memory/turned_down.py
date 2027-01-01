"""What the user deleted, turned down or corrected isn't learned again from what it was learned from.

Only fingerprints are kept, never the words: a keyed hash of each meaningful word and of each piece of evidence. They tell
whether a new memory says the same, and can't be read back as text. The user's own later word always wins: what they add,
confirm or say again lifts it. Deterministic, no model."""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
from typing import Any

from sentient.store.db import new_id, now_iso

SAME = 0.7  # share of words two sentences have in common, as in the user model
ALIKE = 0.3  # enough when the evidence is the same too: another wording of it
STEM = 6  # endings differ ("raporları", "raporlar"), the start of a word doesn't
MOST = 2000
KEY_META = "memory.turned_down_key"
TABLE = """CREATE TABLE IF NOT EXISTS memory_turned_down (
    id    TEXT PRIMARY KEY,
    words TEXT NOT NULL,  -- JSON: hashes of the words
    refs  TEXT NOT NULL,  -- JSON: hashes of the evidence it rested on
    at    TEXT NOT NULL
)"""
_COMMON = frozenset(["the", "and", "for", "are", "was", "were", "you", "your", "its", "this", "that", "with", "from", "about", "has", "have", "not", "user", "bir", "ile", "için", "ama", "gibi", "daha"])


def _words(text: str, name: str) -> set[str]:
    own = {w.casefold() for w in re.findall(r"\w+", name or "")}
    found = (w.casefold() for w in re.findall(r"\w+", text or ""))
    return {w[:STEM] for w in found if len(w) > 2 and w not in _COMMON and w not in own and w.removesuffix("s") not in own}


def _refs(evidence: list[dict] | None) -> set[str]:
    return {json.dumps([e.get("kind"), str(e.get("ref")), str(e.get("quote") or "")[:160]], ensure_ascii=False)
            for e in evidence or [] if isinstance(e, dict) and e.get("ref")}


class TurnedDown:
    def __init__(self, store: Any, user_name: Any) -> None:
        self.store, self.user_name = store, user_name

    async def _key(self) -> bytes:
        await self.store.execute(TABLE)
        if not (key := await self.store.get_meta(KEY_META)):
            await self.store.set_meta(KEY_META, key := secrets.token_hex(16))
        return key.encode()

    @staticmethod
    def _hashed(parts: set[str], key: bytes) -> set[str]:
        return {hmac.new(key, p.encode(), hashlib.sha256).hexdigest()[:12] for p in parts}

    async def add(self, text: str, evidence: list[dict] | None = None) -> None:
        key = await self._key()
        if words := self._hashed(_words(text, self.user_name()), key):
            await self.store.execute("INSERT INTO memory_turned_down(id, words, refs, at) VALUES(?,?,?,?)", (
                new_id(), json.dumps(sorted(words)), json.dumps(sorted(self._hashed(_refs(evidence), key))), now_iso()))
            await self.store.execute(
                "DELETE FROM memory_turned_down WHERE id NOT IN (SELECT id FROM memory_turned_down ORDER BY at DESC LIMIT ?)", (MOST,))

    async def _hits(self, text: str, evidence: list[dict] | None = None) -> list[tuple[str, str]]:
        key = await self._key()
        words, refs = self._hashed(_words(text, self.user_name()), key), self._hashed(_refs(evidence), key)
        out = []
        for r in await self.store.fetchall("SELECT id, words, refs, at FROM memory_turned_down") if words else []:
            old = set(json.loads(r["words"]))
            share = len(words & old) / len(words | old)
            if share >= SAME or (share >= ALIKE and refs and refs <= set(json.loads(r["refs"]))):
                out.append((r["id"], r["at"]))
        return out

    async def since(self, text: str, evidence: list[dict] | None = None) -> str | None:
        """When the user took away what ``text`` says; None when they never did."""
        return max((at for _, at in await self._hits(text, evidence)), default=None)

    async def lift(self, text: str) -> None:
        """The user says it themselves now."""
        for one, _ in await self._hits(text):
            await self.store.execute("DELETE FROM memory_turned_down WHERE id = ?", (one,))

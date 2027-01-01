"""Everything one request holds, looked through before it leaves this computer.

Texts go through ``secret_text.mask``. A picture is read on this computer first (tesseract) and stays here when a secret
can be read in it, or when nobody could look. Other files are never sent as files. Any failure stops the request."""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import re
from functools import lru_cache
from typing import Any

from sentient.outgoing.secret_text import mask
from sentient.worklog import readers

_ID = re.compile(r"(?:^|_)(?:id|uid|uuid|hash|sha|etag|cursor|place|handle|open)s?$|(?<=[a-z])(?:Id|ID|Uid|Hash|Token)s?$")
_SECRET_NAME = re.compile(r"passw|parola|şifre|sifre|kennwort|passphrase|secret|api_?key|private_?key|access_?token|refresh_?token|authorization|cookie|credential", re.IGNORECASE)
HELD_BACK = "[Picture not sent: {why}. Tell the user so when it matters.]"


def screen(config: Any, messages: list[dict], tools: list[dict] | None = None) -> tuple[list[dict], list[dict] | None]:
    """``(messages, tools)`` as they may be sent. Raises when a secret file can't be read or anything else goes wrong."""
    if config.worklog.secret_files:
        readers.learn_secrets(config.worklog.secret_files)
    known = readers._known
    return [_message(m, known) for m in messages], [_described(t, known) for t in tools] if tools else tools


def _message(m: dict, known: tuple[str, ...]) -> dict:
    out = dict(m)  # the model's own signed thoughts are left as they are: it wrote them, and a changed one is refused
    content = m.get("content")
    if isinstance(content, str):
        out["content"] = _text(content, known)
    elif isinstance(content, list):
        out["content"] = [_part(p, known) for p in content]
    if calls := m.get("tool_calls"):
        out["tool_calls"] = [_call(c, known) for c in calls]
    return out


def _call(call: Any, known: tuple[str, ...]) -> Any:
    function = call.get("function") if isinstance(call, dict) else None
    if not function or not isinstance(function.get("arguments"), str):
        return call
    return {**call, "function": {**function, "arguments": _text(function["arguments"], known)}}


def _described(tool: Any, known: tuple[str, ...]) -> Any:
    """A tool's texts hold no more than a secret value somebody wrote into them; its names stay, the model calls them."""
    if not known:
        return tool
    raw = json.dumps(tool, ensure_ascii=False)
    return json.loads(raw, object_hook=lambda o: {k: _plain(v, known) for k, v in o.items()}) if any(v in raw for v in known) else tool


def _plain(value: Any, known: tuple[str, ...]) -> Any:
    if isinstance(value, str):
        for secret in known:
            value = value.replace(secret, "[hidden]")
    return value


def _part(part: Any, known: tuple[str, ...]) -> Any:
    if isinstance(part, str):
        return _text(part, known)
    if not isinstance(part, dict):
        raise TypeError("a part of a message that nobody can look through")
    kind = part.get("type")
    if kind == "text":
        return {**part, "text": _text(part.get("text") or "", known)}
    if kind in ("thinking", "redacted_thinking"):
        return part
    if kind in ("image_url", "image"):
        return _picture(part, known)
    return {"type": "text", "text": "[A file was not sent: only its words may go.]"}


@lru_cache(maxsize=2048)  # the same history goes out again with every round of an answer
def _text(text: str, known: tuple[str, ...]) -> str:
    """One text. JSON is looked through value by value: a secret ends where its value ends, and the JSON stays whole."""
    if text[:1] in "{[" and text[-1:] in "}]":
        try:
            held = json.loads(text)
        except ValueError:
            return mask(text)
        clean = _value(held)
        return text if clean == held else json.dumps(clean, ensure_ascii=False)
    return mask(text)


def _value(value: Any, name: str = "") -> Any:
    if isinstance(value, dict):
        return {(mask(k) if isinstance(k, str) else k): _value(v, str(k)) for k, v in value.items()}
    if isinstance(value, list):
        return [_value(v, name) for v in value]
    if isinstance(value, str):
        if len(value) >= 4 and " " not in value and _SECRET_NAME.search(name) and not _ID.search(name):
            return "[hidden]"
        return mask(value, random=not _ID.search(name))
    return value


def _picture(part: dict, known: tuple[str, ...]) -> dict:
    url = (part.get("image_url") or {}).get("url") if part.get("type") == "image_url" else ""
    found = re.match(r"data:(image/[\w.+-]+);base64,", url or "")
    if not found:
        return {"type": "text", "text": HELD_BACK.format(why="it couldn't be looked through on this computer")}
    try:
        data = base64.b64decode(url[found.end():], validate=True)
    except (binascii.Error, ValueError):
        return {"type": "text", "text": HELD_BACK.format(why="it is damaged")}
    why, words = _seen(hashlib.sha256(data).hexdigest(), found[1], known, _Data(data))
    if not why:
        return part
    return {"type": "text", "text": HELD_BACK.format(why=why) + (f"\nIts words without secrets:\n{words}" if words else "")}


class _Data:
    """A picture's bytes, which its hash already stands for in the cache."""

    def __init__(self, data: bytes):
        self.data = data

    def __eq__(self, other: object) -> bool:
        return isinstance(other, _Data)

    def __hash__(self) -> int:
        return 0


@lru_cache(maxsize=256)
def _seen(_key: str, kind: str, _known: tuple[str, ...], held: _Data) -> tuple[str, str]:
    from sentient.signals.attachments import words

    text, failed = words(f"picture.{kind.split('/')[1].split('+')[0].replace('jpeg', 'jpg')}", held.data)
    if failed:
        return "no program on this computer could read it first", ""
    clean = mask(text)
    return ("a password, key or code can be read in it", clean[:4000]) if clean != text else ("", "")

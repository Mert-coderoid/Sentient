"""Shorter forms of a tool result that stay readable: whole entries with their sources, never half a JSON text.

Cutting a result after N characters loses the end of the JSON, the file or day an entry came from, and the marker that ends
outside content. Here long texts inside the entries are clipped first, then whole entries go from the end of a list (tools
put the best or newest first) and are counted. No model is called."""

from __future__ import annotations

import json
from typing import Any

from sentient.agent.prompt import body_length, remark

CLIPS = (1200, 600, 300)  # longest text inside an entry, tried in this order
LAST_CLIP = 120
KEEP_ENTRIES = 3  # rather clip harder than show fewer
SHORT_NOTE = "\n\n[Result shortened]"
ROOM_FOR_NOTE = 1500  # with many short excerpts the note would take the place of the evidence
SAME_ENTRY_CHARS = 80  # a shorter entry says too little to be called a repeat
NOTE = "\n\n[Result shortened. For the rest, call the tool again with a narrower question.]"


SCORES = {"similarity"}  # how well an entry fits the search; every other number, whole or not, is content


def dump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


def _same(value: Any) -> str:
    """Equal for equal content, whatever the order of the fields and however well it fitted the search."""
    if isinstance(value, dict):
        value = {k: v for k, v in value.items() if k not in SCORES}
    return json.dumps(value, ensure_ascii=False, default=str, sort_keys=True)


def _clip(value: Any, chars: int) -> Any:
    if isinstance(value, str):
        if len(value) <= chars:
            return value
        head = value[:chars]
        space = head.rfind(" ")
        return (head[:space] if space > chars * 0.7 else head).rstrip() + "…"
    if isinstance(value, list):
        return [_clip(v, chars) for v in value]
    if isinstance(value, dict):
        return {k: _clip(v, chars) for k, v in value.items()}
    return value


def _lists(value: Any) -> dict[str, list]:
    """The lists of entries in a result: the result itself or the lists right under it."""
    if isinstance(value, list):
        return {"": value}
    return {k: v for k, v in value.items() if isinstance(v, list)} if isinstance(value, dict) else {}


def _lean(entry: Any) -> Any:
    """An entry without empty fields, search scores, and the end of a path that another field holds in full."""
    if not isinstance(entry, dict):
        return entry
    paths = [v for v in entry.values() if isinstance(v, str) and "/" in v]
    return {
        k: v for k, v in entry.items()
        if k not in SCORES and v not in (None, "", [], {})
        and not (isinstance(v, str) and any(p.endswith("/" + v.lstrip("/")) and len(p) > len(v) for p in paths))
    }


def whole_entries(value: Any, chars: int) -> str | None:
    """``value`` as JSON of at most ``chars`` characters, or None when it has no entries to choose from."""
    lists = _lists(value)
    if not any(lists.values()):
        return None
    lean = {k: [_lean(e) for e in v] for k, v in lists.items()}
    value = lean[""] if isinstance(value, list) else {**value, **lean}
    for clip in CLIPS:
        text = dump(_clip(value, clip))
        if len(text) <= chars:
            return text
    total = sum(map(len, _lists(value).values()))
    for clip in (CLIPS[-1], LAST_CLIP):
        short = _clip(value, clip)
        kept = {k: list(v) for k, v in _lists(short).items()}
        sizes = {k: [len(dump(e)) + 2 for e in v] for k, v in kept.items()}
        size, dropped = len(dump(short)), dict.fromkeys(kept, 0)
        while size > chars - 40 - 24 * sum(1 for n in dropped.values() if n) and any(sizes.values()):
            biggest = max(sizes, key=lambda k: sum(sizes[k]))
            size -= sizes[biggest].pop()
            kept[biggest].pop()
            dropped[biggest] += 1
        left = {k: n for k, n in dropped.items() if n}
        text = dump([*kept[""], {"not_shown": left[""]}] if "" in left else {**short, **kept, "not_shown": left} if left else short)
        if len(text) <= chars and (sum(map(len, kept.values())) >= min(KEEP_ENTRIES, total) or clip == LAST_CLIP):
            return text
    return None


def _ends(text: str, chars: int) -> str:
    """Beginning and end of a plain text: commands and logs say what matters at the end."""
    left = len(text) - chars
    return f"{text[: chars * 2 // 3].rstrip()}\n[... {left} characters left out ...]\n{text[len(text) - chars // 3 :].lstrip()}"


def _body(text: str, chars: int) -> str:
    if len(text) <= chars:
        return text
    try:
        value = json.loads(text)
    except ValueError:
        return _ends(text, chars)
    if isinstance(value, dict | list) and (short := whole_entries(value, chars)) is not None:
        return short
    if isinstance(value, dict) and len(short := dump(_clip(value, max(80, chars // max(1, 2 * len(value)))))) <= chars:
        return short
    # still JSON for a text result: real line breaks near the end are how the engine's own note is told apart
    return dump(_ends(value, chars * 9 // 10)) if isinstance(value, str) else _ends(text, chars)


def excerpt(content: str, chars: int) -> str:
    """A tool message in about ``chars`` characters. Its outside-content marks and the note about the saved full text stay."""
    if len(content) <= chars:
        return content
    extra = max(0, len(content) - body_length(content))
    note = NOTE if chars > ROOM_FOR_NOTE else SHORT_NOTE
    return remark(content, lambda body: _body(body, max(80, chars - extra - len(note))), note)


def without_repeats(contents: list[str]) -> list[str]:
    """Tool messages, oldest first, without what a later one says again: overlapping days, the same note found twice."""
    seen_whole: set[str] = set()
    seen: set[str] = set()
    out: list[str] = []

    def change(body: str) -> str:
        if len(body) <= SAME_ENTRY_CHARS:
            return body
        try:
            value = json.loads(body)
        except ValueError:
            value = None
        whole = body if value is None else _same(value)
        if whole in seen_whole:
            return dump({"repeated": "a later result says exactly this"})
        seen_whole.add(whole)
        gone: dict[str, int] = {}
        kept: dict[str, list] = {}
        new: set[str] = set()
        for key, entries in _lists(value).items():
            kept[key] = []
            for entry in entries:
                mark = _same(entry)
                if len(mark) > SAME_ENTRY_CHARS and mark in seen:
                    gone[key] = gone.get(key, 0) + 1
                else:
                    new.add(mark)
                    kept[key].append(entry)
        seen.update(new)
        if not gone:
            return body
        return dump([*kept[""], {"in_a_later_result": gone[""]}] if "" in gone else {**value, **kept, "in_a_later_result": gone})

    for content in reversed(contents):
        out.append(remark(content, change))
    return out[::-1]


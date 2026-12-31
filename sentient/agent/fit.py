"""Keep a request inside the most a paid model may read per call (``models.limits``), without a model call.

The limit refuses a call that is too long, so without this a chat stops in the middle of a task. The saved chat is never
changed: every request is built again from all of it. When it doesn't fit, what matters least goes first:

1. entries a later result says again (always, also when it fits);
2. results of earlier answers, then the oldest turns, down to a share of the room;
3. the oldest look-ups of this answer become one line, until each result left has room for an entry or two;
4. the results left share the room, whole entries with their sources; those the model hasn't read get at least half.

The system prompt, the tools and the question being answered always stay. Only when those don't fit does the limit refuse."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import NamedTuple

from sentient.agent.excerpt import excerpt, without_repeats
from sentient.llm.limits import IMAGE_TOKENS, measure

SPARE = 0.97
HISTORY_SHARE = 0.25  # of what system prompt and tools leave: earlier turns, while this answer has results to read
FRESH_SHARE = 0.55  # of the room for results: those the model hasn't read, the rest is for what it found before
EARLIER_CHARS = 600
MIN_EXCERPT = 500  # bytes, one or two entries with their source; with less for each, the oldest look-ups go first
SMALL = 200  # characters; a result this short stays as it is
LEFT_OUT = "[Earlier messages of this chat are left out here because they don't fit. Search the chat history when they matter.]"
CLEARED = "[cleared to make room: {n} characters]"
DONE = "[cleared to make room: {n} characters. The call was carried out, don't make it again]"
EARLIER = "[Look-ups already made for this answer; their results are cleared to make room: {calls}]"
CARRIED_OUT = "[Already carried out for this answer, don't make these calls again: {calls}]"
TIGHT = ("\n\n[Result note: the room for this answer is used up, so earlier results above are shortened. Answer from what you "
         "have and say what is missing; look up only what the answer can't do without.]")


def text_bytes(text: str) -> int:
    return len(json.dumps(text, ensure_ascii=False).encode())


class Fitted(NamedTuple):
    messages: list[dict]
    tight: bool = False  # results of the answer being written had to be shortened


def fit(
    messages: list[dict], tools: list[dict] | None, max_tokens: int, bytes_per_token: float, *, turn: int | None = None,
    repeatable: Callable[[str], bool] = lambda name: True,
) -> Fitted:
    """``messages``, or a shorter copy estimated to stay under ``max_tokens``. ``turn`` is where the message being answered
    stands (default: the last one of the user). ``repeatable`` says whether a tool may simply be called again."""
    room = max_tokens * SPARE * bytes_per_token

    def left(now: list[dict]) -> float:
        size, images = measure(now, tools)
        return room - size - images * IMAGE_TOKENS * bytes_per_token

    def size_of(part: list[dict]) -> float:
        return left([]) - left(part)

    results = [i for i, m in enumerate(messages) if m.get("role") == "tool" and isinstance(m.get("content"), str)]
    out = list(messages)
    for i, content in zip(results, without_repeats([messages[i]["content"] for i in results]), strict=True):
        if content != messages[i]["content"]:
            out[i] = {**messages[i], "content": content}
    if left(out) >= 0:
        return Fitted(messages if out == messages else out)

    if turn is None:
        turn = next((i for i in range(len(out) - 1, -1, -1) if out[i].get("role") == "user"), 0)
    newest = next((i for i in range(len(out) - 1, turn, -1) if out[i].get("role") == "assistant"), len(out))
    read, fresh = [i for i in results if turn < i < newest], [i for i in results if i > newest]

    def stub(i: int) -> dict:
        m = out[i]
        if len(m["content"]) <= SMALL:
            return m
        text = (CLEARED if repeatable(str(m.get("name") or "")) else DONE).format(n=len(m["content"]))
        return {**m, "content": text}  # the engine's own words: nothing of an outside text is left to mark

    # results of earlier answers, then the oldest turns
    for i in [i for i in results if i < turn]:
        out[i] = stub(i)
        if left(out) >= 0:
            return Fitted(out)
    first = next((i for i, m in enumerate(out) if m.get("role") != "system"), 0)
    base = left(out[:first])
    allowed = max(base * HISTORY_SHARE, base - size_of(out[turn:]))
    cut = 0
    for start in [first, *(i for i in range(first + 1, turn) if out[i].get("role") == "user"), turn]:
        # whole turns, so a result never stands without its call
        head = [{"role": "user", "content": LEFT_OUT}] if start > first else []
        if size_of([*head, *out[start:turn]]) <= allowed or start >= turn:
            out, cut = [*out[:first], *head, *out[start:]], start - first - len(head)
            break
    if left(out) >= 0:
        return Fitted(out)
    turn, read, fresh = turn - cut, [i - cut for i in read], [i - cut for i in fresh]

    def share(which: list[int], part: float = 1.0) -> list[dict] | None:
        """``out`` with these results shortened to (a part of) what the rest leaves, the newest first when there is little."""
        bare = list(out)
        for i in which:
            bare[i] = stub(i)
        free = left(bare)
        if free < 0:
            return None
        most, free = free * (1 - part), free * part
        for _ in range(6):
            now, pot = list(bare), free
            shown = sorted(which)[-max(1, int(pot // MIN_EXCERPT)):]
            shown.sort(key=lambda i: len(out[i]["content"]))  # small ones first: what they don't use goes to the others
            for n, i in enumerate(shown):
                text = out[i]["content"]
                size, before = text_bytes(text), text_bytes(bare[i]["content"])
                fair = pot / (len(shown) - n) + before
                if size > fair:
                    text = excerpt(text, int(len(text) * fair / size))
                now[i] = {**out[i], "content": text}
                pot -= text_bytes(text) - before
            if left(now) >= most:
                return now
            free *= 0.85
        return bare

    def tight(now: list[dict]) -> Fitted:
        last = now[-1]
        if last.get("role") == "tool" and isinstance(last.get("content"), str):
            noted = [*now[:-1], {**last, "content": last["content"] + TIGHT}]
            if left(noted) >= 0:
                now = noted
        return Fitted(now, True)

    # the oldest look-ups of this answer become one line, a round at a time, until each result left can say something
    rounds = [i for i in range(turn + 1, len(out)) if out[i].get("role") == "assistant" and out[i].get("tool_calls")]
    whole, at = out, (read, fresh)
    for k, start in enumerate(rounds):
        gone = whole[turn + 1 : start]
        calls: dict[bool, list[str]] = {True: [], False: []}
        for c in (c["function"] for m in gone for c in m.get("tool_calls") or []):
            calls[bool(repeatable(c["name"]))].append(f"{c['name']}({str(c['arguments'])[:200]})")
        said = [m for m in gone if m.get("role") == "user"]  # what the user added meanwhile
        note = [EARLIER.format(calls=", ".join(calls[True])[-EARLIER_CHARS:])] if calls[True] else []
        note += [CARRIED_OUT.format(calls=", ".join(calls[False]))] if calls[False] else []
        line = [{"role": "user", "content": "\n".join(note)}] if note else []
        out = [*whole[: turn + 1], *said, *line, *whole[start:]] if k else whole
        moved = len(whole) - len(out)
        read, fresh = [i - moved for i in at[0] if i > start], [i - moved for i in at[1]]
        bare = list(out)
        for i in read + fresh:
            bare[i] = stub(i)
        if left(bare) >= sum(min(MIN_EXCERPT, text_bytes(out[i]["content"])) for i in read + fresh):
            break
    if read and fresh:
        full = list(out)
        for i in read:
            out = [*out[:i], stub(i), *out[i + 1 :]]
        room_now = left([m for i, m in enumerate(out) if i not in fresh])
        need = size_of([full[i] for i in read]) - size_of([out[i] for i in read])
        # new results get at least their share, more when the earlier ones don't need theirs
        most = max(room_now * FRESH_SHARE, room_now - need)
        if size_of([out[i] for i in fresh]) > most > 0 and (now := share(fresh, min(1.0, most / room_now))):
            out = now
        out = [full[i] if i in read else m for i, m in enumerate(out)]
    if read and (now := share(read)) is not None:
        return tight(now)
    if left(out) >= 0:
        return tight(out)
    out = [stub(i) if i in read else m for i, m in enumerate(out)]
    if fresh and (now := share(fresh)) is not None:
        return tight(now)
    return Fitted(out, True)

"""Keep a request inside the most a paid model may read per call (``models.limits``). The limit refuses a call that is too
long, so without this a chat stops working in the middle of a task, after a few look-ups or a few dozen messages.

What goes first is what matters least by then: the oldest tool results are shortened (the model can call the tool again),
then the oldest turns are left out. The saved chat is never changed."""

from __future__ import annotations

from sentient.llm.limits import IMAGE_TOKENS, measure

SHORT_CHARS = 600
SPARE = 0.97
SHORTENED = "\n[... shortened to fit. Call the tool again, more precisely, when you need the rest ...]"
LEFT_OUT = "[Earlier messages of this chat are left out here because they don't fit. Search the chat history when they matter.]"


def fit(messages: list[dict], tools: list[dict] | None, max_tokens: int, bytes_per_token: float) -> list[dict]:
    """``messages``, or a shorter copy that is estimated to stay under ``max_tokens``. One that can't be made to fit comes
    back as short as it gets: the limit itself then refuses it."""

    def fits(now: list[dict]) -> bool:
        size, images = measure(now, tools)
        return size / bytes_per_token + images * IMAGE_TOKENS <= max_tokens * SPARE

    if fits(messages):
        return messages
    out = [dict(m) for m in messages]
    results = [i for i, m in enumerate(out) if m.get("role") == "tool" and isinstance(m.get("content"), str)]
    newest = next((i for i in range(len(out) - 1, -1, -1) if out[i].get("role") == "assistant"), len(out))
    for i in [i for i in results if i < newest]:  # those the model has already answered to
        if shorten(out[i], SHORT_CHARS) and fits(out):
            return out
    # whole turns, so a tool result never stands without its call; the turn being answered stays
    starts = [i for i, m in enumerate(out) if m.get("role") == "user"]
    for start in starts[1:]:
        shorter = [*out[:starts[0]], {"role": "user", "content": LEFT_OUT}, *out[start:]]
        if fits(shorter):
            return shorter
    if len(starts) > 1:
        out = [*out[:starts[0]], {"role": "user", "content": LEFT_OUT}, *out[starts[-1]:]]
    for chars in (6000, 3000, 1500, SHORT_CHARS):
        for m in out:
            if m.get("role") == "tool" and isinstance(m.get("content"), str):
                shorten(m, chars)
        if fits(out):
            return out
    return out


def shorten(message: dict, chars: int) -> bool:
    text = message["content"]
    if len(text) <= chars + len(SHORTENED):
        return False
    message["content"] = text[:chars] + SHORTENED
    return True

"""A chat that grows past what a paid model may read per call keeps working, inside that limit."""

from __future__ import annotations

import json

from sentient.agent.fit import LEFT_OUT, fit
from sentient.app import SentientApp
from sentient.config.schema import ModelLimit
from sentient.llm.limits import measure
from tests.conftest import FakeProvider, tool_call


def _turn(n: int, size: int) -> list[dict]:
    return [
        {"role": "user", "content": f"question {n}"},
        {"role": "assistant", "content": None, "tool_calls": [{"id": f"c{n}", "type": "function", "function": {"name": "look", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": f"c{n}", "content": f"result {n} " + "x" * size},
    ]


def _tokens(messages: list[dict]) -> float:
    return measure(messages, [])[0] / 2


def _paired(messages: list[dict]) -> bool:
    calls = {c["id"] for m in messages for c in m.get("tool_calls") or []}
    return calls == {m["tool_call_id"] for m in messages if m["role"] == "tool"}


def test_a_request_that_fits_is_sent_as_it_is():
    messages = [{"role": "system", "content": "s"}, *_turn(1, 100)]
    assert fit(messages, [], 10_000, 2.0) is messages


def test_old_results_go_first_and_the_newest_stays_whole():
    messages = [{"role": "system", "content": "s"}, *_turn(1, 6000), *_turn(2, 6000)]
    before = json.dumps(messages)
    out = fit(messages, [], 4500, 2.0)
    assert _tokens(out) <= 4500 and len(out) == len(messages) and _paired(out)
    assert len(out[3]["content"]) < 800 and out[-1] == messages[-1]
    assert json.dumps(messages) == before  # the saved chat keeps everything


def test_then_whole_old_turns_and_the_current_one_stays():
    messages = [{"role": "system", "content": "s"}, *(m for n in range(30) for m in _turn(n, 500))]
    out = fit(messages, [], 3000, 2.0)
    assert _tokens(out) <= 3000 and _paired(out)
    assert out[0] == messages[0] and out[1]["content"] == LEFT_OUT and out[-3:] == messages[-3:]


def test_one_huge_newest_result_is_shortened_last():
    out = fit([{"role": "system", "content": "s"}, *_turn(1, 40_000)], [], 4000, 2.0)
    assert _tokens(out) <= 4000 and out[-1]["content"].startswith("result 1") and "Call the tool again" in out[-1]["content"]


async def test_the_chat_sends_the_shortened_request(config):
    config.models.limits.enabled = True
    config.models.limits.models = {"fake/primary": ModelLimit(input_usd=1, output_usd=1, cache_read_usd=1, cache_write_usd=1, max_input_tokens=6000, max_output_tokens=500, daily_automatic_calls=1)}
    llm = FakeProvider([[tool_call("current_datetime")], "done"])
    app = SentientApp(config, llm=llm, enable_background=False)
    await app.start()
    try:
        sid = await app.store.create_session()
        for n in range(12):
            await app.store.add_message(sid, "user", f"old question {n} " + "y" * 1500)
            await app.store.add_message(sid, "assistant", "old answer " + "z" * 1500)
        async for _ in app.agent.run_turn(sid, "and now?"):
            pass
        sent = [c["messages"] for c in llm.calls if c.get("tools")]
        assert sent and all(LEFT_OUT in [m.get("content") for m in s] and "and now?" in str(s[-3:]) for s in sent)
    finally:
        await app.stop()

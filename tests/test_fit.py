"""A chat that grows past what a paid model may read per call keeps working, inside that limit."""

from __future__ import annotations

import json

import pytest

from sentient import paths
from sentient.agent.excerpt import excerpt, without_repeats
from sentient.agent.fit import EARLIER, LEFT_OUT, fit
from sentient.agent.loop import ANSWER_NOW
from sentient.agent.prompt import is_marked, mark_outside
from sentient.app import SentientApp
from sentient.config.schema import ModelLimit
from sentient.llm.limits import measure
from sentient.llm.provider import ProviderFailed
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
    assert fit(messages, [], 10_000, 2.0).messages is messages


def test_old_results_go_first_and_the_newest_stays_whole():
    messages = [{"role": "system", "content": "s"}, *_turn(1, 6000), *_turn(2, 6000)]
    before = json.dumps(messages)
    out = fit(messages, [], 4500, 2.0).messages
    assert _tokens(out) <= 4500 and len(out) == len(messages) and _paired(out)
    assert len(out[3]["content"]) < 200 and out[-1] == messages[-1]
    assert json.dumps(messages) == before  # the saved chat keeps everything


def test_then_whole_old_turns_and_the_current_one_stays():
    messages = [{"role": "system", "content": "s"}, *(m for n in range(30) for m in _turn(n, 500))]
    out = fit(messages, [], 3000, 2.0).messages
    assert _tokens(out) <= 3000 and _paired(out)
    assert out[0] == messages[0] and out[1]["content"] == LEFT_OUT and out[-3:] == messages[-3:]


def test_one_huge_newest_result_is_shortened_last():
    out = fit([{"role": "system", "content": "s"}, *_turn(1, 40_000)], [], 4000, 2.0).messages
    assert _tokens(out) <= 4000 and out[-1]["content"].startswith("result 1") and "Result shortened" in out[-1]["content"]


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


def entries(prefix: str, n: int, size: int = 700) -> list[dict]:
    return [{"file": f"/notes/{prefix}-{i}.md", "date": "2030-01-02", "text": f"{prefix} {i} " + "word " * (size // 5)} for i in range(n)]


def look_ups(*rounds: list[tuple[str, object]]) -> list[dict]:
    out: list[dict] = [{"role": "system", "content": "rules " * 200}, {"role": "user", "content": "how well do you know me?"}]
    n = 0
    for calls in rounds:
        ids = [f"c{(n := n + 1)}" for _ in calls]
        out.append({"role": "assistant", "content": None, "tool_calls": [
            {"id": i, "type": "function", "function": {"name": name, "arguments": json.dumps({"query": i})}} for i, (name, _) in zip(ids, calls, strict=True)]})
        out += [{"role": "tool", "tool_call_id": i, "name": name, "content": json.dumps(result)} for i, (name, result) in zip(ids, calls, strict=True)]
    return out


def shown(message: dict) -> list[dict]:
    value = json.loads(message["content"].split("\n\n[Result")[0])
    rows = value.get("results", []) if isinstance(value, dict) else value
    return [r for r in rows if "file" in r]


def test_many_unread_results_all_stay_readable_with_their_source():
    messages = look_ups([("search", {"results": entries(f"topic{n}", 15)}) for n in range(9)])
    out, tight = fit(messages, [], 10_000, 2.0)
    assert _tokens(out) <= 10_000 and tight and _paired(out)
    results = [m for m in out if m["role"] == "tool"]
    assert len(results) == 9 and all(shown(m) and all(r["file"] and r["text"] for r in shown(m)) for m in results)


def test_a_third_round_of_look_ups_still_fits():
    # nine, seven and seven results: a fixed minimum for each one was more than the whole room
    messages = look_ups(*([("search", {"results": entries(f"r{r}n{n}", 8)}) for n in range(k)] for r, k in enumerate((9, 7, 7))))
    out, tight = fit(messages, [], 7_000, 2.0)
    assert _tokens(out) <= 7_000 and tight and _paired(out) and out[1] == messages[1]
    fresh = [m for m in out if m["role"] == "tool"][-7:]
    assert sum(bool(shown(m)) for m in fresh) >= 5
    early = fit(look_ups([("search", {"results": entries("first", 8)})], [("search", {"results": entries("second", 30)})]), [], 5_000, 2.0)
    assert all(shown(m) for m in early.messages if m["role"] == "tool")  # what was found before keeps a place


def test_very_many_rounds_end_as_one_line_and_the_newest_results():
    messages = look_ups(*([("search", {"results": entries(f"r{r}", 5)})] for r in range(60)))
    out, _ = fit(messages, [], 4_000, 2.0)
    assert _tokens(out) <= 4_000 and _paired(out) and out[1] == messages[1]
    assert any(str(m["content"]).startswith(EARLIER[:20]) for m in out) and shown([m for m in out if m["role"] == "tool"][-1])


def test_what_a_later_result_says_again_is_sent_once():
    week, day = entries("commit", 6), entries("commit", 2)
    messages = look_ups([("work", {"commits": week})], [("work", {"commits": day}), ("work", {"commits": day})])
    out, tight = fit(messages, [], 100_000, 2.0)
    assert not tight and sum(json.dumps(out).count(f"commit-{i}.md") for i in range(6)) == 6
    first = json.loads(out[3]["content"])
    assert first["in_a_later_result"] == {"commits": 2} and len(first["commits"]) == 4
    assert without_repeats(["[]", "[]"]) == ["[]", "[]"]


def test_an_action_is_never_offered_again():
    sent = ("send_mail", {"ok": True, "log": "sent " * 400})
    messages = look_ups([sent], [("search", {"results": entries("x", 40)})], [("search", {"results": entries("y", 40)})])
    out, _ = fit(messages, [], 1_500, 2.0, repeatable=lambda name: name != "send_mail")
    assert "carried out" in json.dumps(out) and "send_mail" in json.dumps(out)
    roomy, _ = fit(messages, [], 9_000, 2.0, repeatable=lambda name: name != "send_mail")
    assert next(m["content"] for m in roomy if m.get("name") == "send_mail").startswith(('{"ok": true', "[cleared"))


def test_shortened_outside_content_stays_marked():
    content = mark_outside(json.dumps({"results": entries("page", 20)}), "Web")
    short = excerpt(content, 1500)
    assert len(short) < 1900 and "page-0" in short
    assert is_marked(short) and "[Result shortened" in short.split("[end of outside content")[1]


@pytest.mark.parametrize("value", ["line one\n" * 900, {"output": "x" * 9000, "exit_code": 1}, [1] * 5000, {"a": {"b": "c" * 9000}}])
def test_other_shapes_get_shorter_too(value):
    assert len(excerpt(json.dumps(value), 1000)) < 1400


def paid(config, tokens: int) -> None:
    config.models.limits.enabled = True
    config.models.limits.models = {"fake/primary": ModelLimit(input_usd=1, output_usd=1, cache_read_usd=1, cache_write_usd=1, max_input_tokens=tokens, max_output_tokens=500, daily_automatic_calls=1)}


async def ask(config, llm, text: str = "look around"):
    app = SentientApp(config, llm=llm, enable_background=False)
    await app.start()
    try:
        sid = await app.store.create_session()
        events = [e async for e in app.agent.run_turn(sid, text)]
        return app, sid, events, await app.store.recent_messages(sid, 100)
    finally:
        await app.stop()


async def test_after_crowded_look_ups_the_answer_is_written_from_the_evidence(config, isolated_home):
    paid(config, 20_000)
    files = paths.files_dir()
    files.mkdir(parents=True, exist_ok=True)
    for n in range(8):
        (files / f"note{n}.txt").write_text(f"note {n} " + "words " * 9000)
    llm = FakeProvider([[tool_call("file_read", name=f"note{n}.txt")] for n in range(7)] + ["never asked"])
    real, final = llm.stream, []

    def stream(role, messages, tools=None, **kw):
        if not tools:
            llm.replies = ["here is what I found"]
            final.append(messages[-1]["content"])
        return real(role, messages, tools, **kw)

    llm.stream = stream
    _, _, events, rows = await ask(config, llm)
    assert final == [ANSWER_NOW] and len(llm.calls) < 8
    assert rows[-1]["content"] == "here is what I found" and ANSWER_NOW not in [r["content"] for r in rows]
    assert not [e for e in events if e.type == "error"]


async def test_too_long_for_the_model_is_asked_once_more_without_repeating_an_action(config):
    llm = FakeProvider([[tool_call("memory_remember", content="The user likes tea")], "done"])
    real, failed = llm.stream, []

    async def stream(role, messages, tools=None, **kw):
        if messages[-1]["role"] == "tool" and not failed:
            failed.append(len(json.dumps(messages)))
            raise ProviderFailed("too long", "context_full")
        async for chunk in real(role, messages, tools, **kw):
            yield chunk

    llm.stream = stream
    _app, _, events, rows = await ask(config, llm, "remember that I like tea")
    assert failed and rows[-1]["content"] == "done" and not [e for e in events if e.type == "error"]
    assert sum(r["role"] == "tool" for r in rows) == 1


def test_a_result_that_is_a_list_keeps_whole_entries_and_says_how_many_are_missing():
    short = excerpt(json.dumps(entries("fact", 20)), 1500)
    rows = json.loads(short.split("\n\n[Result")[0])
    assert len(short) <= 1500 and rows[-1] == {"not_shown": 21 - len(rows)} and all(r["file"] for r in rows[:-1])


async def test_a_long_search_result_is_never_cut_inside_an_entry(config):
    app = SentientApp(config, llm=FakeProvider(), enable_background=False)
    found = {"results": entries("note", 60)}
    await app.start()
    try:
        text = await app.agent._tool_content(found, "c1", tool=app.registry.get("memory_recall"), limit=6000)
    finally:
        await app.stop()
    kept = json.loads(text.split("\n\n[Result")[0])
    assert len(text) <= 6000 and len(kept["results"]) >= 10 and kept["not_shown"]["results"] == 60 - len(kept["results"])
    assert mark_outside(text, "Notes").rstrip().endswith("narrower question.]")


def test_numbers_with_a_fraction_are_content_and_only_the_search_score_goes():
    rows = [
        {"file": f"docs/bill{n}.md", "name": f"bill{n}.md", "amount": 1249.5 + n, "rate": 0.19, "hours": 7.25, "score": 8.5, "status": "open",
         "title": f"reopen the shop {n}", "similarity": 0.61, "text": "word " * 120}
        for n in range(12)
    ]
    kept = json.loads(excerpt(json.dumps({"results": rows}), 3000).split("\n\n[Result")[0])["results"]
    assert kept[1]["amount"] == 1250.5 and [kept[0][k] for k in ("rate", "hours", "score")] == [0.19, 7.25, 8.5]
    assert kept[0]["status"] == "open"  # a word that another field happens to contain still says something of its own
    assert "similarity" not in kept[0] and "name" not in kept[0] and kept[0]["file"] == "docs/bill0.md"


def test_the_same_entry_is_a_repeat_whatever_the_order_of_its_fields():
    entry = {"file": "a.md", "text": "word " * 30, "amount": 12.5, "from": {"name": "Ada", "day": "2026-05-01"}, "similarity": 0.71}
    turned = {**dict(reversed(entry.items())), "from": {"day": "2026-05-01", "name": "Ada"}, "similarity": 0.42}
    first, last = without_repeats([json.dumps({"results": [entry]}), json.dumps({"hits": [turned], "more": False})])
    assert json.loads(first) == {"results": [], "in_a_later_result": {"results": 1}} and json.loads(last)["hits"] == [turned]
    whole = without_repeats([json.dumps({"file": entry}), json.dumps({"file": dict(reversed(entry.items()))})])
    assert "repeated" in json.loads(whole[0])


def test_entries_that_differ_only_in_a_number_are_both_sent():
    bills = [json.dumps({"rows": [{"text": "monthly bill " * 10, "amount": amount}]}) for amount in (99.5, 120.75)]
    assert without_repeats(bills) == bills

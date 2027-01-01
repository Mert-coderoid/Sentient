"""A mail that was on its way out when Sentient stopped is not sent a second time by itself."""

from __future__ import annotations

import asyncio

from sentient.tasks.unsure import started_without_result
from sentient.tools.base import Risk, ToolContext, ToolPlugin, tool
from tests.conftest import FakeProvider, tool_call
from tests.tasks.conftest import RESULT, stream_calls


def box(sent: list[str], started: asyncio.Event | None = None) -> ToolPlugin:
    """A mail box. With ``started`` its server takes the mail and never answers."""

    @tool("box_send", risk=Risk.send)
    async def box_send(ctx: ToolContext, to: str) -> dict:
        """Send a mail."""
        sent.append(to)
        if started is not None:
            started.set()
            await asyncio.Event().wait()
        return {"sent": True, "to": to}

    @tool("box_sent", risk=Risk.read)
    async def box_sent(ctx: ToolContext) -> dict:
        """List what was sent."""
        return {"sent": sent}

    class Box(ToolPlugin):
        id, display_name, tools = "box", "Box", [box_send, box_sent]

    return Box()


async def cut_off_while_sending(make_app, sent: list[str]) -> str:
    started = asyncio.Event()
    app = await make_app(FakeProvider(replies=[[tool_call("box_send", to="ann@example.org")]]), db_name="cut.db")
    app.registry.register(box(sent, started))
    now = app.tasks.now_iso()
    task = await app.tasks.repo.insert_task({
        "name": "Write to both", "description": "Write to ann@example.org and ben@example.org", "status": "approval_pending", "schedule": {"type": "once", "run_at": None},
        "plan": [{"tool": "box", "description": "Write to Ann"}], "created_at": now, "updated_at": now})
    await app.tasks.approve(task)
    await asyncio.wait_for(started.wait(), 5)
    await app.stop()
    return task


async def carry_on(make_app, sent: list[str], replies: list):
    llm = FakeProvider(replies=replies, json_replies=[dict(RESULT)])
    app = await make_app(llm, db_name="cut.db")
    app.registry.register(box(sent))
    await app.tasks.recover_interrupted()
    await app.tasks.drain()
    return app, llm


async def test_the_model_is_told_and_may_look_and_finish(make_app):
    sent: list[str] = []
    task = await cut_off_while_sending(make_app, sent)
    app, llm = await carry_on(make_app, sent, [[tool_call("box_sent")], "Ann has the mail."])
    asked = next(m["content"] for m in stream_calls(llm)[0]["messages"] if "nobody knows" in str(m.get("content")))
    assert "box_send" in asked and "ann@example.org" in asked
    assert sent == ["ann@example.org"] and (await app.tasks.get(task))["status"] == "completed"


async def test_sending_again_waits_for_the_users_yes_and_then_happens_once(make_app):
    sent: list[str] = []
    task = await cut_off_while_sending(make_app, sent)
    app, llm = await carry_on(make_app, sent, [[tool_call("box_send", to="Ann <ann@example.org>")]])  # worded anew, still the same step
    run = (await app.tasks.get(task))["runs"][-1]
    assert sent == ["ann@example.org"] and run["status"] == "waiting_for_user"
    assert "it isn't known whether it went through" in run["pending_question"]["question"]
    llm.replies += [[tool_call("box_send", to="ben@example.org")], "Both have it."]
    await app.tasks.answer_question(task, run["run_id"], "Yes, go ahead")
    await app.tasks.drain()
    assert sent == ["ann@example.org", "Ann <ann@example.org>", "ben@example.org"]  # settled: the next mail needs no second yes


def test_only_calls_open_at_a_cut_are_unsure():
    def call(ident, name="send", **more):
        return {"message": {"type": "tool_call", "tool_name": name, "parameters": {"n": ident}, "call_id": ident} | more}

    def result(ident, **more):
        return {"message": {"type": "tool_result", "call_id": ident} | more}

    cut = {"message": {"type": "info", "cut_off": True}}
    assert started_without_result([call("1"), call("2"), result("2")]) == []  # still running
    assert [c["arguments"]["n"] for c in started_without_result([call("1"), call("2"), result("2"), cut])] == ["1"]
    assert len(started_without_result([call("1"), cut, call("3"), result("3", is_error=True), cut])) == 1
    assert started_without_result([call("1"), cut, call("3"), result("3"), cut]) == []
    assert len(started_without_result([call("1"), cut, call("3", name="other"), result("3"), cut])) == 1

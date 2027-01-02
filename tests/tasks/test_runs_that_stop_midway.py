"""Runs that ended wrongly in a trial: an app that wasn't ready yet, a retry that only talked, an answer that broke off, a
command nobody could say yes to, an event that never comes, and a cancelled call."""

from __future__ import annotations

import asyncio
import contextlib
import os
import sys
from pathlib import Path

import pytest

from sentient.app import SentientApp
from sentient.tasks.executor import (
    NOT_TRIED_AGAIN,
    ONLY_ANNOUNCED,
    TRY_AGAIN_NUDGE,
    announces_unfinished_work,
    breaks_off,
)
from sentient.tasks.service import TaskConflict
from sentient.tools.base import Risk, ToolContext, ToolPlugin, tool
from tests.conftest import FakeProvider, tool_call
from tests.integrations.conftest import keychain  # noqa: F401
from tests.tasks.conftest import RESULT, stream_calls

ECHO = Path(__file__).parents[1] / "integrations" / "mcp_echo_server.py"
SAME = {"type": "once", "run_at": None}


async def planned(app, plan: list[dict], **fields) -> str:
    now = app.tasks.now_iso()
    return await app.tasks.repo.insert_task({"name": "Trial", "description": "A trial", "status": "approval_pending", "schedule": SAME, "plan": plan, "created_at": now, "updated_at": now, **fields})


async def last_run(app, task: str) -> dict:
    await app.tasks.drain()
    return (await app.tasks.get(task))["runs"][-1]


def gate(log: list[str], broken: list[bool]) -> ToolPlugin:
    @tool("gate_open", risk=Risk.write)
    async def gate_open(ctx: ToolContext, name: str) -> dict:
        """Open a gate."""
        log.append(name)
        return {"error": "It jams."} if broken and broken.pop() else {"opened": name}

    class Gate(ToolPlugin):
        id, display_name, tools = "gate", "Gate", [gate_open]

    return Gate()


# ------------------------------------------------------------------ an app that isn't ready
@pytest.fixture
async def echo(config, isolated_home, keychain, tmp_path):  # noqa: F811
    """An app that answers only once ``go`` exists."""
    config.integrations.mcp_servers = {"Echo": {"transport": "stdio", "command": sys.executable, "args": [str(ECHO), "--wait-for", str(tmp_path / "go")], "enabled": True}}
    app = SentientApp(config, llm=FakeProvider(), db_path=isolated_home / "echo.db", enable_background=False)
    await app.start()
    app.go = tmp_path / "go"
    yield app
    await app.stop()


async def test_a_run_waits_for_an_app_that_is_still_connecting(echo):
    echo.llm.replies, echo.llm.json_replies = [[tool_call("mcp_echo_echo", text="hi")], "It said hi."], [dict(RESULT)]
    task = await planned(echo, [{"tool": "mcp_echo", "description": "Echo hi"}])
    await echo.tasks.approve(task)
    await asyncio.sleep(0.3)
    assert echo.llm.calls == []
    echo.go.touch()
    run = await last_run(echo, task)
    assert run["status"] == "completed", run["error"]
    assert any(u["message"].get("tool_name") == "mcp_echo_echo" and not u["message"].get("is_error", False) for u in run["progress_updates"])


async def test_an_app_that_doesnt_come_or_waits_for_a_yes_is_named(echo):
    mcp = echo.integrations.mcp
    assert "Echo isn't connected" in await mcp.not_usable(["mcp_echo"], 0.05)
    assert await mcp.not_usable(["files", "mcp_other"], 0.05) == ""
    echo.go.touch()
    assert await mcp.not_usable(["mcp_echo"], 30) == ""
    echo.registry.plugin("mcp_echo").tools = []
    assert "waiting for your yes" in await mcp.not_usable(["mcp_echo"], 0.05)


# ------------------------------------------------------------------ retry
async def retried(make_app, replies: list) -> tuple[FakeProvider, dict, list[str]]:
    log: list[str] = []
    llm = FakeProvider(replies=[[tool_call("gate_open", name="north")], "", "", *replies], json_replies=[dict(RESULT), dict(RESULT)])
    app = await make_app(llm)
    app.registry.register(gate(log, [True]))
    task = await planned(app, [{"tool": "gate", "description": "Open the north gate"}])
    await app.tasks.approve(task)
    failed = await last_run(app, task)
    assert failed["status"] == "error", failed
    await app.tasks.retry_run(task, failed["run_id"])
    return llm, await last_run(app, task), log


async def test_a_retry_that_only_talks_is_asked_to_try_the_step(make_app):
    llm, run, log = await retried(make_app, ["The gate was stuck last time.", [tool_call("gate_open", name="north")], "The north gate is open."])
    assert run["status"] == "completed" and log == ["north", "north"]
    assert any(TRY_AGAIN_NUDGE in str(m.get("content")) for m in stream_calls(llm)[-2]["messages"])


async def test_a_retry_that_never_tries_the_step_has_failed(make_app):
    _, run, log = await retried(make_app, ["The gate was stuck last time."] * 4)
    assert (run["status"], run["error"]) == ("error", NOT_TRIED_AGAIN) and log == ["north"]


# ------------------------------------------------------------------ an answer that breaks off
BROKEN_OFF = ("The list does not include the note. The file was read.\n\nI will now generate a concise summary of the key points. Afterward, I will save it as a new file.\n\n"
              "Proceeding with the final step: creating the summary.")


def test_what_breaks_off_and_what_only_looks_ahead():
    assert announces_unfinished_work(BROKEN_OFF) and breaks_off(BROKEN_OFF) and breaks_off("Dosyayı okudum.\n\nŞimdi özeti hazırlayıp yazacağım.")
    for fine in ("The price is 599. I will check again tomorrow.", "Here is the summary: two bills.", "Özet kaydedildi. Yarın yine bakacağım.", "Notu özetledim: üç karar var.", ""):
        assert not breaks_off(fine), fine


async def test_an_answer_that_only_announces_the_last_step_isnt_a_success(make_app):
    app = await make_app(FakeProvider(replies=[[tool_call("current_datetime")], *[BROKEN_OFF] * 4], json_replies=[dict(RESULT)]))
    task = await planned(app, [{"tool": "time", "description": "Look at the time"}])
    await app.tasks.approve(task)
    run = await last_run(app, task)
    assert (run["status"], run["error"]) == ("completed_with_errors", ONLY_ANNOUNCED)


# ------------------------------------------------------------------ an event that never comes
async def test_a_task_for_an_event_nobody_reports_is_not_approved(make_app):
    app = await make_app()
    plan = [{"tool": "time", "description": "x"}]
    for source, event, said in (("folder", "new_file", "Nothing tells Sentient"), ("gmail", "new_moon", "doesn't report")):
        task = await planned(app, plan, schedule={"type": "triggered", "source": source, "event": event, "filter": {}})
        with pytest.raises(TaskConflict, match=said):
            await app.tasks.approve(task)
        assert (await app.tasks.get(task))["status"] == "approval_pending"
    for source, event in (("gmail", "new_email"), ("gmail", ""), ("webhook", "anything")):
        task = await planned(app, plan, schedule={"type": "triggered", "source": source, "event": event, "filter": {}})
        assert (await app.tasks.approve(task))["status"] == "active", source


# ------------------------------------------------------------------ a command
@pytest.fixture
def terminal(config, tmp_path):
    (tmp_path / "project").mkdir()
    config.terminal.enabled, config.terminal.allowed_folders, config.terminal.always_ask = True, [str(tmp_path / "project")], True
    return tmp_path / "project"


@pytest.mark.skipif(os.name == "nt", reason="written for a POSIX shell")
@pytest.mark.parametrize("answer", ["Allow once", "Deny"])
async def test_a_command_in_a_task_asks_and_runs_only_after_a_yes(make_app, terminal, answer):
    wish = {"command": "echo hi > made.txt", "cwd": str(terminal), "purpose": "Make a file", "effect": "One new file"}
    app = await make_app(FakeProvider(replies=[[tool_call("terminal_run", **wish)], "Finished."], json_replies=[dict(RESULT)]))
    task = await planned(app, [{"tool": "terminal", "description": "Make the file"}])
    await app.tasks.approve(task)
    run = await last_run(app, task)
    asked = run["pending_question"]
    assert run["status"] == "waiting_for_user" and wish["command"] in asked["question"] and "One new file" in asked["question"] and not (terminal / "made.txt").exists()
    assert not any("always" in str(o).lower() or "task" in str(o).lower() for o in asked["options"])  # a yes is for this one command
    await app.tasks.answer_question(task, run["run_id"], answer)
    await last_run(app, task)
    assert (terminal / "made.txt").exists() == (answer == "Allow once")


@pytest.mark.skipif(os.name == "nt", reason="written for a POSIX shell")
async def test_one_yes_is_for_one_command(make_app, terminal):
    first, second = ({"command": f"echo {n} > {n}.txt", "cwd": str(terminal), "purpose": "Make a file", "effect": "One new file"} for n in "ab")
    app = await make_app(FakeProvider(replies=[[tool_call("terminal_run", **first)], [tool_call("terminal_run", **second)], "Finished."], json_replies=[dict(RESULT)]))
    task = await planned(app, [{"tool": "terminal", "description": "Make the files"}])
    await app.tasks.approve(task)
    run = await last_run(app, task)
    await app.tasks.answer_question(task, run["run_id"], "Allow once")
    run = await last_run(app, task)
    assert run["status"] == "waiting_for_user" and (terminal / "a.txt").exists() and not (terminal / "b.txt").exists()


# ------------------------------------------------------------------ cancelling
async def test_cancelling_reaches_the_step_and_says_that_it_may_have_happened(make_app):
    began, stopped = asyncio.Event(), asyncio.Event()

    @tool("slow_send", risk=Risk.write)
    async def slow_send(ctx: ToolContext) -> dict:
        """Something slow."""
        began.set()
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()

    class Slow(ToolPlugin):
        id, display_name, tools = "slow", "Slow", [slow_send]

    app = await make_app(FakeProvider(replies=[[tool_call("slow_send")], "never"]))
    app.registry.register(Slow())
    task = await planned(app, [{"tool": "slow", "description": "Send slowly"}])
    await app.tasks.approve(task)
    await asyncio.wait_for(began.wait(), 5)
    run = (await app.tasks.get(task))["runs"][-1]
    await app.tasks.cancel_run(task, run["run_id"])
    with contextlib.suppress(TimeoutError):
        await asyncio.wait_for(stopped.wait(), 5)
    run = await last_run(app, task)
    assert stopped.is_set() and run["status"] == "cancelled"
    assert any("may still have been carried out" in str(u["message"].get("content")) for u in run["progress_updates"])

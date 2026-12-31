"""A task given to a coding agent is followed to its end, by Herdr's own word and without a model."""

from __future__ import annotations

import asyncio
import json
import os
import sys

import pytest

from sentient.terminal import guard, service
from sentient.tools.base import ToolContext

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the stand-in for Herdr is a shell script")

HERDR = """#!/bin/sh
echo "$@" >> "{log}"
case "$2 $4 $5" in
  "wait --until working") exit {begins} ;;
esac
case "$2" in
  wait) sleep {works} >/dev/null; echo '{{"result": {{}}}}'; exit {ends} ;;
  get) echo '{{"result": {{"agent": {{"cwd": "/home/mia/work/garden", "agent_status": "{state}"}}}}}}' ;;
esac
"""


@pytest.fixture
def herdr(tmp_path, monkeypatch):
    def put(state: str = "done", begins: int = 0, ends: int = 0, works: float = 0):
        (tmp_path / "bin").mkdir(exist_ok=True)
        (tmp_path / "bin/herdr").write_text(HERDR.format(log=tmp_path / "log", state=state, begins=begins, ends=ends, works=works))
        (tmp_path / "bin/herdr").chmod(0o755)
        monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}:{os.environ['PATH']}")
        return lambda: (tmp_path / "log").read_text().splitlines()

    return put


async def told(app) -> list[tuple[str, dict]]:
    rows = await app.store.fetchall("SELECT kind, payload FROM notifications ORDER BY created_at")
    return [(r["kind"], p) for r in rows if str((p := json.loads(r["payload"] or "{}")).get("event", "")).startswith("agent_")]


async def followed(app) -> None:
    await asyncio.gather(*app.terminal._followed.values(), return_exceptions=True)


@pytest.mark.parametrize(("command", "agent"), [
    ("herdr agent prompt w1:p2 'Fix the gate' --wait --timeout 60000", "w1:p2"), ("cd x && herdr agent prompt garden 'Fix it'", "garden"),
    ("herdr agent prompt garden", ""), ("herdr agent list", ""), ("herdr agent read garden --lines 40", ""), ("echo 'herdr agent prompt a b'", "")])
def test_which_agent_got_a_task(command, agent):
    assert guard.handed_to(command) == agent


@pytest.mark.parametrize(("state", "event", "kind"), [("done", "agent_done", "info"), ("idle", "agent_done", "info"), ("blocked", "agent_waits", "warning")])
async def test_the_end_is_told_once_with_the_chat_it_came_from(make, herdr, state, event, kind):
    app = await make()
    herdr(state)
    await app.terminal._follow("w1:p2", "chat1")
    await followed(app)
    assert await told(app) == [(kind, {"event": event, "project": "garden", "session_id": "chat1"})]
    assert app.terminal._followed == {} and app.llm.calls == []


async def test_a_task_that_never_began_or_took_too_long_tells_nothing(make, herdr):
    app = await make()
    for answers in ({"begins": 1}, {"ends": 1}):
        herdr(**answers)
        await app.terminal._follow("w1:p2", "chat1")
        await followed(app)
    assert await told(app) == []


async def test_a_new_task_for_the_same_agent_replaces_the_first(make, herdr):
    app = await make()
    herdr(works=0.3)
    await app.terminal._follow("w1:p2", "old")
    await asyncio.sleep(0.05)
    await app.terminal._follow("w1:p2", "new")
    await followed(app)
    assert [p["session_id"] for _, p in await told(app)] == ["new"]


async def test_stop_everything_ends_the_following(make, herdr):
    app = await make()
    herdr(works=5)
    await app.terminal._follow("w1:p2", "chat1")
    await asyncio.sleep(0.1)
    await app.terminal.halt()
    await asyncio.wait_for(followed(app), 2)
    assert await told(app) == []


async def test_only_a_command_that_ran_is_followed(make, herdr, project, config, monkeypatch):
    app = await make()
    log = herdr()
    ctx = ToolContext(store=app.store, config=app.config, llm=app.llm, session_id="chat1", extra={"app": app})
    config.terminal.always_ask = True
    refused = await app.terminal.run("herdr agent prompt garden 'Fix it'", str(project), ctx, "p", "e")
    assert refused["error"] and app.terminal._followed == {}
    monkeypatch.setattr(service, "said_yes", lambda *a: True)
    done = await app.terminal.run("herdr agent prompt garden 'Fix it'", str(project), ctx, "p", "e")
    assert done["exit_code"] == 0, done
    await followed(app)
    assert [p["event"] for _, p in await told(app)] == ["agent_done"]
    assert log()[0].startswith("agent prompt garden")


async def test_a_restart_goes_on_following_and_a_told_task_is_forgotten(make, herdr):
    app = await make()
    log = herdr(works=5)
    await app.terminal._follow("w1:p2", "chat1")
    await asyncio.sleep(0.1)
    await app.stop()
    assert await_free(log) == ["agent wait w1:p2 --until working --timeout 6000"]
    herdr("blocked")
    again = await make()
    await followed(again)
    assert [(p["event"], p["session_id"]) for _, p in await told(again)] == [("agent_waits", "chat1")]
    await asyncio.sleep(0.05)
    assert await again.store.get_meta(service.FOLLOWED_META) == "{}"
    await again.stop()
    assert (await make()).terminal._followed == {}


def await_free(log) -> list[str]:
    return [line for line in log() if "--until" in line]


async def test_a_task_from_long_ago_is_dropped(make, herdr):
    app = await make()
    herdr(ends=1)  # Herdr says that the time is up
    await app.terminal._follow("w1:p2", "chat1", since="2026-01-01T00:00:00+00:00")
    await followed(app)
    assert await told(app) == []

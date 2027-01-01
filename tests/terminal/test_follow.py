"""A task given to a coding agent is followed to its end, by Herdr's own word and without a model."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from datetime import UTC, datetime, timedelta

import pytest

from sentient.signals.tools import close_duty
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


async def follow(app, session: str, agent: str = "w1:p2", since: str = "") -> None:
    await app.terminal._follow(await app.terminal.handed.give(agent, "Fix the gate", session, since), agent, session, since)


async def states(app) -> list[str]:
    return [r["state"] for r in await app.store.fetchall("SELECT state FROM handed_work ORDER BY id")]


@pytest.mark.parametrize(("command", "agent"), [
    ("herdr agent prompt w1:p2 'Fix the gate' --wait --timeout 60000", "w1:p2"), ("cd x && herdr agent prompt garden 'Fix it'", "garden"),
    ("herdr agent prompt garden", ""), ("herdr agent list", ""), ("herdr agent read garden --lines 40", ""), ("echo 'herdr agent prompt a b'", "")])
def test_which_agent_got_a_task(command, agent):
    assert guard.handed_to(command)[0] == agent


@pytest.mark.parametrize(("state", "event", "kind"), [("done", "agent_done", "info"), ("idle", "agent_done", "info"), ("blocked", "agent_waits", "warning")])
async def test_the_end_is_told_once_with_the_chat_it_came_from(make, herdr, state, event, kind):
    app = await make()
    herdr(state)
    await follow(app, "chat1")
    await followed(app)
    assert await told(app) == [(kind, {"event": event, "project": "garden", "session_id": "chat1"})]
    assert app.terminal._followed == {} and app.llm.calls == []


async def test_a_task_that_never_began_or_took_too_long_tells_nothing(make, herdr):
    app = await make()
    for answers in ({"begins": 1}, {"ends": 1}):
        herdr(**answers)
        await follow(app, "chat1")
        await followed(app)
    assert await told(app) == [] and await states(app) == ["ended", "unknown"]  # one that is idle again had taken it


async def test_a_new_task_for_the_same_agent_replaces_the_first(make, herdr):
    app = await make()
    herdr(works=0.3)
    await follow(app, "old")
    await asyncio.sleep(0.05)
    await follow(app, "new")
    await followed(app)
    assert [p["session_id"] for _, p in await told(app)] == ["new"] and await states(app) == ["unknown", "ended"]


async def test_stop_everything_ends_the_following(make, herdr):
    app = await make()
    herdr(works=5)
    await follow(app, "chat1")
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
    assert log()[0].startswith("agent prompt garden") and await states(app) == ["ended"]  # the refused one was never given


async def test_work_given_is_kept_with_what_the_repository_shows_until_it_is_checked(make, herdr, project, config, monkeypatch, tmp_path):
    for args in (["init", "-q"], ["config", "user.email", "me@example.org"], ["config", "user.name", "Me"], ["commit", "-q", "--allow-empty", "-m", "Before"]):
        subprocess.run(["git", "-C", str(project), *args], check=True, capture_output=True, env={"PATH": os.environ["PATH"], "GIT_COMMITTER_DATE": "2026-01-01T00:00:00Z", "GIT_AUTHOR_DATE": "2026-01-01T00:00:00Z"})
    config.worklog.enabled, config.worklog.roots, config.worklog.shared_projects, config.worklog.claude_code_dir = True, [str(project.parent)], [project.name], ""
    monkeypatch.setattr(service, "said_yes", lambda *a: True)
    app = await make()
    herdr(works=0.4)
    (tmp_path / "bin/herdr").write_text((tmp_path / "bin/herdr").read_text().replace("/home/mia/work/garden", str(project)))
    ctx = ToolContext(store=app.store, config=app.config, llm=app.llm, session_id="chat1", extra={"app": app})
    await app.terminal.run("herdr agent prompt garden 'Fix the gate, password: hunter2secret'", str(project), ctx, "p", "e")
    subprocess.run(["git", "-C", str(project), "commit", "-q", "--allow-empty", "-m", "Mend the gate"], check=True, capture_output=True)
    (project / "new.txt").write_text("x")
    since = datetime.now(UTC) - timedelta(days=1)
    [now] = (await app.worklog.recent(since))["given_to_agents"]
    assert now["state"] == "working" and now["task"].startswith("Fix the gate") and "hunter2secret" not in now["task"] and not await app.terminal.handed.looked_at(now["key"])
    await followed(app)
    [now] = (await app.worklog.recent(since))["given_to_agents"]
    assert now["state"] == "ended" and "nobody has checked" in now["means"] and now["changed_files_not_committed"] >= 1
    assert [c.split(" ", 1)[1] for c in now["commits_since"]] == ["Mend the gate"]
    assert (await close_duty.fn(ctx, now["key"]))["ok"] and (await app.worklog.recent(since))["given_to_agents"][0]["looked_at"]
    config.worklog.shared_projects = []
    got = await app.worklog.recent(since)
    assert got["given_to_agents"] == [] and got["held_back"]["given_to_agents"] == 1


async def test_a_command_that_fails_or_is_cut_off_says_so(make, herdr, project, config, monkeypatch, tmp_path):
    monkeypatch.setattr(service, "said_yes", lambda *a: True)
    app = await make()
    herdr()
    (tmp_path / "bin/herdr").write_text("#!/bin/sh\nexit 3\n")
    ctx = ToolContext(store=app.store, config=app.config, llm=app.llm, session_id="chat1", extra={"app": app})
    await app.terminal.run("herdr agent prompt garden 'Fix it'", str(project), ctx, "p", "e")
    (tmp_path / "bin/herdr").write_text("#!/bin/sh\nexec sleep 20\n")
    cut = asyncio.create_task(app.terminal.run("herdr agent prompt garden 'Fix it'", str(project), ctx, "p", "e"))
    await asyncio.sleep(0.5)
    cut.cancel()
    await asyncio.gather(cut, return_exceptions=True)
    assert await states(app) == ["not_given", "being_given"] and await told(app) == []


async def test_a_restart_goes_on_following_and_a_told_task_is_forgotten(make, herdr):
    app = await make()
    log = herdr(works=5)
    await follow(app, "chat1")
    await asyncio.sleep(0.1)
    await app.stop()
    assert await_free(log) == ["agent wait w1:p2 --until working --timeout 6000"]
    herdr("blocked")
    again = await make()
    await followed(again)
    assert [(p["event"], p["session_id"]) for _, p in await told(again)] == [("agent_waits", "chat1")]
    assert await states(again) == ["waits_for_the_user"]
    await again.stop()
    assert (await make()).terminal._followed == {}


def await_free(log) -> list[str]:
    return [line for line in log() if "--until" in line]


async def test_a_task_from_long_ago_is_dropped(make, herdr):
    app = await make()
    herdr(ends=1)  # Herdr says that the time is up
    await follow(app, "chat1", since="2026-01-01T00:00:00+00:00")
    await followed(app)
    assert await told(app) == []

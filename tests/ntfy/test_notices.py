"""What waits for the user, or was done for them, reaches the phone: fixed words, a page to open, nothing to press."""

import json
from datetime import UTC, datetime, timedelta

import pytest
import respx

from sentient import secrets as keychain
from sentient.app import SentientApp
from tests.conftest import FakeProvider


@pytest.fixture
async def app(config, monkeypatch):
    config.ntfy.enabled = True
    config.assistant.language = "tr"
    config.gateway.phone_url = "http://pc.example/"
    config.proactivity.quiet_hours = ""
    monkeypatch.setattr(keychain, "get_secret", lambda name, env_var=None: "")
    app = SentientApp(config, llm=FakeProvider(), enable_background=False)
    await app.start()
    yield app
    await app.stop()


@pytest.fixture
def post():
    with respx.mock:
        yield respx.post("http://127.0.0.1:2586").respond(200)


def bodies(post) -> list[dict]:
    return [json.loads(c.request.content) for c in post.calls]


ASKS = {"approval_id": "a1", "name": "terminal_run", "arguments": {"command": "cat secret-plan.txt"}, "risk": "exec"}


async def test_an_approval_is_told_once_without_saying_what_it_is_about(app, post):
    await app.notifications.create("approval", "Runs a command: /srv/secret-project", payload=ASKS)
    assert await app.ntfy.send_notices() == 1 and await app.ntfy.send_notices() == 0
    [body] = bodies(post)
    assert "secret" not in json.dumps(body) and body["click"] == "http://pc.example/#/notifications" and "actions" not in body
    assert "10 dakika" in body["message"]


async def test_an_answered_approval_is_not_told_and_one_seen_in_the_window_only_after_a_while(app, post):
    app.presence.set("w", True)
    note = await app.notifications.create("approval", "x", payload=ASKS, silent=True)
    assert await app.ntfy.send_notices() == 0
    await app.store.execute("UPDATE notifications SET created_at = ? WHERE id = ?", ((datetime.now(UTC) - timedelta(seconds=30)).isoformat(), note["id"]))
    await app.notifications.update_payload(note["id"], ASKS | {"status": "allow"})
    assert await app.ntfy.send_notices() == 0
    await app.notifications.update_payload(note["id"], ASKS)
    assert await app.ntfy.send_notices() == 1  # the window is open, but nobody answered


async def test_reminders_and_answers_come_to_the_phone(app, post):
    await app.store.execute("INSERT INTO reminders(id, kind, message, fire_at, created_at) VALUES('r1', 'reminder', 'fırını kapat', '2027-01-01', '2027-01-01')")
    await app.notifications.create("reminder", "x", payload={"event": "reminder", "reminder_id": "r1"})
    await app.notifications.create("reminder", "x", payload={"event": "timer", "reminder_id": "gone"})
    await app.notifications.create("info", "x", payload={"event": "reply_ready", "session_id": "s/1"})
    assert await app.ntfy.send_notices() == 3
    first, second, third = bodies(post)
    assert first["message"] == "Hatırlatma: fırını kapat" and second["message"] == "Ayarladığın süre doldu."
    assert third["click"] == "http://pc.example/#/chat/s%2F1"


@pytest.mark.parametrize("event", ["approval_needed", "question", "run_completed", "run_failed"])
async def test_a_task_is_told_by_its_name(app, post, event):
    await app.store.execute("INSERT INTO tasks(id, name, status, created_at, updated_at) VALUES('t1', 'Fatura klasörü', 'active', '2027', '2027')")
    await app.notifications.create("task", "what a web page said", payload={"event": event, "task_id": "t1"})
    assert await app.ntfy.send_notices() == 1
    [body] = bodies(post)
    assert "Fatura klasörü" in body["message"] and "web page" not in body["message"] and body["click"].endswith("/#/tasks/t1")


async def test_a_coding_agent_that_is_done_or_waits_is_told_by_its_project(app, post):
    for event in ("agent_done", "agent_waits"):
        await app.notifications.create("info", "x", payload={"event": event, "project": "garden", "session_id": "s1"})
    assert await app.ntfy.send_notices() == 2
    done, waits = bodies(post)
    assert done["message"].startswith("garden: Kodlama oturumu verdiğin görevi bitirdi") and done["click"].endswith("/#/chat/s1")
    assert waits["message"].startswith("garden: Kodlama oturumu durdu") and waits["priority"] == 4


async def test_everything_else_stays_in_the_app_and_night_is_quiet(app, post):
    await app.notifications.create("info", "x", payload={"event": "something"})
    await app.notifications.create("info", "x")
    await app.notifications.create("skill", "x", payload={"skill": "y"})
    await app.notifications.create("proactive", "x", payload={"suggestion": {}})
    assert await app.ntfy.send_notices() == 0
    app.config.proactivity.quiet_hours = "00:00-23:59"
    await app.notifications.create("info", "x", payload={"event": "reply_ready", "session_id": "s"})
    await app.notifications.create("approval", "x", payload=ASKS)
    await app.ntfy.send_notices()
    assert [b["priority"] for b in bodies(post)] == [2, 4]

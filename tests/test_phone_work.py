"""Work given from a phone goes on without it: the socket drops, the approval waits as a notice, and the end is told."""

import time

import pytest
from fastapi.testclient import TestClient

from sentient.app import SentientApp
from sentient.gateway.app import create_app
from tests.conftest import FakeProvider, tool_call

WIN = {"Authorization": "Bearer main-token"}


@pytest.fixture
def client(config, isolated_home, monkeypatch):
    monkeypatch.setenv("SENTIENT_GATEWAY_TOKEN", "main-token")
    config.tools.approvals.rules = {"files": "ask"}
    core = SentientApp(config, llm=FakeProvider([[tool_call("file_write", name="a.txt", content="one")], "Saved it."]),
                       db_path=isolated_home / "w.db", enable_background=False)
    core.approvals.timeout_s = 20
    with TestClient(create_app(core)) as c:
        yield c


def note(c, test) -> dict:
    until = time.monotonic() + 15
    while time.monotonic() < until:
        if found := [n for n in c.get("/api/notifications", headers=WIN).json()["notifications"] if test(n)]:
            return found[0]
        time.sleep(0.05)
    raise AssertionError("no such notice")


def ask(ws, **more) -> None:
    ws.send_json({"type": "chat.send", "text": "Write a.txt", **more})
    while ws.receive_json()["type"] != "approval_request":
        pass


def test_the_phone_goes_dark_and_the_work_goes_on(client, isolated_home):
    with client.websocket_connect("/ws?token=main-token") as ws:
        ask(ws)
    waiting = note(client, lambda n: n["kind"] == "approval")
    assert not waiting["read"] and waiting["payload"]["arguments"]["content"] == "one"  # the card says what the yes is for
    r = client.post("/api/approvals", json={"approval_id": waiting["payload"]["approval_id"], "decision": "allow"}, headers=WIN)
    assert r.json() == {"resolved": True}
    done = note(client, lambda n: n["payload"].get("event") == "reply_ready")
    assert done["payload"]["session_id"] == waiting["payload"]["session_id"]
    assert (isolated_home / "files" / "a.txt").read_text() == "one"
    assert note(client, lambda n: n["kind"] == "approval")["payload"]["status"] == "allow"


def test_who_looks_at_the_window_is_not_told_twice(client):
    with client.websocket_connect("/ws?token=main-token") as ws:
        ws.send_json({"type": "presence", "active": True})
        ask(ws)
        waiting = note(client, lambda n: n["kind"] == "approval")
        assert waiting["read"]  # listed, no toast
        ws.send_json({"type": "approval.respond", "approval_id": waiting["payload"]["approval_id"], "decision": "deny"})
        while ws.receive_json()["type"] != "done":
            pass
        assert not [n for n in client.get("/api/notifications", headers=WIN).json()["notifications"] if n["payload"].get("event") == "reply_ready"]


def test_an_incognito_chat_leaves_no_notice(client):
    with client.websocket_connect("/ws?token=main-token") as ws:
        ask(ws, incognito=True)
        assert not client.get("/api/notifications", headers=WIN).json()["notifications"]

"""A message is carried out once: sent again after a lost connection, over the other way in, or after a restart."""

import json
import time

import pytest
from fastapi.testclient import TestClient

from sentient.app import SentientApp
from sentient.gateway.app import create_app
from tests.conftest import FakeProvider, tool_call

WIN = {"Authorization": "Bearer main-token"}
WS = "/ws?token=main-token"


@pytest.fixture
def serve(config, isolated_home, monkeypatch):
    monkeypatch.setenv("SENTIENT_GATEWAY_TOKEN", "main-token")
    config.tools.approvals.rules = {"files": "ask"}

    def start(*script):
        core = SentientApp(config, llm=FakeProvider(list(script)), db_path=isolated_home / "w.db", enable_background=False)
        core.approvals.timeout_s = 20
        return TestClient(create_app(core))

    return start


def until(ws, kind: str) -> dict:
    while (got := ws.receive_json())["type"] != kind:
        pass
    return got


def send(op: str, **more) -> dict:
    return {"type": "chat.send", "text": "Write a.txt", "op": op} | more


def lines(response) -> list[dict]:
    return [json.loads(line) for line in response.text.splitlines()]


def said(client) -> list[str]:
    return [m["content"] for s in client.get("/api/sessions", headers=WIN).json() for m in client.get(f"/api/sessions/{s['id']}/messages", headers=WIN).json() if m["role"] == "user"]


def test_the_second_copy_is_only_told_what_became_of_the_first(serve):
    with serve("One.", "Two.") as c:
        with c.websocket_connect(WS) as ws:
            ws.send_json(send("op1", client_id="c1"))
            chat = until(ws, "session")
            assert chat["op"] == "op1"
            until(ws, "done")
            ws.send_json(send("op1", client_id="c2"))
            known = until(ws, "send_known")
            assert (known["state"], known["session_id"], known["client_id"]) == ("done", chat["session_id"], "c2")
        over_http = lines(c.post("/api/chat", json={"text": "Write a.txt", "op": "op1"}, headers=WIN))
        assert [e["state"] for e in over_http] == ["done"] and said(c) == ["Write a.txt"]
        assert lines(c.post("/api/chat", json={"text": "Another", "op": "op2"}, headers=WIN))[-1]["type"] == "done"
        with c.websocket_connect(WS) as ws:  # and the other way round
            ws.send_json(send("op2"))
            assert until(ws, "send_known")["state"] == "done"
        assert len(said(c)) == 2


def test_it_stays_done_after_a_restart_and_what_was_cut_off_is_not_done_again(serve):
    with serve("One.") as c:
        c.post("/api/chat", json={"text": "Write a.txt", "op": "op1"}, headers=WIN)
        c.portal.call(c.app.state.sends.refused, "op2")  # received, and then the engine ended
    with serve("Two.") as c, c.websocket_connect(WS) as ws:
        ws.send_json({"type": "send.status", "ops": ["op1", "op2", "never"]})
        assert [until(ws, "send_known")["state"] for _ in range(3)] == ["done", "cut", "unknown"]
        ws.send_json(send("op2"))
        assert until(ws, "send_known")["state"] == "cut"
        assert said(c) == ["Write a.txt"]


def test_a_window_that_comes_back_hears_the_rest_and_can_answer(serve, isolated_home):
    with serve([tool_call("file_write", name="a.txt", content="one")], "Saved it.") as c:
        with c.websocket_connect(WS) as ws:
            ws.send_json(send("op1"))
            waiting = until(ws, "approval_request")
        with c.websocket_connect(WS) as ws:
            ws.send_json({"type": "send.status", "ops": ["op1"]})
            assert until(ws, "send_known")["state"] == "running"
            assert until(ws, "approval_request")["approval_id"] == waiting["approval_id"]
            for _ in range(2):  # a yes counts once
                ws.send_json({"type": "approval.respond", "approval_id": waiting["approval_id"], "decision": "allow"})
            until(ws, "done")
        assert (isolated_home / "files/a.txt").read_text() == "one" and len(said(c)) == 1


def test_a_reply_can_be_stopped_from_the_new_connection(serve):
    with serve([tool_call("file_write", name="a.txt", content="one")], "Saved it.") as c:
        with c.websocket_connect(WS) as ws:
            ws.send_json(send("op1"))
            chat = until(ws, "session")["session_id"]
            until(ws, "approval_request")
        with c.websocket_connect(WS) as ws:
            ws.send_json({"type": "send.status", "ops": ["op1"]})
            until(ws, "send_known")
            ws.send_json({"type": "chat.cancel", "session_id": chat})
            assert until(ws, "done")["cancelled"]
            time.sleep(0.1)
            ws.send_json({"type": "send.status", "ops": ["op1"]})
            assert until(ws, "send_known")["state"] == "stopped"


def test_what_waited_for_long_needs_a_second_word(serve):
    with serve("One.") as c, c.websocket_connect(WS) as ws:
        ws.send_json(send("op1", waited_s=3600))
        assert until(ws, "send_known")["state"] == "late"
        assert lines(c.post("/api/chat", json={"text": "Write a.txt", "op": "op1", "waited_s": 3600}, headers=WIN))[0]["state"] == "late" and said(c) == []
        ws.send_json(send("op1", waited_s=3600, confirmed=True))
        until(ws, "done")
        assert said(c) == ["Write a.txt"]


def test_messages_without_an_id_work_as_before(serve):
    with serve("One.", "Two.") as c, c.websocket_connect(WS) as ws:
        for _ in range(2):
            ws.send_json({"type": "chat.send", "text": "Same"})
            assert "op" not in until(ws, "session")
            until(ws, "done")
        assert said(c) == ["Same", "Same"]

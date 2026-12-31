"""Reaching the interface from the user's phone through a private-network proxy (sentient/gateway/phone.py)."""

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from sentient.app import SentientApp
from sentient.gateway import phone, trusted
from sentient.gateway.app import create_app
from tests.conftest import FakeProvider

VIA = {"X-Forwarded-For": "100.64.0.9", "Tailscale-User-Login": "maya@example.com"}
LOCAL = {"Authorization": "Bearer main-token"}


@pytest.fixture
def client(config, isolated_home, monkeypatch):
    monkeypatch.setenv("SENTIENT_GATEWAY_TOKEN", "main-token")
    config.gateway.phone_login = "maya@example.com"
    config.openai_api.enabled = True
    core = SentientApp(config, llm=FakeProvider(), db_path=isolated_home / "p.db", enable_background=False)
    with TestClient(create_app(core)) as c:
        yield c


def pair(c) -> dict:
    code = c.post("/api/phone/code", headers=LOCAL).json()["code"]
    token = c.post("/api/phone/claim", json={"code": code}, headers=VIA).json()["token"]
    return VIA | {"Authorization": f"Bearer {token}"}


def test_a_paired_phone_gets_in_and_nobody_else(client):
    phone_headers = pair(client)
    assert client.get("/api/notifications", headers=phone_headers).status_code == 200
    assert client.get("/api/notifications", headers=VIA).status_code == 401
    # the engine's own token never opens the way in from the network, and a phone's only works there
    assert client.get("/api/notifications", headers=VIA | LOCAL).status_code == 401
    assert client.get("/api/notifications", headers={"Authorization": phone_headers["Authorization"]}).status_code == 401
    # another account of the private network, or a proxy that names none
    assert client.get("/api/notifications", headers=phone_headers | {"Tailscale-User-Login": "eve@example.com"}).status_code == 403
    assert client.get("/api/health", headers={"X-Forwarded-For": "100.64.0.9"}).status_code == 403


def test_this_computer_works_as_before(client):
    assert client.get("/api/notifications", headers=LOCAL).status_code == 200
    assert client.get("/api/notifications").status_code == 401
    client.app.state.sentient.config.gateway.phone_login = ""
    assert client.get("/api/notifications", headers=LOCAL | {"X-Forwarded-For": "10.0.0.2"}).status_code == 200


@pytest.mark.parametrize("path", ["/v1/models", "/hooks/abc", "/node", "/openapi.json", "/docs", "/api/mcp/status", "/api/phone/code", "/x//v1/models", "/api/../v1/models"])
def test_doors_for_programs_on_this_computer_stay_shut(client, path):
    headers = pair(client)
    for method in ("GET", "POST"):
        assert client.request(method, path, headers=headers).status_code in (403, 404)


def test_a_code_works_once_and_not_after_five_wrong_tries(client):
    code = client.post("/api/phone/code", headers=LOCAL).json()["code"]
    assert client.post("/api/phone/claim", json={"code": code}, headers=VIA).status_code == 200
    assert client.post("/api/phone/claim", json={"code": code}, headers=VIA).status_code == 403
    code = client.post("/api/phone/code", headers=LOCAL).json()["code"]
    wrong = "0" * 8 if code != "0" * 8 else "1" * 8
    for _ in range(5):
        assert client.post("/api/phone/claim", json={"code": wrong}, headers=VIA).status_code == 403
    assert client.post("/api/phone/claim", json={"code": code}, headers=VIA).status_code == 403
    assert client.post("/api/phone/code", headers=VIA).status_code in (401, 403)


def test_an_old_code_is_refused(client, monkeypatch):
    code = client.post("/api/phone/code", headers=LOCAL).json()["code"]
    later = phone.time.monotonic() + phone.CODE_SECONDS + 1
    monkeypatch.setattr(phone.time, "monotonic", lambda: later)
    assert client.post("/api/phone/claim", json={"code": code}, headers=VIA).status_code == 403


def test_forgetting_the_phones_also_ends_an_open_connection(client, isolated_home):
    headers = pair(client)
    token = headers["Authorization"][7:]
    assert token not in phone.file().read_text()  # only its hash is kept
    with client.websocket_connect(f"/ws?token={token}", headers=VIA) as ws:
        assert ws.receive_json()["type"] == "hello"
        assert client.delete("/api/phone", headers=LOCAL).json() == {"forgotten": 1}
        ws.send_json({"type": "ping"})
        with pytest.raises(WebSocketDisconnect):
            for _ in range(5):
                ws.receive_json()
    assert client.get("/api/notifications", headers=headers).status_code == 401
    with pytest.raises(WebSocketDisconnect), client.websocket_connect(f"/ws?token={token}", headers=VIA) as ws:
        ws.receive_json()


@pytest.fixture
def ways(monkeypatch):
    """The ways to the phone, each open or not; ``sent`` holds what went over them."""
    state = {"kdeconnect": True, "ntfy": True, "sent": []}

    def way(name):
        async def send(app, code):
            if state[name] is None:
                raise OSError(f"no {code}")
            if state[name]:
                state["sent"].append((name, code))
            return state[name]
        return name, send

    monkeypatch.setattr(trusted, "WAYS", [way("kdeconnect"), way("ntfy")])
    return state


def test_the_sign_in_page_gets_a_code_over_a_known_way_and_never_in_the_answer(client, ways, caplog):
    r = client.post("/api/phone/ask", headers=VIA)
    [(way, code)] = ways["sent"]
    assert r.json() == {"way": "kdeconnect"} and way == "kdeconnect"
    assert code not in r.text and code not in caplog.text
    token = client.post("/api/phone/claim", json={"code": code}, headers=VIA).json()["token"]
    assert client.get("/api/notifications", headers=VIA | {"Authorization": f"Bearer {token}"}).status_code == 200


def test_asking_again_takes_the_other_way_and_only_the_newest_code_works(client, ways):
    for _ in range(2):
        client.post("/api/phone/ask", headers=VIA)
    (first, old), (second, new) = ways["sent"]
    assert (first, second) == ("kdeconnect", "ntfy")
    assert client.post("/api/phone/claim", json={"code": old}, headers=VIA).status_code == (200 if old == new else 403)
    assert client.post("/api/phone/claim", json={"code": new}, headers=VIA).status_code == 200


def test_nobody_else_can_ask_and_not_without_end(client, ways, monkeypatch):
    assert client.post("/api/phone/ask", headers=VIA | {"Tailscale-User-Login": "eve@example.com"}).status_code == 403
    assert client.post("/api/phone/ask").status_code == 403  # a page or program on this computer
    assert not ways["sent"]
    assert [client.post("/api/phone/ask", headers=VIA).status_code for _ in range(4)] == [200, 200, 200, 429]
    later = phone.time.monotonic() + phone.CODE_SECONDS + 1
    monkeypatch.setattr(phone.time, "monotonic", lambda: later)
    assert client.post("/api/phone/ask", headers=VIA).status_code == 200


@pytest.mark.parametrize(("kde", "status"), [(False, 200), (None, 200)])
def test_a_way_that_is_closed_or_fails_is_passed_over(client, ways, caplog, kde, status):
    ways["kdeconnect"] = kde
    assert client.post("/api/phone/ask", headers=VIA).json() == {"way": "ntfy"}
    assert ways["sent"][0][1] not in caplog.text
    ways["ntfy"] = False
    assert client.post("/api/phone/ask", headers=VIA).status_code == 503


def test_without_any_way_set_up_it_says_so(client):
    assert client.post("/api/phone/ask", headers=VIA).status_code == 503


def test_every_new_connection_is_told_on_the_phone(client, monkeypatch):
    core, told = client.app.state.sentient, []

    async def publish(body):
        told.append(body)

    monkeypatch.setattr(core.ntfy, "_publish", publish)
    pair(client)
    assert not told  # ntfy isn't set up
    core.config.ntfy.enabled, core.config.ntfy.topic = True, "agents"
    pair(client)
    assert len(told) == 1 and "click" not in told[0]

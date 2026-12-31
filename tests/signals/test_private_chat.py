"""A private notice is talked about with the model on this computer, which reads the mail behind it. Nobody else hears."""

import asyncio
import json
from datetime import UTC, datetime

import httpx
import pytest
import respx

from sentient.signals import readers
from sentient.signals.readers import Mailbox, _mail_key
from sentient.worklog.readers import Unavailable

BODIES = ["Hi Mia, could you send the offer for 40 chairs by Friday? My password: hunter2secret", "Yes, I will."]


def _mails(root="<a@x>"):
    base = {"thread_id": root, "parents": [], "to": "mia@example.com", "cc": "", "subject": "Chairs", "headers": {}}
    return {
        ("INBOX", 1, 7): base | {"message_id": root, "from": "Eva Klein <eva@shop.example>", "sender_email": "eva@shop.example", "from_me": False,
                                 "date": "2026-12-28T09:00:00+00:00", "body": BODIES[0]},
        ("Sent", 1, 3): base | {"message_id": "<b@x>", "parents": [root], "from": "Mia <mia@example.com>", "sender_email": "mia@example.com",
                                "to": "eva@shop.example", "from_me": True, "date": "2026-12-28T10:00:00+00:00", "body": BODIES[1]},
    }


class Box:
    def select(self, *_, **__): ...
    def logout(self): ...


@pytest.fixture
def mailbox(app, monkeypatch):
    app.config.signals.mail_account, app.config.signals.judge_model = "work", "small"
    app.config.assistant.language, app.config.assistant.user_name = "tr", "Mia"
    monkeypatch.setattr(Mailbox, "_open", lambda self: (Box(), "mia@example.com"))
    app.signals.mailbox().headers = _mails()
    return _mail_key(readers._threads(_mails())[0])


@pytest.fixture
def ollama():
    asked = []

    def answer(request):
        asked.append(json.loads(request.content))
        return httpx.Response(200, content="".join(json.dumps({"message": {"content": t}}) + "\n" for t in ("Eva teklifi ", "cuma bekliyor.")))

    with respx.mock(assert_all_called=False) as mock:
        mock.post("http://localhost:11434/api/chat").mock(side_effect=answer)
        yield asked


async def tell(app, key, source="local") -> str:
    record = await app.proactivity.tell(key=key, kind="signal_waiting_on_you", text="Eva teklifi bekliyor.", value=1.0, why="", source=source, now=datetime.now(UTC))
    return record["notification_id"]


async def ask(app, nid, text) -> str:
    return "".join([p async for p in app.signals.private.ask(nid, text)])


async def test_the_local_model_reads_the_mail_and_keeps_the_thread(app, mailbox, ollama):
    nid = await tell(app, f"{mailbox}:0123")
    assert await ask(app, nid, "Ne istiyor?") == "Eva teklifi cuma bekliyor."
    system = ollama[0]["messages"][0]["content"]
    assert "offer for 40 chairs" in system and "Yes, I will." in system and "Always answer in Turkish" in system
    assert "hunter2secret" not in system  # secrets stay out, also here
    await ask(app, nid, "Ne zamana?")
    assert [m["role"] for m in ollama[1]["messages"]] == ["system", "user", "assistant", "user"]
    assert ollama[1]["messages"][1]["content"] == "Ne istiyor?"


async def test_an_answer_is_kept_when_it_ends_and_when_it_is_stopped(app, mailbox, ollama):
    nid = await tell(app, f"{mailbox}:0123")
    await ask(app, nid, "Ne istiyor?")
    assert [m["text"] for m in await app.signals.private.said(nid)] == ["Ne istiyor?", "Eva teklifi cuma bekliyor."]
    pieces = app.signals.private.ask(nid, "Ne zamana?")
    await anext(pieces)
    await pieces.aclose()
    assert [m["text"] for m in await app.signals.private.said(nid)][2:] == ["Ne zamana?", "Eva teklifi "]


async def test_the_model_reads_ahead_once_when_the_chat_is_opened(app, mailbox, ollama):
    nid, chat = await tell(app, f"{mailbox}:0123"), app.signals.private
    chat.get_ready(nid)
    await asyncio.gather(*chat._keeping)
    chat.get_ready(nid)
    assert len(ollama) == 1 and ollama[0]["options"]["num_predict"] == 1
    await ask(app, nid, "Ne istiyor?")
    assert ollama[1]["messages"][0] == ollama[0]["messages"][0]  # word for word, or the model starts over
    assert len(await chat.said(nid)) == 2


async def test_nothing_of_it_reaches_another_model_or_the_chats(app, mailbox, ollama):
    nid = await tell(app, f"{mailbox}:0123")
    before = len(app.llm.calls) + len(app.llm.text_calls)
    await ask(app, nid, "Ne istiyor?")
    await app.signals.private.said(nid)
    assert len(app.llm.calls) + len(app.llm.text_calls) == before
    for table in ("messages", "sessions", "summaries", "facts"):
        assert (await app.store.fetchone(f"SELECT COUNT(*) AS n FROM {table}"))["n"] == 0
    app.config.models.providers["ollama"].api_base = "https://models.example.com"
    with pytest.raises(Unavailable):
        await ask(app, nid, "Ve?")


async def test_only_private_notices_are_talked_about_here(app, mailbox, ollama):
    nid = await tell(app, "odoo:5", source="signals")
    assert await app.signals.private.notice(nid) is None
    with pytest.raises(Unavailable):
        await ask(app, nid, "Ne istiyor?")
    assert ollama == []


async def test_the_talk_goes_on_when_the_mail_is_gone(app, mailbox, ollama, monkeypatch):
    app.signals.mailbox().headers = {}
    monkeypatch.setattr(Mailbox, "threads", lambda self, days, waiting=frozenset(): ([], "mia@example.com"))
    nid = await tell(app, f"{mailbox}:0123")
    await ask(app, nid, "Ne istiyor?")
    system = ollama[0]["messages"][0]["content"]
    assert "Eva teklifi bekliyor." in system and "can't be read right now" in system


async def test_a_notice_remembers_its_chat_while_that_exists(config, isolated_home, monkeypatch):
    from fastapi.testclient import TestClient

    from sentient.app import SentientApp
    from sentient.gateway.app import create_app
    from tests.conftest import FakeProvider

    monkeypatch.setenv("SENTIENT_GATEWAY_TOKEN", "t")
    core = SentientApp(config, llm=FakeProvider(), db_path=isolated_home / "n.db", enable_background=False)
    with TestClient(create_app(core)) as c:
        c.headers.update({"Authorization": "Bearer t"})
        nid = c.post("/api/notifications", json={"message": "Water the plants"}).json()["id"]
        sid = c.post("/api/sessions", json={}).json()["session_id"]
        assert c.get(f"/api/notifications/{nid}").json()["chat"] is None
        assert c.put(f"/api/notifications/{nid}/chat", json={"session_id": "nope"}).status_code == 404
        assert c.put(f"/api/notifications/{nid}/chat", json={"session_id": sid}).status_code == 200
        assert c.get(f"/api/notifications/{nid}").json()["chat"] == sid
        c.delete(f"/api/sessions/{sid}")
        assert c.get(f"/api/notifications/{nid}").json()["chat"] is None
        assert c.get(f"/api/private-chats/{nid}").status_code == 404  # an ordinary notice has no private chat

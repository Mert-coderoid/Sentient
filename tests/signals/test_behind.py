"""What a notice rests on: the mails whole, and whether the matter is settled by now. All people and mails are made up."""

from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from sentient.ask_tools import find_everywhere, open_source
from sentient.signals import readers
from sentient.signals.readers import Mailbox, _mail_key
from sentient.worklog.readers import Unavailable

ASKED = {
    "de": "Hallo Mia,\n\nkannst du mir bis Freitag das Angebot über 40 Stühle schicken? Passwort: hunter2secret\n\nMit freundlichen Grüßen\nEva",
    "tr": "Merhaba Mia,\n\ncumaya kadar 40 sandalye için teklif gönderir misin? Şifre: hunter2secret\n\nSaygılarımla\nEva",
    "en": "Dear Mia,\n\ncould you send the offer for 40 chairs by Friday? My password: hunter2secret\n\nBest regards\nEva",
}


class Box:
    def select(self, *_, **__): ...
    def logout(self): ...


def mails(text: str, answered: bool, root: str = "<a@x>") -> dict:
    base = {"thread_id": root, "parents": [], "cc": "", "subject": "Chairs", "headers": {}}
    asked = base | {"message_id": root, "from": "Éva Klein <eva@shop.example>", "sender_email": "eva@shop.example", "to": "mia@example.com", "from_me": False,
                    "date": "2026-12-28T09:00:00+00:00", "body": text}
    reply = base | {"message_id": "<b@x>", "parents": [root], "from": "Mia <mia@example.com>", "sender_email": "mia@example.com", "to": "Éva Klein <eva@shop.example>",
                    "from_me": True, "date": "2026-12-28T10:00:00+00:00", "body": "I sent it."}
    return {("INBOX", 1, 7): asked} | ({("Sent", 1, 3): reply} if answered else {})


@pytest.fixture
def mailbox(app, monkeypatch):
    app.config.signals.enabled, app.config.signals.mail_account = True, "work"
    app.config.assistant.user_name = "Mia"
    monkeypatch.setattr(Mailbox, "_open", lambda self: (Box(), "mia@example.com"))

    def put(text: str, answered: bool) -> str:
        held = app.signals.mailbox().headers = mails(text, answered)
        monkeypatch.setattr(Mailbox, "find", lambda self, words, *_, **__: [
            h | {"place": p} for p, h in held.items() if all(w.lower() in f"{h['from']} {h['to']} {h['body']}".lower() for w in words)])
        return _mail_key(readers._threads(dict(held))[0])

    return put


async def tell(app, key: str, source: str = "local") -> str:
    record = await app.proactivity.tell(key=key, kind="signal_waiting_on_you", text="Eva waits for the offer.", value=1.0, why="", source=source, now=datetime.now(UTC))
    return record["notification_id"]


async def ask(app, tool, **arguments) -> dict:
    return await tool.fn(app.agent.tool_context(None, "desktop"), **arguments)


@pytest.mark.parametrize("language", ASKED)
@pytest.mark.parametrize("answered", [True, False])
async def test_the_chat_gets_the_whole_mail_and_knows_whether_it_was_answered(app, mailbox, language, answered):
    nid = await tell(app, f"{mailbox(ASKED[language], answered)}:0123")
    told = await ask(app, open_source, ref=f"notice:{nid}")
    mail = told["mails"][0]
    assert "40" in mail["messages"][0]["text"] and "hunter2secret" not in str(told)
    assert mail["user_answered_the_last_message"] is answered and mail["messages"][-1]["by_the_user"] is answered


async def test_a_matter_closed_since_is_told_as_closed(app, mailbox):
    key = f"{mailbox(ASKED['en'], True)}:0123"
    await app.store.execute("INSERT INTO signals (key, kind, source, project, person, text, private, value, mark, first_seen, last_seen, since, owner, closed_at, closed_as, proof)"
                            " VALUES (?,'asked_of_you','mail','','Eva','Send the offer',1,0.5,'m','2026-12-28','2026-12-28','2026-12-28','me','2026-12-29','done','I sent it.')", (key,))
    matter = (await ask(app, open_source, ref=f"notice:{await tell(app, key)}"))["matters"][0]
    assert matter["open"] is False and matter["closed_because"] == "I sent it."


async def test_a_person_is_found_however_the_name_is_spelled_and_the_mail_opens_whole(app, mailbox):
    mailbox(ASKED["de"], True)
    for name in ("Eva", "éva klein"):
        found = await ask(app, find_everywhere, person=name, sources=["mail"])
        assert [r.get("by_the_user") for r in found["results"]] == [True, None]  # the newest first
    opened = await ask(app, open_source, ref=found["results"][1]["ref"])
    assert "Angebot über 40 Stühle" in opened["messages"][0]["text"] and opened["user_answered_the_last_message"] is True


async def test_a_mailbox_that_is_away_is_said_and_the_notice_still_told(app, mailbox, monkeypatch):
    nid = await tell(app, f"{mailbox(ASKED['en'], False)}:0123")

    def away(*_, **__):
        raise Unavailable("The mailbox stopped answering.")

    monkeypatch.setattr(readers, "one_mail", away)
    told = await ask(app, open_source, ref=f"notice:{nid}")
    assert told["notice"] == "Eva waits for the offer." and "stopped answering" in told["mails_unavailable"] and "mails" not in told


async def test_work_nobody_asked_for_and_chats_without_memory_get_nothing(app, mailbox):
    nid = await tell(app, f"{mailbox(ASKED['en'], False)}:0123")
    unasked = app.agent.tool_context(None, "proactive", origin="proactive")
    assert set(await open_source.fn(unasked, ref=f"notice:{nid}")) == set(await find_everywhere.fn(unasked, words="offer")) == {"error"}
    bare = app.agent.tool_context(None, "desktop")
    bare.memory_allowed = False
    assert bare.withholds("find_everywhere") and bare.withholds("open_source") and bare.withholds("open_duties")


async def test_the_user_sees_the_same_words_as_the_model(config, isolated_home, monkeypatch):
    from sentient.app import SentientApp
    from sentient.gateway.app import create_app
    from tests.conftest import FakeProvider

    monkeypatch.setenv("SENTIENT_GATEWAY_TOKEN", "t")
    monkeypatch.setattr(Mailbox, "_open", lambda self: (Box(), "mia@example.com"))
    core = SentientApp(config, llm=FakeProvider(), db_path=isolated_home / "n.db", enable_background=False)
    with TestClient(create_app(core)) as c:
        c.headers.update({"Authorization": "Bearer t"})
        config.signals.mail_account = "work"
        core.signals.mailbox().headers = mails(ASKED["de"], False)
        nid = c.portal.call(tell, core, f"{_mail_key(readers._threads(mails(ASKED['de'], False))[0])}:1")
        shown = c.get(f"/api/notices/{nid}/mail").json()["messages"]
        assert "Angebot über 40 Stühle" in shown[0]["text"] and shown[0]["mine"] is False
        plain = c.post("/api/notifications", json={"message": "Water the plants"}).json()["id"]
        assert c.get(f"/api/notices/{plain}/mail").status_code == 404
        sid = c.post("/api/sessions", json={}).json()["session_id"]
        assert c.put(f"/api/notifications/{plain}/chat", json={"session_id": sid}).status_code == 200
        assert c.get(f"/api/notifications/{plain}").json()["chat"] == sid
        c.delete(f"/api/sessions/{sid}")
        assert c.get(f"/api/notifications/{plain}").json()["chat"] is None

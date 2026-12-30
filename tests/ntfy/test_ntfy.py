from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest
import respx

from sentient import secrets as keychain
from sentient.app import SentientApp
from sentient.proactivity.service import SuggestionError
from tests.conftest import FakeProvider


@pytest.fixture
async def app(config, monkeypatch):
    config.ntfy.enabled, config.ntfy.reply_topic, config.ntfy.phone_url = True, "answers", "http://10.0.0.2:2586/"
    config.proactivity.quiet_hours = ""
    monkeypatch.setattr(keychain, "get_secret", lambda name, env_var=None: f"value-of-{name}")
    app = SentientApp(config, llm=FakeProvider(), enable_background=False)
    await app.start()
    yield app
    await app.stop()


async def suggest(app, text="Call the plumber", confidence=0.9, **more) -> str:
    s = {"suggestion_type": "nudge", "description": text, "confidence": confidence, "reasoning": "Because of the leak.",
         "action_details": {}, "source_event": {"source": "heartbeat", "event_type": "heartbeat", "summary": ""}, **more}
    record = await app.proactivity._deliver({"suggestion": s, "status": "pending"}, {}, threshold=0.7, now=datetime.now(UTC))
    return record["notification_id"]


async def row(app, nid):
    return dict(await app.store.fetchone("SELECT status, delivered_at FROM proactive_suggestions WHERE notification_id = ?", (nid,)))


@respx.mock
async def test_a_suggestion_goes_out_once_with_buttons_that_only_rate(app):
    post = respx.post("http://127.0.0.1:2586").respond(200)
    nid = await suggest(app)
    assert await app.ntfy.send_waiting() == 1 and await app.ntfy.send_waiting() == 0
    body = json.loads(post.calls[0].request.content)
    assert body["message"] == "Call the plumber" and body["sequence_id"] == nid
    assert [a["body"] for a in body["actions"]] == [f"s:{nid} useful", f"s:{nid} useless", f"s:{nid} more"]
    assert {a["url"] for a in body["actions"]} == {"http://10.0.0.2:2586/answers"}
    assert post.calls[0].request.headers["authorization"] == "Bearer value-of-ntfy_token"
    assert {a["headers"]["Authorization"] for a in body["actions"]} == {"Bearer value-of-ntfy_reply_write_token"}


@respx.mock
async def test_a_failed_send_is_tried_again(app):
    respx.post("http://127.0.0.1:2586").side_effect = [respx.MockResponse(500), respx.MockResponse(200)]
    await suggest(app)
    with pytest.raises(Exception, match="500"):
        await app.ntfy.send_waiting()
    assert await app.ntfy.send_waiting() == 1


@respx.mock
async def test_details_replace_the_message_and_offer_the_other_answers(app):
    post = respx.post("http://127.0.0.1:2586").respond(200)
    nid = await suggest(app)
    await app.ntfy.send_waiting()
    assert await app.ntfy.on_reply(f"s:{nid} more")
    body = json.loads(post.calls[1].request.content)
    assert body["sequence_id"] == nid and "Because of the leak." in body["message"]
    assert [a["label"] for a in body["actions"]] == ["I knew that", "Wrong", "Later"]


@respx.mock
async def test_answers_are_stored_and_never_start_anything(app):
    respx.post("http://127.0.0.1:2586").respond(200)
    nid = await suggest(app)
    assert not await app.ntfy.on_reply(f"s:{nid} useful")  # never sent to the phone: no answer can be real
    await app.ntfy.send_waiting()
    for bad in ("", "12 done", f"s:{nid} approve", f"s:{'0' * 32} useful", f"s:{nid} useful extra"):
        assert not await app.ntfy.on_reply(bad)
    assert await app.ntfy.on_reply(f"s:{nid} useful")
    assert (await row(app, nid))["status"] == "pending"  # still open, nothing was started
    assert await app.store.fetchone("SELECT 1 FROM tasks") is None
    assert await app.proactivity.preference_scores() == {"nudge": 1}
    await app.ntfy.on_reply(f"s:{nid} wrong")  # changed their mind: the first answer no longer counts
    assert await app.proactivity.preference_scores() == {"nudge": -1}
    assert (await row(app, nid))["status"] == "dismissed"
    await app.ntfy.on_reply(f"s:{nid} known")
    assert await app.proactivity.preference_scores() == {"nudge": 0}
    values = [r["value"] for r in await app.store.fetchall("SELECT value FROM proactive_feedback ORDER BY id")]
    assert values == ["useful", "wrong", "known"]


@respx.mock
async def test_later_brings_it_back(app):
    post = respx.post("http://127.0.0.1:2586").respond(200)
    nid = await suggest(app)
    await app.ntfy.send_waiting()
    await app.ntfy.on_reply(f"s:{nid} later")
    assert (await row(app, nid))["status"] == "snoozed"
    now = datetime.now(UTC)
    assert await app.proactivity.wake_snoozed(now + timedelta(hours=2)) == 0
    app.config.proactivity.quiet_hours = "00:00-23:59"
    assert await app.proactivity.wake_snoozed(now + timedelta(hours=4)) == 0
    app.config.proactivity.quiet_hours = ""
    assert await app.proactivity.wake_snoozed(now + timedelta(hours=4)) == 1
    assert await app.ntfy.send_waiting() == 1 and post.call_count == 2


async def test_rating_checks_its_input(app):
    nid = await suggest(app)
    for args, status in (((nid, "great"), 400), (("nope", "useful"), 404)):
        with pytest.raises(SuggestionError) as exc:
            await app.proactivity.rate(*args)
        assert exc.value.status == status


@respx.mock
async def test_answers_given_while_off_are_read_once(app):
    respx.post("http://127.0.0.1:2586").respond(200)
    nid = await suggest(app)
    await app.ntfy.send_waiting()
    await app.store.set_meta("ntfy.last_reply", "old")
    lines = [{"id": "o", "event": "open"}, {"id": "a1", "event": "message", "message": f"s:{nid} known"}, {"id": "k", "event": "keepalive"}]
    get = respx.get("http://127.0.0.1:2586/answers/json").respond(200, text="\n".join(map(json.dumps, lines)))
    await app.ntfy._read_replies()
    assert get.calls[0].request.url.params["since"] == "old" and (await row(app, nid))["status"] == "dismissed"
    assert await app.store.get_meta("ntfy.last_reply") == "a1"

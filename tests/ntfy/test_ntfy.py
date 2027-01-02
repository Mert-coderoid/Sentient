from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest
import respx

from sentient import secrets as keychain
from sentient.app import SentientApp
from sentient.proactivity.service import SuggestionError
from sentient.signals import ledger
from sentient.signals.readers import Signal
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
async def test_a_tap_opens_a_chat_about_it_once_the_interface_has_an_address(app):
    post = respx.post("http://127.0.0.1:2586").respond(200)
    await suggest(app)
    await app.ntfy.send_waiting()
    app.config.gateway.phone_url = "https://pc.example/"
    nid = await suggest(app, "Water the plants")
    await app.ntfy.send_waiting()
    first, second = (json.loads(c.request.content) for c in post.calls)
    assert "click" not in first and second["click"] == f"https://pc.example/#/chat?about={nid}"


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


# ---------------------------------------------------------------- how the duty stands is not how good the notice was
async def notice(app, key="mail:t:1", private=True) -> str:
    """A notice about an open duty, sent to the phone."""
    now = datetime.now(UTC)
    await app.signals._store([Signal("waiting_on_you", key, "mail", "", "Send Ann the plan", private, 0.9, "1")], now)
    await app.proactivity.tell(key=key, kind="signal_waiting_on_you", text="Ann waits for the plan", value=0.9, why="Said today.", source="local", now=now)
    await app.ntfy.send_waiting()
    return (await app.store.fetchone("SELECT notification_id AS nid FROM proactive_suggestions WHERE item_id = ?", (key,)))["nid"]


async def duty(app) -> dict:
    return dict(await app.store.fetchone("SELECT closed_as, postponed_to, next_check FROM signals"))


def buttons(post) -> list[str]:
    return [a["body"].split()[1] for a in json.loads(post.calls[-1].request.content)["actions"]]


@respx.mock
async def test_a_duty_is_done_or_dropped_from_the_phone_and_can_be_taken_back(app):
    post = respx.post("http://127.0.0.1:2586").respond(200)
    nid = await notice(app)
    assert buttons(post) == ["done", "postpone", "more"]
    assert await app.ntfy.on_reply(f"s:{nid} done")
    assert (await duty(app))["closed_as"] == "done" and buttons(post) == ["open", "rate"]
    assert json.loads(post.calls[-1].request.content)["priority"] == 2  # an answer to a button makes no noise
    assert await app.ntfy.on_reply(f"s:{nid} open") and (await duty(app))["closed_as"] is None
    assert await app.ntfy.on_reply(f"s:{nid} more") and buttons(post) == ["dropped", "wrong", "rate"]
    assert await app.ntfy.on_reply(f"s:{nid} dropped") and (await duty(app))["closed_as"] == "dropped"
    assert not await app.ntfy.on_reply(f"s:{nid} done")  # already over
    assert await app.store.fetchall("SELECT * FROM proactive_feedback") == [] and await app.proactivity.preference_scores() == {}
    assert (await app.signals.report(1))["duties"]["closed_by_mistake"] == 0


@respx.mock
async def test_a_rating_leaves_the_duty_as_it_is(app):
    post = respx.post("http://127.0.0.1:2586").respond(200)
    nid = await notice(app)
    first = json.loads(post.calls[-1].request.content)["priority"]
    assert await app.ntfy.on_reply(f"s:{nid} rate") and buttons(post) == ["useful", "useless", "known"]
    assert json.loads(post.calls[-1].request.content)["priority"] == first  # a quieter one moves out of sight before it is answered
    assert (await app.signals.report(1))["pressed_on_phone"] == {"rate": 1}  # asked to rate, no rating yet
    assert await app.ntfy.on_reply(f"s:{nid} useless")
    assert (await duty(app))["closed_as"] is None and await app.proactivity.preference_scores() == {"signal_waiting_on_you": -1}
    assert await app.ntfy.on_reply(f"s:{nid} done")  # the notice is gone, its duty can still be answered
    assert (await duty(app))["closed_as"] == "done" and await app.proactivity.preference_scores() == {"signal_waiting_on_you": -1}


@respx.mock
async def test_a_postponed_duty_comes_back_on_the_chosen_day(app):
    post = respx.post("http://127.0.0.1:2586").respond(200)
    app.config.signals.enabled, app.config.signals.gap_minutes, app.config.assistant.timezone = True, 0, "UTC"
    nid = await notice(app)
    assert await app.ntfy.on_reply(f"s:{nid} postpone") and buttons(post) == ["day", "days", "week"]
    assert (await duty(app))["postponed_to"] is None  # nothing chosen yet
    assert await app.ntfy.on_reply(f"s:{nid} days")
    day = (datetime.now(UTC) + timedelta(days=3)).date()
    state = await duty(app)
    assert state["closed_as"] is None and state["postponed_to"][:10] == state["next_check"][:10] == day.isoformat()
    assert (await row(app, nid))["status"] == "replaced"
    now = datetime(day.year, day.month, day.day, 9, tzinfo=UTC)
    app.signals._words = lambda r, now, beside: told()

    async def told():
        return "Ann still waits", ""

    await app.store.execute("UPDATE signals SET done_when = 'reply', told_at = '2026'")
    assert await app.signals.tell_next(now - timedelta(days=1)) is None
    assert await app.signals.tell_next(now) == "mail:t:1"
    assert await app.signals.tell_next(now + timedelta(hours=2)) is None


@respx.mock
async def test_whether_two_things_belong_together_is_answered_from_the_phone(app):
    post = respx.post("http://127.0.0.1:2586").respond(200)
    now = datetime.now(UTC)
    await app.signals._store([Signal("todo", "note:1", "journal", "garden", "Fix the export", False, 0.8, "1")], now)
    await app.store.execute("INSERT INTO signal_evidence(key, ref, source, at, stage, line, private, how, judged_at) VALUES('note:1', 'commit:a|b', 'git', ?, 'tested', 'x', 0, 'meaning', ?)",
                            (now.isoformat(), now.isoformat()))
    await app.proactivity.tell(key="link:note:1|commit:a|b", kind="link_check", text="One matter?", value=0.8, why="", source="signals", now=now)
    await app.ntfy.send_waiting()
    assert buttons(post) == ["same", "apart"]
    nid = (await app.store.fetchone("SELECT notification_id AS nid FROM proactive_suggestions"))["nid"]
    assert not await app.ntfy.on_reply(f"s:{nid} done")
    assert await app.ntfy.on_reply(f"s:{nid} apart")
    assert (await app.store.fetchone("SELECT related FROM signal_evidence"))["related"] == 0
    assert (await app.signals.report(1))["links"]["meaning"]["wrong"] == 1 and await app.proactivity.preference_scores() == {}


@respx.mock
async def test_a_suggestion_without_a_duty_has_no_duty_buttons(app):
    respx.post("http://127.0.0.1:2586").respond(200)
    nid = await suggest(app)
    await app.ntfy.send_waiting()
    for answer in ("done", "dropped", "open", "day", "same", "apart", "postpone", "rate", "approve"):
        assert not await app.ntfy.on_reply(f"s:{nid} {answer}")
    assert (await row(app, nid))["status"] == "pending"


def test_a_label_left_out_keeps_its_word(app):
    app.config.ntfy.labels = {"done": "Bitti"}
    assert [a["label"] for a in app.ntfy._message("0" * 32, "x", ("done", "postpone"))["actions"]] == ["Bitti", "Postpone"]


@respx.mock
async def test_a_closing_is_confirmed_or_taken_back_from_the_phone(app):
    post = respx.post("http://127.0.0.1:2586").respond(200)
    now = datetime.now(UTC)
    for key, answer, closed, right in (("mail:a:1", "yes", "done", 1), ("mail:b:1", "notyet", None, 0)):
        await app.signals._store([Signal("promised", key, "mail", "", "Send the plan", True, 0.8, "1")], now)
        await ledger.close(app, key, "done", "sent", now, by="reply", shown_at=now.isoformat())
        number = (await app.signals.closings())[0]["id"]
        await app.proactivity.tell(key=f"closing:{number}", kind="closing_check", text=f"Is it done? {key}", value=0.8, why="", source="local", now=now)
        await app.ntfy.send_waiting()
        assert buttons(post) == ["yes", "notyet"]
        nid = (await app.store.fetchone("SELECT notification_id AS nid FROM proactive_suggestions WHERE item_id = ?", (f"closing:{number}",)))["nid"]
        assert not await app.ntfy.on_reply(f"s:{nid} done") and await app.ntfy.on_reply(f"s:{nid} {answer}")
        assert (await app.store.fetchone("SELECT closed_as FROM signals WHERE key = ?", (key,)))["closed_as"] == closed
        assert (await app.store.fetchone("SELECT right FROM signal_closings WHERE id = ?", (number,)))["right"] == right
    assert (await app.signals.report(1))["closings"]["by_models"]["wrong_share"] == 0.5 and await app.proactivity.preference_scores() == {}

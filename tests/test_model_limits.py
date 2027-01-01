"""Hard limits for paid models (``sentient.llm.limits``), against a stand-in for the Anthropic API on this computer."""

from __future__ import annotations

import asyncio
import contextlib
import json
import sqlite3
import threading
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import litellm
import pytest

from sentient.app import SentientApp
from sentient.config.schema import ModelLimit, ProviderConfig, SentientConfig
from sentient.llm import jobs
from sentient.llm.limits import CallLimits, create_ledger, ledger_path, measure
from sentient.llm.provider import BudgetReached, LimitsUnavailable, ProviderError

BIG, SMALL = "anthropic/claude-sonnet-5-6", "anthropic/claude-haiku-5-5"
ASK = [{"role": "user", "content": "hello"}]


class Api:
    """Answers like the Messages API and keeps every request it got."""

    def __init__(self):
        self.requests: list[dict] = []
        self.status, self.delay = 200, 0.0
        self.usage = {"input_tokens": 100, "cache_creation_input_tokens": 50, "cache_read_input_tokens": 30, "output_tokens": 7}
        api = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["content-length"])))
                api.requests.append(body)
                threading.Event().wait(api.delay)
                stream = body.get("stream") and api.status == 200
                self.send_response(api.status)
                self.send_header("content-type", "text/event-stream" if stream else "application/json")
                self.end_headers()
                if api.status != 200:
                    self.wfile.write(b'{"type":"error","error":{"type":"api_error","message":"no"}}')
                    return
                message = {"id": "m", "type": "message", "role": "assistant", "model": body["model"], "usage": api.usage}
                if not stream:
                    text = [{"type": "text", "text": '{"a": 1}'}]
                    self.wfile.write(json.dumps({**message, "content": text, "stop_reason": "end_turn"}).encode())
                    return
                for event in (
                    {"type": "message_start", "message": {**message, "content": [], "stop_reason": None}},
                    {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
                    {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "hi"}},
                    {"type": "content_block_stop", "index": 0},
                    {"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": {"output_tokens": 7}},
                    {"type": "message_stop"},
                ):
                    self.wfile.write(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n".encode())
                    self.wfile.flush()

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()


@pytest.fixture
def api():
    a = Api()
    yield a
    a.server.shutdown()


@pytest.fixture
async def app(api, isolated_home, monkeypatch):
    # LiteLLM keeps one client for all streams: over aiohttp, a later test's respx mock couldn't catch it
    monkeypatch.setattr(litellm, "disable_aiohttp_transport", True)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-only")
    cfg = SentientConfig()
    m = cfg.models
    m.providers["anthropic"] = ProviderConfig(api_base=f"http://127.0.0.1:{api.server.server_port}", api_key_env="ANTHROPIC_API_KEY")
    m.roles.primary, m.roles.fast = BIG, SMALL
    m.limits.enabled, m.limits.monthly_usd = True, 30.0
    m.limits.models = {
        BIG: ModelLimit(input_usd=2, output_usd=10, cache_write_usd=2.5, cache_read_usd=0.1, daily_automatic_calls=4,
                        max_input_tokens=15_000, max_output_tokens=6_000),
        SMALL: ModelLimit(input_usd=0.1, output_usd=0.5, cache_write_usd=0.125, cache_read_usd=0.01,
                          daily_automatic_calls=12, max_input_tokens=6_000, max_output_tokens=3_000),
    }
    a = SentientApp(cfg, db_path=isolated_home / "limits.db", enable_background=False)
    await a.start()
    create_ledger(ledger_path(m.limits))
    yield a
    await a.stop()


def rows(app) -> list[dict]:
    db = sqlite3.connect(ledger_path(app.config.models.limits))
    db.row_factory = sqlite3.Row
    out = [dict(r) for r in db.execute("SELECT * FROM calls ORDER BY id")]
    db.close()
    return out


async def refused(app, api, match: str, role: str = "fast", messages=ASK, **kwargs) -> None:
    before = len(api.requests)
    with pytest.raises(ProviderError, match=match):
        await app.llm.complete_text(role, messages, **kwargs)
    assert len(api.requests) == before


async def test_a_call_is_priced_with_its_cache_share_and_capped(app, api):
    await app.llm.complete_text("primary", ASK)
    [r] = rows(app)
    assert (r["input"], r["cache_write"], r["cache_read"], r["output"]) == (100, 50, 30, 7)
    # a model LiteLLM has no price for is still priced
    assert r["cost_usd"] == pytest.approx((100 * 2 + 50 * 2.5 + 30 * 0.1 + 7 * 10) / 1e6)
    assert await app.spending.month_spent() == pytest.approx(r["cost_usd"])
    assert api.requests[0]["max_tokens"] == 6_000
    assert (r["status"], r["purpose"], r["automatic"], r["environment"]) == ("ok", "interactive", 1, "live")


async def test_a_streamed_reply_is_counted_the_same_way(app, api):
    with jobs.as_kind("chat"):
        async for _ in app.llm.stream("primary", ASK):
            pass
    [r] = rows(app)
    assert (r["status"], r["automatic"], r["output"]) == ("ok", 0, 7)
    assert r["cost_usd"] < 0.001


async def test_automatic_calls_stop_at_the_daily_number_and_chats_go_on(app, api):
    for _ in range(4):
        await app.llm.complete_json("primary", ASK)
    await refused(app, api, "automatic calls for today", role="primary")
    with jobs.as_kind("chat"):
        await app.llm.complete_text("primary", ASK)
    assert len(api.requests) == 5


async def test_calls_at_the_same_time_cannot_pass_a_limit_together(app, api):
    api.delay = 0.2
    done = await asyncio.gather(*(app.llm.complete_text("fast", ASK) for _ in range(30)), return_exceptions=True)
    assert sum(isinstance(d, str) for d in done) == len(api.requests) == 12


async def test_calls_at_the_same_time_cannot_pass_the_month_together(app, api):
    api.delay = 0.2
    one = 0.0627  # a short primary call may cost this much at most
    app.config.models.limits.monthly_usd = 3 * one + 0.01
    with jobs.as_kind("chat"):
        done = await asyncio.gather(*(app.llm.complete_text("primary", ASK) for _ in range(10)), return_exceptions=True)
    assert sum(isinstance(d, str) for d in done) == len(api.requests) == 3


def test_many_threads_never_reserve_more_than_the_limit(app):
    limits = CallLimits(app.config.models.limits)
    start, granted = threading.Barrier(16), []

    def worker():
        start.wait()
        for _ in range(20):
            with contextlib.suppress(BudgetReached):
                granted.append(limits.reserve(SMALL, "fast", ASK, None, purpose="memory", component="test", automatic=True))

    threads = [threading.Thread(target=worker) for _ in range(16)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(granted) == 12


async def test_the_month_refuses_before_sending(app, api):
    app.config.models.limits.monthly_usd = 0.01
    await refused(app, api, "wasn't sent", role="primary")


async def test_a_new_month_starts_empty_and_an_old_one_is_kept(app, api):
    await app.llm.complete_text("fast", ASK)
    db = sqlite3.connect(ledger_path(app.config.models.limits))
    old = datetime.now(UTC) - timedelta(days=40)
    db.execute("UPDATE calls SET month = ?, day = ?, cost_usd = 30", (old.strftime("%Y-%m"), old.strftime("%Y-%m-%d")))
    db.commit()
    db.close()
    await app.llm.complete_text("fast", ASK)
    assert len(rows(app)) == 2


async def test_long_requests_are_refused(app, api):
    await refused(app, api, "tokens long", messages=[{"role": "user", "content": "ş" * 6_001}])
    with pytest.raises(LimitsUnavailable, match="no known size"):
        measure([{"role": "user", "content": [{"type": "file", "file": {}}]}], None)


@pytest.mark.parametrize("damage", ["missing", "garbage", "version"])
async def test_nothing_is_sent_without_a_readable_ledger(app, api, damage):
    path = ledger_path(app.config.models.limits)
    if damage == "missing":
        path.unlink()
    elif damage == "garbage":
        path.write_bytes(b"not a database" * 100)
    else:
        db = sqlite3.connect(path)
        db.execute("PRAGMA user_version = 99")
        db.close()
    await refused(app, api, "ledger")
    assert damage != "missing" or not path.exists()  # asking never makes a new, empty one


@pytest.mark.parametrize("model", ["openai/gpt-5", "claude-code/sonnet", "chatgpt/gpt-5", "ollama_chat/gpt-oss:120b-cloud",
                                   "anthropic/claude-opus-5-6"])
async def test_models_that_are_not_listed_are_refused(app, api, model):
    app.config.models.experimental_claude_code = app.config.models.claude_code_everywhere = True  # a plan is no way out
    await refused(app, api, "not on the list", model=model)


async def test_a_fallback_to_another_provider_is_refused(app, api):
    app.config.models.fallbacks = {"fast": ["openai/gpt-5"]}
    api.status = 529
    with pytest.raises(ProviderError):
        await app.llm.complete_text("fast", ASK)
    assert len(api.requests) == 1  # one try, no hidden retry, no other provider
    assert [r["model"] for r in rows(app)] == [SMALL]


async def test_embeddings_never_leave_this_computer(app):
    with pytest.raises(ProviderError):
        await app.llm.embed(["x"], model="openai/text-embedding-3-small")


async def test_errors_count_and_unknown_outcomes_keep_their_reservation(app, api):
    api.status = 400
    with pytest.raises(ProviderError):
        await app.llm.complete_text("fast", ASK)
    api.status = 500
    with pytest.raises(ProviderError):
        await app.llm.complete_text("fast", ASK)
    api.status, api.delay = 200, 5
    task = asyncio.create_task(app.llm.complete_text("fast", ASK))
    while len(api.requests) < 3:
        await asyncio.sleep(0.02)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    a, b, c = rows(app)
    assert [r["status"] for r in (a, b, c)] == ["error"] * 3
    assert a["cost_usd"] == 0.0
    assert b["cost_usd"] is None and c["cost_usd"] is None
    assert CallLimits(app.config.models.limits).report()["month_usd"] == pytest.approx(b["reserved_usd"] + c["reserved_usd"], abs=1e-4)


async def test_a_stopped_stream_keeps_its_reservation(app, api):
    with jobs.as_kind("chat"):
        stream = app.llm.stream("primary", ASK)
        await anext(stream)
        await stream.aclose()
    [r] = rows(app)
    assert r["status"] == "error" and r["cost_usd"] is None and r["reserved_usd"] > 0.06


async def test_tests_and_live_use_share_the_month_but_tests_have_their_own_number(app, api):
    limits = app.config.models.limits
    limits.environment, limits.daily_test_calls, limits.monthly_test_usd = "test", 2, 1.0
    with jobs.as_kind("chat"):
        await app.llm.complete_text("fast", ASK)
        await app.llm.complete_text("fast", ASK)
        await refused(app, api, "test calls")
        limits.environment = "live"
        await app.llm.complete_text("fast", ASK)
    assert [r["environment"] for r in rows(app)] == ["test", "test", "live"]


async def test_tests_leave_the_automatic_calls_and_the_month_to_live_use(app, api):
    limits = app.config.models.limits
    limits.environment = "test"
    await refused(app, api, "test setups", role="primary")  # nothing is set aside for tests by itself
    limits.monthly_test_usd = 1.0
    await refused(app, api, "kept for live use", role="primary")
    limits.models[BIG].daily_test_automatic_calls = 1
    await app.llm.complete_text("primary", ASK)
    await refused(app, api, "kept for live use", role="primary")
    limits.environment = "live"
    for _ in range(3):
        await app.llm.complete_text("primary", ASK)
    await refused(app, api, "automatic calls for today", role="primary")  # both together still stay within the day's number
    limits.environment, limits.monthly_test_usd = "test", 0.05
    with jobs.as_kind("chat"):
        await refused(app, api, "test setups", role="primary")
    assert [r["environment"] for r in rows(app)] == ["test", "live", "live", "live"]


async def test_an_existing_ledger_is_never_replaced(app, api):
    await app.llm.complete_text("fast", ASK)
    assert create_ledger(ledger_path(app.config.models.limits)) is False
    assert len(rows(app)) == 1


async def test_without_limits_nothing_changes(app, api):
    app.config.models.limits.enabled = False
    await app.llm.complete_text("fast", ASK)
    assert api.requests[0]["max_tokens"] > 3_000
    assert rows(app) == []


async def test_every_refusal_says_which_limit_it_was(app, api):
    limits = app.config.models.limits
    calls = CallLimits(limits)

    def refused(messages=ASK, model=BIG, automatic=False) -> str:
        with pytest.raises(BudgetReached) as e:
            calls.reserve(model, "primary", messages, None, purpose="chat", component="chat", automatic=automatic)
        return e.value.code

    assert refused([{"role": "user", "content": "x" * 200_000}]) == "request_too_long"
    assert refused(model="anthropic/unknown") == "limits_unavailable"
    limits.models[BIG].daily_automatic_calls = 0
    assert refused(automatic=True) == "daily_limit"
    limits.monthly_usd = 0.0001
    assert refused() == "budget_reached"
    ledger_path(limits).unlink()
    assert refused() == "limits_unavailable"
    assert api.requests == []

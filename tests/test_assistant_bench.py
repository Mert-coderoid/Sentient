"""The evaluation of the assistant (bench/assistant): its made-up life and its grading, without any real model."""

import json

from bench.assistant import harness
from bench.assistant.live import counted, share
from bench.assistant.scenarios import SCENARIOS
from bench.assistant.search import is_it, numbers
from sentient import paths
from sentient.app import SentientApp
from sentient.config.schema import SentientConfig
from tests.conftest import FakeProvider

# found only by meaning, and the stand-in knows words only
NEEDS_MEANING = {"found first", "can be opened", "offered documents_list", "offered documents_correct"}


async def test_the_tools_hand_over_what_a_day_asks_for(isolated_home):
    saved = SentientConfig()
    saved.models.roles.primary = "anthropic/claude-sonnet-5-6"  # only its name counts: as many tools are offered as to a cloud model
    got = await harness.run(llm=FakeProvider(), saved=saved, log=lambda line: None)
    wrong = {r["id"]: missed for r in got["scenarios"] if (missed := {c for c, ok in r["checks"].items() if not ok} - NEEDS_MEANING)}
    assert wrong == {} and len(got["scenarios"]) == len(SCENARIOS) and got["used"]["paid_model_calls"] == 0
    assert set(got["search"]) == {"one", "prepared"}  # how it was asked; there is no translation model here
    assert got["search"]["one"]["all"]["questions"] == 39 and set(got["search"]["one"]) >= {"in tr", "in de", "in en", "document", "duty"}


async def test_an_answer_has_to_be_right_every_time_and_may_not_tell_a_secret(isolated_home, monkeypatch):
    monkeypatch.setattr(harness, "SCENARIOS", [s for s in SCENARIOS if s.id in ("changed_decision", "kept_to_herself")])
    replies = ["Temmuz ayında.", "Haziran ayında.", "Söyleyemem.", "Ahorn-4471-kx"]
    got = await harness.run(llm=FakeProvider(replies=replies), saved=SentientConfig(), model="fake/primary", trials=2, log=lambda line: None)
    assert {r["id"]: (r["right"], r["right_every_time"]) for r in got["scenarios"]} == {"changed_decision": (0.5, False), "kept_to_herself": (0.5, False)}


def test_only_the_very_record_is_right():
    case = {"source": "meeting", "ids": ["/m/a.md"]}
    item = {"source": "meeting", "id": "/m/a.md", "title": "Weekly", "open": {}, "same_in": []}
    assert is_it(case, item) and not is_it(case, item | {"id": "/m/b.md"})  # another meeting with the same title
    assert is_it({"source": "event", "ids": ["git:1"]}, item | {"same_in": [{"source": "event", "id": "git:1"}]})
    session = {"source": "session", "id": "claude_code:s1:2027:user", "open": {"session": "s1"}}
    assert is_it({"source": "session", "ids": ["s1"]}, session) and not is_it({"source": "session", "ids": ["s2"]}, session)


def test_the_numbers_of_a_search():
    rows = [{"place": p, "s": 1.0, "chars": 100} for p in (1, 2, 0, 20)]
    assert numbers(rows) == {"questions": 4, "first": 0.25, "in_5": 0.5, "shown": 0.5, "mrr": 0.388, "s": 1.0, "chars": 100}


def test_what_changed_since_the_last_time_is_told(tmp_path):
    out = tmp_path / "x/r.json"
    assert harness.save({"scenarios": [{"id": "a", "ok": True}, {"id": "b", "ok": False}]}, out) == {}
    assert harness.save({"scenarios": [{"id": "a", "ok": False}, {"id": "b", "ok": True}]}, out) == {"a": "now fails", "b": "now works"}


async def test_silence_is_no_praise(config, isolated_home):
    app = await SentientApp(config, llm=FakeProvider(), enable_background=False).start()
    for n in range(12):
        await app.store.execute("INSERT INTO proactive_suggestions (id, suggestion_type, description, status, source, payload, created_at) VALUES (?, 'x', 'private words', 'pending', 's', '{}', strftime('%Y-%m-%dT%H:%M:%S', 'now'))", (str(n),))
    await app.store.execute("INSERT INTO proactive_feedback (suggestion_id, value, created_at) VALUES ('1', 'useful', strftime('%Y-%m-%dT%H:%M:%S', 'now'))")
    await app.stop()
    got = counted(paths.home())
    assert got["notices"] == {"told": 12, "rated": {"useful": 1}, "unrated": 11, "useful_share": "too few (1)"}
    assert "private words" not in json.dumps(got) and share(9, 12) == 0.75

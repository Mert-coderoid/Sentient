"""What the user deleted or corrected isn't learned again by itself; their own later word brings it back."""

import json

import pytest

from sentient.memory import review
from tests.memory.test_user_model import _say, _seed

LATE = "Maya works late into the night."


def reads(app, statement: str, *evidence: str) -> None:
    app.fake.json_replies.append({"operations": [{"op": "add", "dimension": "routines", "statement": statement, "evidence": list(evidence)}], "summary": ""})


async def statements(app) -> list[str]:
    return [i["statement"] for i in (await app.user_model.get_state())["insights"]]


async def test_a_deleted_insight_stays_away_until_the_user_says_it_again(app):
    late = (await _seed(app))["late"]
    await app.user_model.delete_insight(late["id"], by_user=True)
    await app.store.execute("UPDATE messages SET created_at = '2026-01-01T00:00:00+00:00'")
    for key in ("messages", "facts", "summaries"):
        await app.store.set_meta(f"user_model.{key}_mark", "")
    reads(app, LATE, "m2")  # the old evidence, read once more
    assert (await app.user_model.refresh())["added"] == 0 and LATE not in await statements(app)
    assert await app.user_model.pending_count() == 0
    await _say(app, "I work late into the night again these days")
    reads(app, LATE, "m1")
    assert (await app.user_model.refresh())["held"] == 1  # the user decides
    [waits] = await app.user_model.pending_insights()
    await app.user_model.approve_insight(waits["id"])
    assert LATE in await statements(app) and await app.user_model.turned_down.since(LATE) is None


async def test_turning_a_held_insight_down_counts_too(app):
    await app.user_model.import_insight("Maya collects old maps of Lisbon", source="import:x")
    [waits] = await app.user_model.pending_insights()
    await app.user_model.discard_insight(waits["id"])
    assert await app.user_model.import_insight("Maya collects old maps of Lisbon", source="import:x") is None


async def test_a_corrected_insight_keeps_the_correction(app):
    short = (await _seed(app))["short"]
    await app.user_model.update_insight(short["id"], statement="Maya prefers long, detailed answers.")
    await _say(app, "one more thing")
    reads(app, "Maya prefers short, direct answers.")
    await app.user_model.refresh()
    assert [s for s in await statements(app) if "answers" in s] == ["Maya prefers long, detailed answers."]


async def test_another_wording_of_the_same_evidence_is_recognised_but_other_evidence_is_not(app):
    gone, other = [{"kind": "note", "ref": "a.md", "quote": "late again"}], [{"kind": "note", "ref": "b.md", "quote": "night shift"}]
    down = app.user_model.turned_down
    await down.add(LATE, gone)
    reworded = "Maya often works until late."
    assert await down.since(reworded, gone) and not await down.since(reworded, other) and not await down.since("Maya has a dog called Rex", gone)


async def test_only_fingerprints_are_kept(app):
    await app.user_model.turned_down.add("Maya sees Doctor Okafor", [{"kind": "note", "ref": "secret.md", "quote": "Okafor"}])
    row = dict(await app.store.fetchone("SELECT * FROM memory_turned_down"))
    assert not any(w in json.dumps(row).lower() for w in ("okafo", "doctor", "secret"))


async def test_a_deleted_memory_is_not_picked_up_from_an_old_text(app):
    fact = "Maya plays the cello on Sundays"
    first = await app.memory.remember(fact, source="manual", use_llm=False)
    await app.memory.erase(first["id"], by_user=True)
    assert (await app.memory.remember(fact, source="folder:x", use_llm=False))["action"] == "SKIP"
    # the assistant alone may only propose it; the user's own words store it
    held = await app.memory.remember(fact, use_llm=False, own_words="what do I do on Sundays?")
    assert held["status"] == "pending"
    assert await review.discard(app, "fact", str(held["id"]))
    again = await app.memory.remember(fact, use_llm=False, own_words="I am Maya and Maya plays the cello on Sundays again")
    assert again["action"] == "ADD" and again.get("status") != "pending"
    assert (await app.memory.remember("Maya plays the cello on Sundays, in a quartet", source="folder:x", use_llm=False))["action"] != "SKIP"


async def test_a_corrected_memory_does_not_change_back(app):
    first = await app.memory.remember("Maya starts school in June", source="manual", use_llm=False)
    await app.memory.update_content(first["id"], "Maya starts school in July", use_llm=False)
    await app.memory.remember("Maya starts school in June", source="folder:x", use_llm=False)
    assert (await app.memory.get_fact(first["id"]))["content"] == "Maya starts school in July"


async def test_what_runs_out_by_itself_may_be_learned_again(app):
    first = await app.memory.remember("Maya visits Porto this week", source="folder:x", use_llm=False)
    await app.memory.erase(first["id"])
    assert (await app.memory.remember("Maya visits Porto this week", source="folder:x", use_llm=False))["action"] == "ADD"


async def test_a_decision_keeps_its_reason_its_end_and_what_it_replaced(app):
    from sentient.tools.builtin.memory_tool import _validity

    first = await app.memory.remember("Maya reviews code on Monday", source="manual", use_llm=False)
    await app.memory.explain(first["id"], "the team meets on Tuesday", "2099-03-01")
    await app.memory.update_content(first["id"], "Maya reviews code on Friday", use_llm=False)
    await app.memory.explain(first["id"], "", "someday")
    got = _validity(await app.memory.get_fact(first["id"]))
    assert got["before"] == "Maya reviews code on Monday" and got["since"]


@pytest.fixture
def projects(app, tmp_path):
    for name in ("Birdhouse", "Lighthouse"):
        (tmp_path / "work" / name).mkdir(parents=True)
    app.config.worklog.enabled, app.config.worklog.roots = True, [str(tmp_path / "work")]
    app.config.worklog.shared_projects = ["Birdhouse", "Lighthouse"]
    return tmp_path / "work"


async def test_how_one_project_is_handled_stays_out_of_the_others(app, projects):
    um, seen = app.user_model, [{"kind": "note", "ref": str(projects / "Birdhouse/notes.md"), "quote": "x"}]
    rule = await um.add_insight("Maya wants English reports for Birdhouse", "work_style")
    fact = await um.add_insight("Maya leads the Birdhouse project", "context")
    only = await um._insert("Maya dislikes long tables", "dislikes", confidence=0.7, status="active", source="inferred", evidence=seen)

    async def shown(text, scope=None):
        block, used = await um.context_with_sources(text, scope=scope)
        return {u["id"] for u in used}, block

    ids, block = await shown("write the Lighthouse report")
    assert rule["id"] not in ids and fact["id"] in ids and "long tables (seen only in Birdhouse)" in block
    for ids, block in (await shown("write the Birdhouse report"), await shown("write the report", "Birdhouse")):
        assert rule["id"] in ids and "seen only" not in block and only["id"] in ids

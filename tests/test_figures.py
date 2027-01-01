"""Exact figures: nothing is counted twice, guessed or left out without a word, and the past is told as it stood."""

import json
import subprocess
from datetime import UTC, datetime, timedelta

import pytest

from sentient.app import SentientApp
from sentient.ask_tools import count_up
from sentient.documents.details import total_of
from sentient.figures import spans
from sentient.signals import attachments
from tests.conftest import FakeProvider


def bill(number: str, total: str, day: str = "01.12.2026", to: str = "Can Örnek", head: str = "Rechnung", goods: str = "Kopfhörer") -> str:
    return f"{head} Nr. {number}\nRechnungsdatum: {day}\n{to}\n1 {goods}\n{total}\n"


@pytest.fixture
async def app(config, isolated_home, tmp_path, monkeypatch):
    monkeypatch.setattr(attachments, "words", lambda name, data, *_: (data.decode("utf-8"), ""))
    (tmp_path / "papers").mkdir()
    for name in ("garden", "secret"):
        (tmp_path / f"work/{name}").mkdir(parents=True)
    (tmp_path / "claude/x").mkdir(parents=True)
    config.assistant.timezone = "UTC"
    config.documents.enabled, config.documents.folders = True, [str(tmp_path / "papers")]
    config.signals.enabled, config.meeting_texts.my_names = True, ["Can Örnek"]
    config.worklog.enabled, config.worklog.roots, config.worklog.shared_projects = True, [str(tmp_path / "work")], ["garden"]
    config.worklog.claude_code_dir, config.worklog.codex_dir = str(tmp_path / "claude"), ""
    a = await SentientApp(config, llm=FakeProvider(), enable_background=False).start()
    yield a
    await a.stop()


async def ask(app, what: str, **wanted) -> dict:
    return await count_up.fn(app.agent.tool_context(None, "desktop"), what=what, **wanted)


# ---------------------------------------------------------------------------- money
@pytest.mark.parametrize(("text", "total"), [
    ("Nettobetrag 100,00 EUR\nMwSt 19% 19,00 EUR\nGesamt 119,00 EUR", "119.00 EUR"),
    ("Gesamt netto 1.000,00 €\n20 % KDV 200,00 €\nTOPLAM 1.200,00 €", "1200.00 EUR"),
    ("Rechnungsbetrag: 1.234,56 €", "1234.56 EUR"),
    ("Grand total $1,234.56", "1234.56 USD"),
    ("Genel Toplam 2.500,00 TL", "2500.00 TRY"),
    ("Gesamt 3 Artikel, 45,90 EUR", ""),  # may be a page or a line
    ("Zwischensumme 50,00 EUR", ""),
    ("Gesamtbetrag 12,50", ""),  # in which currency?
    ("IBAN DE00 1234 zu zahlen bis 31.12.2026", ""),
])
def test_a_total_is_read_only_when_the_paper_proves_it(text, total):
    assert total_of(text)[0] == total


async def test_bills_are_summed_by_currency_and_what_is_not_counted_is_told(app, tmp_path):
    papers = tmp_path / "papers"
    for name, text in {
        "a": bill("A-1001", "Rechnungsbetrag 100,10 EUR"), "a copy": bill("A-1001", "Rechnungsbetrag 100,10 EUR") + "\n", "b": bill("B-2002", "Rechnungsbetrag 50,20 EUR", goods="Lampe"),
        "c": bill("C-3003", "Grand total 20.00 USD"), "d": bill("D-4004", "siehe Anlage"), "e": bill("E-5005", "Rechnungsbetrag 900,00 EUR", to="Orion GmbH"),
        "f": bill("F-6006", "Rechnungsbetrag 30,00 EUR", head="Gutschrift zur Rechnung"), "g": bill("G-7007", "Rechnungsbetrag 7,00 EUR", day="01.02.2026"),
        "own": "Can Örnek Beratung\n" + bill("Z-9009", "Rechnungsbetrag 400,00 EUR", to="Orion GmbH"), "h": "Angebot\nCan Örnek\nGesamtbetrag 5.000,00 EUR\n",
    }.items():
        (papers / f"{name}.txt").write_text(text)
    await app.documents.look()
    got = await ask(app, "spending", since="2026-07-01", until="2026-12-31")
    assert got["billed"] == {"EUR": "150.30", "USD": "20.00"} and got["bills_counted"] == 3
    assert got["left_out"] == {"second_copies": 1, "amount_unknown": 1, "recipient_unknown": 1, "perhaps_written_by_the_user": 1, "credit_notes": 1}
    assert (await ask(app, "spending", about="lampe"))["billed"] == {"EUR": "50.20"}
    chosen = [b["id"] for b in got["bills"] if b["name"] in ("b.txt", "c.txt")]
    assert (await ask(app, "spending", ids=chosen))["billed"] == {"EUR": "50.20", "USD": "20.00"}
    paper = next(b["id"] for b in got["bills"] if b["name"] == "b.txt")
    await app.store.execute("UPDATE document_fields SET origin = 'model' WHERE doc = ? AND name = 'amount'", (paper,))
    got = await ask(app, "spending", ids=chosen)
    assert got["bills_counted"] == 1 and len(got["billed"]) == 1 and len(got["only_read_by_a_model"]) == 1  # never in one sum with what is proven


async def paper(app, tmp_path, name: str, text: str, **fields) -> str:
    """One bill among the papers, with what the user said about it."""
    (tmp_path / "papers" / f"{name}.txt").write_text(text)
    await app.documents.look()
    doc = (await app.store.fetchone("SELECT id FROM documents WHERE name = ?", (f"{name}.txt",)))["id"]
    for field, value in fields.items():
        assert await app.documents.set_field(doc, field, value)
    return doc


async def first(app, doc: str, place: str) -> None:
    """Give a paper the id that is read before or after every other one."""
    for table, column in (("documents", "id"), ("document_fields", "doc"), ("document_places", "doc"), ("document_versions", "doc")):
        await app.store.execute(f"UPDATE {table} SET {column} = ? WHERE {column} = ?", (place, doc))


@pytest.mark.parametrize("place", ["0", "~"])
async def test_a_copy_that_cannot_be_read_hides_no_amount_whichever_comes_first(app, tmp_path, place):
    bad = await paper(app, tmp_path, "scan", bill("A-1001", "siehe Anlage"), sender="Nordfunk GmbH")
    await paper(app, tmp_path, "mail", bill("A-1001", "Rechnungsbetrag 100,10 EUR"), sender="Nordfunk GmbH")
    await first(app, bad, place)
    got = await ask(app, "spending")
    assert got["billed"] == {"EUR": "100.10"} and got["left_out"] == {"second_copies": 1} and got["bills"][0]["name"] == "mail.txt"


@pytest.mark.parametrize("place", ["0", "~"])
async def test_copies_that_name_two_amounts_are_not_guessed(app, tmp_path, place):
    one = await paper(app, tmp_path, "a", bill("A-1001", "Rechnungsbetrag 100,10 EUR"), sender="Nordfunk GmbH")
    await paper(app, tmp_path, "b", bill("A-1001", "Rechnungsbetrag 110,10 EUR"), sender="Nordfunk GmbH")
    await first(app, one, place)
    got = await ask(app, "spending")
    assert got["billed"] == {} and got["left_out"]["copies_disagree"] == 1 and got["bills"][0]["amount"] == "100.10 EUR or 110.10 EUR"
    await app.documents.set_field(place, "amount", "110.10 EUR")
    assert (await ask(app, "spending"))["billed"] == {"EUR": "110.10"}  # the user's word goes before what was read


async def test_one_number_from_two_firms_is_two_bills(app, tmp_path):
    await paper(app, tmp_path, "a", bill("R-10001", "Rechnungsbetrag 100,00 EUR"))
    await paper(app, tmp_path, "b", bill("R-10001", "Rechnungsbetrag 7,00 EUR"))  # nobody knows who sent them
    assert (await ask(app, "spending"))["billed"] == {"EUR": "107.00"}
    await paper(app, tmp_path, "c", bill("R-10001", "Rechnungsbetrag 7,00 EUR") + "Kopie\n", sender="Becker KG")
    got = await ask(app, "spending")
    assert got["billed"] == {"EUR": "107.00"} and got["left_out"] == {"second_copies": 1}
    await paper(app, tmp_path, "d", bill("R-10001", "Rechnungsbetrag 7,00 EUR") + "Danke\n", sender="Becker AG")
    assert (await ask(app, "spending"))["billed"] == {"EUR": "114.00"}


async def test_a_bill_of_somebody_else_stays_out_also_when_it_is_asked_for(app, tmp_path):
    theirs = await paper(app, tmp_path, "theirs", bill("E-5005", "Rechnungsbetrag 900,00 EUR", to="Orion GmbH"), recipient="Orion GmbH")
    nobody = await paper(app, tmp_path, "nobody", bill("E-5006", "Rechnungsbetrag 80,00 EUR", to="Empfang"))
    got = await ask(app, "spending", ids=[theirs, nobody])
    assert got["billed"] == {} and got["left_out"] == {"addressed_to_somebody_else": 1, "recipient_unknown": 1}
    assert {b["name"]: b["not_counted"] for b in got["bills"]} == {"theirs.txt": "addressed to somebody else", "nobody.txt": "recipient unknown"}
    got = await ask(app, "spending")
    assert got["bills"] == [] and [b["id"] for b in got["perhaps_the_users"]] == [nobody] and "not what was paid" in got["covers"]
    await app.documents.set_field(nobody, "recipient", "Can Örnek")
    assert (await ask(app, "spending"))["billed"] == {"EUR": "80.00"}


async def test_a_name_among_other_words_is_no_address(app, tmp_path):
    await paper(app, tmp_path, "work", bill("E-5007", "Rechnungsbetrag 960,00 EUR", to="Orion GmbH", goods="Can Örnek Beratung vor Ort im Lager acht Stunden"))
    got = await ask(app, "spending")
    assert got["billed"] == {} and got["left_out"] == {"recipient_unknown": 1}


async def test_a_paper_that_only_mentions_a_bill_is_not_one(app, tmp_path):
    await paper(app, tmp_path, "hours", "November\nCan Örnek\nDiese Stunden stehen auf der naechsten Rechnung\nRechnungsbetrag 400,00 EUR\n")
    got = await ask(app, "spending")
    assert got["billed"] == {} and got["left_out"] == {"perhaps_no_bill": 1} and got["bills"][0]["not_counted"] == "perhaps no bill"


# ---------------------------------------------------------------------------- time
def test_two_sessions_side_by_side_do_not_make_a_day_longer():
    start = datetime(2026, 12, 1, 9, tzinfo=UTC)
    found = spans([(start + timedelta(minutes=m), p) for m, p in ((0, "a"), (10, "b"), (20, "a"), (20, "a"), (200, "b"))])
    assert {p: sum(d.values(), timedelta()) for p, d in found.items()} == {"a": timedelta(minutes=15), "b": timedelta(minutes=15)}


async def test_time_comes_from_messages_and_commits_and_a_private_project_is_not_named(app, tmp_path):
    lines = [{"uuid": str(i), "type": "user", "origin": {"kind": "human"}, "message": {"role": "user", "content": "go on"}, "timestamp": f"2026-12-01T09:{m:02}:00Z", "cwd": str(tmp_path / f"work/{p}")}
             for i, (m, p) in enumerate(((0, "garden"), (25, "garden"), (40, "secret")))]
    (tmp_path / "claude/x/s.jsonl").write_text("".join(json.dumps(line, separators=(",", ":")) + "\n" for line in lines))
    git = ["git", "-C", str(tmp_path / "work/garden")]
    for args in (["init", "-q"], ["config", "user.email", "me@example.org"], ["config", "user.name", "Me"], ["commit", "-q", "--allow-empty", "-m", "Build"]):
        subprocess.run([*git, *args], check=True, capture_output=True, env={"PATH": "/usr/bin:/bin", "GIT_COMMITTER_DATE": "2026-12-03T09:00:00Z", "GIT_AUTHOR_DATE": "2026-12-03T09:00:00Z"})
    got = await ask(app, "time", since="2026-12-01", until="2026-12-05")
    assert [(p["project"], p["hours"], p["days"]) for p in got["projects"]] == [("garden", 0.6, 2)] and got["hours_in_projects_kept_back"] == 0.2
    assert "secret" not in json.dumps(got)
    assert (await ask(app, "time", since="2026-12-02", until="2026-12-05"))["projects"][0]["hours"] == 0.1


# ---------------------------------------------------------------------------- open work and the past
async def duty(app, key: str, *, source="meeting", project="garden", private=0, since="2026-12-01", seen="", closed=None, owner="me", text=""):
    await app.store.execute("INSERT INTO signals (key, kind, source, project, person, text, private, value, mark, first_seen, last_seen, since, closed_at, closed_as, owner, done_when)"
                            " VALUES (?,'todo',?,?,'',?,?,0.5,'m',?,?,?,?,?,?,'report')",
                            (key, source, project, text or key, private, f"{seen or since}T08:00:00+00:00", f"{seen or since}T08:00:00+00:00", since, closed, "done" if closed else None, owner))


async def test_open_work_is_counted_not_sampled(app):
    for n in range(40):
        await duty(app, f"m{n}", project="garden" if n else "shed")
    await duty(app, "theirs", owner="them")
    await duty(app, "task", source="odoo")
    await duty(app, "hidden", source="browser", private=1)
    await duty(app, "over", closed="2026-12-20T08:00:00+00:00")
    got = await ask(app, "open_work")
    assert got["open"] == 42 and [(g["about"], g["user_acts"], g["waits_for_others"]) for g in got["groups"]] == [("garden", 40, 1), ("shed", 1, 0)]
    assert sum(len(g["items"]) for g in got["groups"]) == 25 and (await ask(app, "promises"))["open"] == 41


async def test_a_day_in_the_past_is_told_as_it_stood(app):
    await duty(app, "send the list", closed="2026-12-20T08:00:00+00:00")
    await duty(app, "found later", since="2026-12-05", seen="2026-12-28")
    await duty(app, "not yet", since="2026-12-15")
    await duty(app, "a page", source="browser", private=1)
    got = await ask(app, "as_of", until="2026-12-10")
    assert {d["text"]: (d.get("over_on"), d.get("learned_only_on")) for d in got["open_then"]} == {"send the list": ("2026-12-20", None), "found later": (None, "2026-12-28")}
    assert [d["text"] for d in (await ask(app, "as_of", until="2026-12-10", about="LIST"))["open_then"]] == ["send the list"]
    assert {d["text"] for d in (await ask(app, "as_of", until="2026-12-25"))["open_then"]} == {"found later", "not yet"}


async def said(app, text: str, day: str, scope: str = "garden", source: str = "journal") -> dict:
    return await app.memory.remember(text, source=source, use_llm=False, scope=scope, ref={"kind": "note", "day": day, "quote": text})


async def test_an_old_decision_that_arrives_late_is_history_and_not_news(app):
    new = await said(app, "Mira starts school in July", "2026-12-20")
    late = await said(app, "Mira starts school in June", "2026-12-01")
    assert late["history_of"] == new["id"] and (await app.memory.get_fact(new["id"]))["content"] == "Mira starts school in July"
    assert [f["content"] for f in await app.memory.active_facts()] == ["Mira starts school in July"]
    held = (await ask(app, "as_of", until="2026-12-10"))["held_then"]
    assert [(f["text"], f["over_on"], f["now"]) for f in held] == [("Mira starts school in June", "2026-12-20", "Mira starts school in July")]
    assert [f["text"] for f in (await ask(app, "as_of", until="2026-12-21"))["held_then"]] == ["Mira starts school in July"]


async def test_a_changed_mind_keeps_what_held_before(app):
    first = await said(app, "Mira starts school in June", "2026-12-01")
    then = await said(app, "Mira starts school in July", "2026-12-20")
    assert then["action"] == "UPDATE" and then["id"] == first["id"]
    assert [(f["text"], f["now"]) for f in (await ask(app, "as_of", until="2026-12-10"))["held_then"]] == [("Mira starts school in June", "Mira starts school in July")]
    assert [f["text"] for f in (await ask(app, "as_of", until="2026-12-20"))["held_then"]] == ["Mira starts school in July"]
    assert (await said(app, "Mira starts school in May", "2026-11-10"))["history_of"] == first["id"]  # older than both
    for day, month in (("2026-11-20", "May"), ("2026-12-10", "June"), ("2026-12-25", "July")):
        assert [f["text"] for f in (await ask(app, "as_of", until=day))["held_then"]] == [f"Mira starts school in {month}"], day


async def test_memories_of_a_project_kept_back_are_not_told(app):
    await said(app, "The secret plan is blue", "2026-12-01", scope="secret")
    assert (await ask(app, "as_of", until="2026-12-10"))["held_then"] == []


async def test_it_answers_only_the_user_and_only_its_own_questions(app):
    context = app.agent.tool_context(None, "desktop")
    assert "error" in await ask(app, "DROP TABLE signals") and "error" in await ask(app, "spending", since="May")
    context.origin = "task"
    assert "error" in await count_up.fn(context, what="spending")
    app.config.documents.enabled = False
    assert "error" in await ask(app, "spending")

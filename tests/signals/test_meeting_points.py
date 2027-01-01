"""Tasks and decisions out of meeting notes: read on this computer, inside the day's questions, and nobody's duty without a name."""

from __future__ import annotations

from datetime import timedelta

import pytest

from sentient.meeting_texts import points
from sentient.signals.prepare import prepare
from tests.signals.test_signals import NOW, look, rows

NOTES = """# Shop call

## Decisions
- We keep the blue label for all boxes

## Next steps
- [ ] Mia sends the price list by 2026-09-21
- [ ] Tom orders the new shelves
- [ ] Somebody checks the delivery address
- [x] Mia booked the meeting room

| a | b |
"""


@pytest.fixture
def notes(app, local, tmp_path):
    folder = tmp_path / "work/garden-shop/meetings"
    folder.mkdir(parents=True)
    cfg = app.config
    cfg.worklog.roots, cfg.meeting_texts.enabled, cfg.meeting_texts.points_days = [str(tmp_path / "work")], True, 60

    def write(days: int, text: str = NOTES, name: str = "notes.md"):
        path = folder / f"{(NOW - timedelta(days=days)).date()}-{name}"
        path.write_text(text)
        return path

    return write


async def ready(app) -> None:
    await app.meeting_texts.start()
    await app.meeting_texts.look()


def said(line: int, kind: str, who: str = "") -> dict:
    return {"line": line, "kind": kind, "who": who}


def test_lines_keep_their_heading_and_what_is_done_is_left_out():
    found = points.lines(NOTES)
    assert [(n.heading, n.text.split()[0]) for n in found] == [("Decisions", "We"), ("Next steps", "Mia"), ("Next steps", "Tom"), ("Next steps", "Somebody")]


@pytest.mark.parametrize(("heading", "kind"), [
    ("Next steps", "task"), ("Offene Aufgaben", "task"), ("Nächste Schritte", "task"), ("Yapılacaklar", "task"), ("YAPILACAKLAR", "task"), ("To-dos", "task"),
    ("Erledigte Aufgaben", "change"), ("Tamamlanan görevler", "change"), ("Yapılanlar", "change"), ("Wishes", "change"), ("", "change")])
async def test_the_writers_own_to_do_list_says_what_a_task_is(heading, kind):
    class Model:
        async def ask(self, *a, **k):
            return {"lines": [said(1, "change", "Tom"), said(2, "none")]}

    part = [points.NoteLine("Labels: weight and not pieces", heading), points.NoteLine("The shop is open now", heading)]
    [found] = await points.pick(Model(), part, "Mia Gardener")
    assert (found.kind, found.owner) == (kind, "unclear" if kind == "task" else "")  # nobody's duty: Tom doesn't stand there


@pytest.mark.parametrize(("text", "heading", "who", "owner"), [
    ("Mia sends the list", "", "Mia", "me"), ("Mia Gardener sends the list", "", "Mia Gardener", "me"), ("Tom orders it", "", "Tom", "them"),
    ("orders the shelves", "Tom", "Tom", "them"), ("orders the shelves", "", "Tom", "unclear"), ("we send the list", "", "we", "unclear"),
    ("I will send the list", "", "", "unclear"), ("Mia and Tom send the list", "", "Mia and Tom", "unclear"),
])
def test_a_duty_needs_a_name_that_stands_there(text, heading, who, owner):
    assert points.point("task", points.NoteLine(text, heading), who, "Mia Gardener").owner == owner


async def test_named_tasks_become_private_duties_and_the_rest_is_only_shown(app, local, notes):
    file = notes(2)
    await ready(app)
    local.kinds = [said(1, "decision"), said(2, "task", "Mia"), said(3, "task", "Tom"), said(4, "task", "Somebody else")]
    await look(app)
    found = {r["kind"]: r for r in await rows(app)}
    assert set(found) == {"todo", "waiting_on_them"} and all(r["private"] and r["source"] == "meeting" for r in found.values())
    assert found["todo"]["due_at"] == "2026-09-21" and found["waiting_on_them"]["person"] == "Tom"
    assert [p["owner"] for p in await app.meeting_texts.agreed(file=str(file))] == ["", "me", "them", "unclear"]
    assert await app.signals.shared() == []
    asked = len(local.asked)
    await look(app)
    assert "lines" not in local.asked[asked:]  # read once
    about = await prepare(app, "garden-shop", now=NOW)
    assert [d["text"] for d in about.decided] == ["We keep the blue label for all boxes"] and len(about.mine) == 1


async def test_an_old_meeting_opens_no_duty_and_a_transcript_is_not_read(app, local, notes):
    notes(30)
    notes(1, "We will send it tomorrow I promise you that", "transcript.txt")
    await ready(app)
    local.kinds = [said(2, "task", "Mia")]
    await look(app)
    assert await rows(app) == [] and local.asked.count("lines") == 1
    assert len(await app.meeting_texts.agreed(project="garden-shop")) == 1


TABLE = """## Tasks
| Who | What | By | State |
|---|:---:|---|---|
| Tom | order **the shelves** | 12.09. | open |
| Mia | paint the door | | done |
| Ann | book the van | 13.09. | [x] |
| Eva | call the printer | | not done yet |

| Size | Price |
|---|---|
| 40 cm wide | 12 euros |
"""


def test_a_table_about_tasks_is_read_row_by_row_and_a_price_list_is_not():
    assert [(n.heading, n.text) for n in points.lines(TABLE)] == [
        ("Tasks", "Who: Tom · What: order the shelves · By: 12.09. · State: open"), ("Tasks", "Who: Eva · What: call the printer · State: not done yet")]
    assert points.lines("| Kim | Görev |\n|---|---|\n| Tom | Rafları kurar |")[0].text == "Kim: Tom · Görev: Rafları kurar"  # the file ends with it
    assert points.lines("```\n| Who | What |\n|---|---|\n| Tom | orders the shelves |\n```") == points.lines("| Who | What |\n| Tom | orders it |") == []


@pytest.mark.parametrize(("who", "owner"), [
    ("Mia", "me"), ("Mia Gardener", "me"), ("Gardener, Mia", "me"), ("MIA GARDENER", "me"), ("Mrs Mia Gardener", "me"), ("Mia Hanım", "me"), ("Mia G.", "me"),
    ("Mia Stone", "them"), ("Mia S.", "them"), ("Mia GmbH", "them"), ("Tom", "them"), ("Garden Ltd", "them"), ("Tom, Ann", "them"), ("Mia Stone and Tom", "them"),
    ("Frau Gardener", "unclear"), ("Tom Gardener", "unclear"), ("M. Gardener", "unclear"), ("Mia Gardener Stone", "unclear"),
    ("Mia, Tom", "unclear"), ("Mia und Tom", "unclear"), ("Tom/Mia", "unclear")])
def test_whose_task_it_is(who, owner):
    assert points.whose(who, ["Mia", "Mia Gardener"]) == owner


def test_with_only_a_first_name_known_a_surname_settles_nothing():
    assert [points.whose(w, "Mia") for w in ("Mia", "Mia Bey", "Mia Stone", "Tom")] == ["me", "me", "unclear", "them"]
    assert points.whose("Yılmaz", ["Can Yilmaz"]) == "unclear" and points.whose("Can Yılmaz", ["Can Yilmaz"]) == "me"


async def test_notes_found_in_time_are_read_however_long_they_wait(app, local, notes):
    app.config.meeting_texts.points_days = 7
    file, old = notes(6), notes(20, NOTES.replace("blue", "red"), "old.md")
    await ready(app)
    today = NOW.date()
    assert (await app.meeting_texts.unread(today))[0].path == file
    late = today + timedelta(days=30)
    found = await app.meeting_texts.unread(late)
    assert found[0].path == file  # the window is long over, and nobody had a question to spare
    await app.meeting_texts.keep_points(found[0], found[1], [])
    assert await app.meeting_texts.unread(late) is None
    assert (await app.meeting_texts.read_to_end(late))[0].path == file and await app.meeting_texts.settle(found[0])
    assert await app.meeting_texts.read_to_end(late) is None
    assert [r["file"] for r in await app.meeting_texts.app.store.fetchall("SELECT file FROM meeting_due")] == [str(file)] and old.exists()


async def read_all(app, days: int = 0) -> None:
    for _ in range(4):
        await look(app, NOW + timedelta(days=days))


async def test_notes_changed_long_after_they_were_read_are_read_again_and_others_are_not(app, local, notes):
    app.config.meeting_texts.points_days = 7
    file, other = notes(2), notes(3, "# Other\n- [ ] Tom paints the whole fence green\n", "other.md")
    await ready(app)
    local.kinds = [said(1, "decision")]
    await read_all(app)
    asked = local.asked.count("lines")
    file.write_text(NOTES.replace("blue", "green"))
    await app.meeting_texts.look()
    await read_all(app, 40)
    assert [p["text"] for p in await app.meeting_texts.agreed(file=str(file))] == ["We keep the green label for all boxes"]
    assert local.asked.count("lines") == asked + 1  # the other file has not changed
    await app.meeting_texts.stop()
    await ready(app)
    await read_all(app, 41)
    assert local.asked.count("lines") == asked + 1 and other.exists()


async def test_notes_that_cant_be_read_for_a_while_lose_nothing(app, local, notes, monkeypatch):
    from sentient.files import extract

    file = notes(2)
    await ready(app)
    local.kinds = [said(1, "decision"), said(2, "task", "Mia")]
    await read_all(app)
    before, duties, asked = await app.meeting_texts.agreed(file=str(file)), await rows(app), local.asked.count("lines")
    assert len(before) == 2 and len(duties) == 1

    def locked(*a, **k):
        raise OSError("the drive sleeps")

    with monkeypatch.context() as m:
        m.setattr(extract, "extract_text", locked)
        m.setattr("sentient.meeting_texts.files.extract_text", locked)
        file.write_text(NOTES.replace("blue", "green"))
        await app.meeting_texts.look()
        assert [x.day for x in app.meeting_texts._meetings()] == [str((NOW - timedelta(days=2)).date())]
        await read_all(app)
        assert await app.meeting_texts.agreed(file=str(file)) == before and local.asked.count("lines") == asked
    file.write_text("")  # a program that saves empties the file first
    await app.meeting_texts.look()
    await read_all(app)
    assert await app.meeting_texts.agreed(file=str(file)) == before
    file.write_text(NOTES.replace("blue", "green"))
    await app.meeting_texts.look()
    await read_all(app)
    assert "green" in (await app.meeting_texts.agreed(file=str(file)))[0]["text"]
    assert [(r["key"], r["closed_at"]) for r in await rows(app)] == [(r["key"], r["closed_at"]) for r in duties]


@pytest.mark.parametrize(("new", "closed", "texts"), [
    (NOTES.replace("blue", "green"), [None], 1),                                             # another line changed
    (NOTES.replace("- [ ] Mia sends", "- [x] Mia sends"), ["gone"], 1),                      # ticked
    (NOTES.replace("- [ ] Mia sends the price list by 2026-09-21\n", ""), ["gone"], 1)])    # taken out
async def test_a_duty_follows_its_line(app, local, notes, new, closed, texts):
    file = notes(2)
    await ready(app)
    local.kinds = [said(2, "task", "Mia")]
    await read_all(app)
    assert [r["closed_at"] for r in await rows(app)] == [None]
    file.write_text(new)
    await app.meeting_texts.look()
    if closed != [None]:
        local.kinds = []
    await read_all(app)
    assert [r["closed_as"] for r in await rows(app)] == closed and len(await rows(app)) == texts


async def test_what_the_user_closed_stays_closed_when_the_notes_change(app, local, notes):
    from sentient.signals.ledger import close

    file = notes(2)
    await ready(app)
    local.kinds = [said(2, "task", "Mia")]
    await read_all(app)
    [duty] = await rows(app)
    await close(app, duty["key"], "done", "The user said so", NOW, by="user")
    file.write_text(NOTES.replace("blue", "green"))
    await app.meeting_texts.look()
    await read_all(app)
    assert [r["closed_as"] for r in await rows(app)] == ["done"]


async def test_moved_notes_are_not_read_by_the_model_again(app, local, notes):
    file = notes(2)
    await ready(app)
    local.kinds = [said(1, "decision")]
    await read_all(app)
    asked = local.asked.count("lines")
    new = file.with_name(f"{file.name[:10]}-renamed.md")
    file.rename(new)
    await app.meeting_texts.look()
    await read_all(app)
    assert local.asked.count("lines") == asked
    assert [p["file"] for p in await app.meeting_texts.agreed(project="garden-shop")] == [str(new)]


async def test_the_client_met_next_comes_first_and_the_oldest_gets_its_turn(app, local, notes, tmp_path):
    from sentient.signals.ledger import Ledger

    for project, days in (("corner-cafe", 20), ("book-barn", 1)):
        folder = tmp_path / "work" / project / "meetings"
        folder.mkdir(parents=True)
        (folder / f"{(NOW - timedelta(days=days)).date()}-n.md").write_text(f"# {project}\n- We paint the front of {project} in white\n")
    oldest = notes(40)
    await ready(app)
    await app.store.execute("INSERT INTO signal_meetings(id, start, end, all_day, title, private, people, mark, first_seen) VALUES('m', ?, ?, 0, 'Corner cafe', 0, '[]', '', '')",
                            ((NOW + timedelta(days=1)).isoformat(), (NOW + timedelta(days=1, hours=1)).isoformat()))
    book, read = Ledger(app, None, None, NOW), []
    await book.weigh_projects()
    assert book.meets_soon

    async def nothing(lines):
        return []

    book.points = nothing
    for _ in range(4):
        before = {r["file"] for r in await app.meeting_texts.app.store.fetchall("SELECT file FROM meeting_read")}
        await app.signals._agreed(book, NOW)
        read += {r["file"] for r in await app.meeting_texts.app.store.fetchall("SELECT file FROM meeting_read")} - before
    assert ["corner-cafe" in read[0], "book-barn" in read[1], read[2]] == [True, True, str(oldest)]


async def test_waiting_notes_that_are_gone_or_unusable_hold_nothing_up(app, local, notes):
    file = notes(6)
    await ready(app)
    m, part, _ = await app.meeting_texts.unread(NOW.date())
    for _ in range(3):
        await app.meeting_texts.keep_points(m, part, None)
    assert await app.meeting_texts.unread(NOW.date()) is None
    file.write_text(NOTES.replace("blue", "green"))
    file.unlink()
    await app.meeting_texts.look()
    assert await app.meeting_texts.unread(NOW.date()) is None


async def test_changed_notes_are_read_again_and_a_used_up_day_waits(app, local, notes):
    app.config.signals.judgements_per_day = 0
    file = notes(2)
    await ready(app)
    await look(app)
    assert not local.asked
    app.config.signals.judgements_per_day = 60
    local.kinds = [said(1, "decision")]
    await look(app)
    file.write_text(NOTES.replace("blue", "green"))
    await app.meeting_texts.look()
    await look(app)
    assert [p["text"] for p in await app.meeting_texts.agreed(file=str(file))] == ["We keep the green label for all boxes"]


OFFER, FENCE = "# A\n## Next steps\n- [ ] Mia sends the offer to Ann\n- [ ] Mia counts the boxes\n", "# B\n## Next steps\n- [ ] Mia paints the whole fence green\n"


async def state(app) -> dict[str, str | None]:
    return {r["text"]: r["closed_as"] for r in await rows(app)}


async def again(app) -> None:
    await app.meeting_texts.look()
    await read_all(app)


@pytest.fixture
async def two(app, local, notes):
    """Two meetings with one client on one day, both read to the end."""
    files = notes(2, OFFER, "offer.md"), notes(2, FENCE, "fence.md")
    await ready(app)
    local.kinds = [said(1, "task", "Mia"), said(2, "task", "Mia")]
    await read_all(app)
    return files


async def test_two_meetings_of_one_day_dont_end_each_others_duties(app, local, two):
    offer, fence = two
    assert await state(app) == {"Mia sends the offer to Ann": None, "Mia counts the boxes": None, "Mia paints the whole fence green": None}
    fence.write_text("# B\n## Next steps\n- [x] Mia paints the whole fence green\n")
    await again(app)
    assert await state(app) == {"Mia sends the offer to Ann": None, "Mia counts the boxes": None, "Mia paints the whole fence green": "gone"}
    fence.write_text(FENCE)  # ticked by mistake
    await again(app)
    offer.write_text(OFFER.replace("- [ ] Mia counts", "- [x] Mia counts"))
    await again(app)
    assert await state(app) == {"Mia sends the offer to Ann": None, "Mia counts the boxes": "gone", "Mia paints the whole fence green": None}


async def test_a_copy_is_no_second_duty_and_it_ends_with_the_last_file_that_says_it(app, local, two):
    offer, _ = two
    copy = offer.with_name(offer.name.replace("offer", "copy"))
    copy.write_text(OFFER)
    await again(app)
    assert len(await rows(app)) == 3
    done = OFFER.replace("- [ ] Mia sends", "- [x] Mia sends")
    offer.write_text(done)
    await again(app)
    assert (await state(app))["Mia sends the offer to Ann"] is None  # the copy still says it
    copy.write_text(done)
    await again(app)
    assert (await state(app))["Mia sends the offer to Ann"] == "gone" and len(await rows(app)) == 3


@pytest.mark.parametrize("folder", ["garden-shop", "tool-shop"])
async def test_moved_notes_keep_their_duties_and_lose_what_was_taken_out_on_the_way(app, local, two, tmp_path, folder):
    offer, _ = two
    new = tmp_path / f"work/{folder}/meetings" / offer.name.replace("offer", "moved")
    new.parent.mkdir(parents=True, exist_ok=True)
    offer.rename(new)
    new.write_text(OFFER.replace("- [ ] Mia counts the boxes\n", ""))
    await again(app)
    assert await state(app) == {"Mia sends the offer to Ann": None, "Mia counts the boxes": "gone", "Mia paints the whole fence green": None}
    assert {r["text"]: r["project"] for r in await rows(app)}["Mia sends the offer to Ann"] == folder and len(await rows(app)) == 3


async def test_a_duty_from_before_files_were_kept_finds_its_notes(app, local, two):
    await app.store.execute("UPDATE signals SET fields = '{}'")
    offer, fence = two
    fence.write_text(FENCE + "\n- and a word more about the weather\n")
    await again(app)
    assert set((await state(app)).values()) == {None}
    offer.write_text(OFFER + "\n- and a word more about the weather\n")
    await again(app)
    assert set((await state(app)).values()) == {None} and len(await rows(app)) == 3
    offer.write_text(OFFER.replace("- [ ] Mia counts", "- [x] Mia counts"))
    await again(app)
    assert (await state(app))["Mia counts the boxes"] == "gone"

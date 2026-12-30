"""Long files that change a little every day, like a project journal: nothing cut off, only changed pieces read again."""

from __future__ import annotations

from sentient.folders.notes import heading_day
from tests.folders.test_folders import app  # noqa: F401


def entry(n: int, text: str = "") -> str:
    return f"## 2026-{1 + n // 28:02d}-{1 + n % 28:02d} — entry {n}\n\n{text or f'Work item number{n} was finished.'}\n\n"


async def pieces_of(app) -> dict[str, int]:  # noqa: F811
    return {r["text"]: r["id"] for r in await app.store.fetchall("SELECT id, text FROM folder_chunks ORDER BY ord")}


async def counts(app) -> list[int]:  # noqa: F811
    return [(await app.store.fetchone(f"SELECT COUNT(*) AS n FROM {t}"))["n"] for t in
            ("folder_chunks", "folder_fts", "folder_vec")]


async def setup(app, root, n: int = 60):  # noqa: F811
    root.mkdir()
    file = root / "journal.md"
    file.write_text("# Journal\n\n" + "".join(entry(i) for i in range(n)), encoding="utf-8")
    folder = await app.folders.add(str(root))
    await app.folders.idle()
    return folder, file


async def again(app, folder) -> list[str]:  # noqa: F811
    """Scan again; returns the texts that were embedded for it."""
    sent, embed = [], app.llm.embed

    async def watch(texts, *a, **kw):
        sent.extend(texts)
        return await embed(texts, *a, **kw)

    app.llm.embed = watch
    await app.folders.rescan(folder["id"])
    await app.folders.idle()
    app.llm.embed = embed
    return sent


async def test_the_limit_can_be_raised_so_a_long_file_is_searched_to_its_end(app, tmp_path):  # noqa: F811
    app.config.folders.max_chunks_per_file = 10
    folder, file = await setup(app, tmp_path / "short")
    assert (await counts(app))[0] == 10
    assert not any("number59 " in t for t in await pieces_of(app))
    app.config.folders.max_chunks_per_file = 5000
    file.write_text(file.read_text() + entry(60), encoding="utf-8")
    await again(app, folder)
    assert await counts(app) == [61, 61, 61]
    assert any("number59 " in t for t in await pieces_of(app))


async def test_only_changed_pieces_are_embedded_and_old_ones_disappear(app, tmp_path):  # noqa: F811
    folder, file = await setup(app, tmp_path / "work")
    before = await pieces_of(app)
    text = file.read_text()

    # a new entry at the top
    file.write_text(text.replace("# Journal\n\n", "# Journal\n\n" + entry(70)), encoding="utf-8")
    sent = await again(app, folder)
    assert len(sent) == 1 and "number70" in sent[0]
    after = await pieces_of(app)
    assert {t: i for t, i in after.items() if t in before} == before  # same rows, same vectors
    assert "number70" in next(iter(after))  # and in the file's order

    # one entry rewritten, one removed
    file.write_text(text.replace("number5 was finished", "number5 was cancelled").replace(entry(6), ""), encoding="utf-8")
    sent = await again(app, folder)
    assert len(sent) == 1 and "cancelled" in sent[0]
    assert await counts(app) == [59, 59, 59]
    left = " ".join(await pieces_of(app))
    assert "number70" not in left and "number6 " not in left and "number5 was finished" not in left
    assert not (await app.folders.search("number70", limit=20))["results"] or all(
        "number70" not in r["text"] for r in (await app.folders.search("number70", limit=20))["results"])


async def test_repeated_text_keeps_one_row_for_each_place(app, tmp_path):  # noqa: F811
    folder, file = await setup(app, tmp_path / "twice", 3)
    same = "## Notes\n\nNothing new today.\n\n"
    file.write_text(file.read_text() + same * 3, encoding="utf-8")
    await again(app, folder)
    assert await counts(app) == [6, 6, 6]
    file.write_text(file.read_text().replace(same, "", 1), encoding="utf-8")
    assert await again(app, folder) == []
    assert await counts(app) == [5, 5, 5]


async def test_a_changed_alias_or_tag_reaches_every_piece(app, tmp_path):  # noqa: F811
    folder, file = await setup(app, tmp_path / "named", 3)
    body = file.read_text()
    file.write_text("---\naliases: [Zebra plan]\n---\n" + body + entry(3), encoding="utf-8")
    await again(app, folder)
    hits = "SELECT COUNT(*) AS n FROM folder_fts WHERE folder_fts MATCH 'zebra'"
    assert (await app.store.fetchone(hits))["n"] == 4
    file.write_text(body + entry(4), encoding="utf-8")
    await again(app, folder)
    assert (await app.store.fetchone(hits))["n"] == 0


async def test_results_say_which_day_and_can_hold_more_of_one_file(app, tmp_path):  # noqa: F811
    await setup(app, tmp_path / "days")
    app.config.folders.results = 6
    found = (await app.folders.search("work item finished"))["results"]
    assert len(found) == 2
    assert all(r["date"].startswith("2026-") and r["date"] in r["heading"] for r in found)
    app.config.folders.results_per_file = 5
    assert len((await app.folders.search("work item finished"))["results"]) == 5


def test_heading_day():
    assert heading_day("Journal > 2026-11-03 — VAT > Follow-up") == "2026-11-03"
    assert heading_day("Journal > 3.11.2026 Umsatzsteuer") == "2026-11-03"
    assert heading_day("Journal > 2026-13-45") is None and heading_day("Version 20.1") is None

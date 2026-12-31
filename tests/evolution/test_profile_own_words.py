"""MEMORY.md with evolution.profile_own_words: memories stand in it word for word, so no model can turn a rule around."""

RULE = "Do not link new accounts before Maya approves them"
REVERSED = "# Long-term memory\n\n## Rules\n- Maya wants new accounts to be linked right away.\n"


async def _remember(app, *texts):
    for text in texts:
        await app.memory.remember(text, use_llm=False)


async def test_a_rule_stands_word_for_word_and_no_model_is_asked(app):
    app.config.evolution.profile_own_words = True
    await _remember(app, RULE, "Maya is training for a marathon")
    app.fake.text_replies.append(REVERSED)
    out = await app.evolution.update_profile(force=True)
    text = app.workspace.memory.read_text(encoding="utf-8")
    assert out["updated"] and f"- {RULE}\n" in text and "- Maya is training for a marathon\n" in text
    assert "right away" not in text and app.fake.text_replies == [REVERSED]
    assert "never allow an action" in text


async def test_what_the_user_wrote_stays_and_the_section_is_written_anew(app):
    app.config.evolution.profile_own_words = True
    app.workspace.write("memory", "# Long-term memory\n\n## Mine\n- I like quiet mornings.\n")
    await _remember(app, RULE)
    await app.evolution.update_profile(force=True)
    await app.store.execute("UPDATE facts SET status = 'deleted'")
    await _remember(app, "Maya plays the cello")
    await app.evolution.update_profile(force=True)
    text = app.workspace.memory.read_text(encoding="utf-8")
    assert "- I like quiet mornings." in text and "cello" in text and RULE not in text
    assert text.count("## Remembered") == 1


async def test_the_oldest_memories_are_left_out_whole_when_the_file_is_full(app):
    app.config.evolution.profile_own_words = True
    app.workspace.budget = 480
    texts = [f"Maya keeps the {w} notebook on the {w} shelf next to the window" for w in ("red", "green", "blue", "white", "black")]
    await _remember(app, *texts)
    await app.evolution.update_profile(force=True)
    text = app.workspace.memory.read_text(encoding="utf-8")
    assert len(text) <= 480 and texts[-1] in text and texts[0] not in text
    assert all(line[2:] in texts for line in text.splitlines() if line.startswith("- "))

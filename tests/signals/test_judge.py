"""What the small model on this computer may answer, and what counts as no answer."""

import httpx
import pytest
import respx

from sentient.signals.judge import LocalModel, Message, NotJudged


async def test_an_answer_that_was_cut_off_is_no_answer_and_says_so():
    cut = {"message": {"content": '{"quote": "a very long sen'}, "done_reason": "length"}
    with respx.mock() as mock:
        mock.post("http://localhost:11434/api/chat").mock(return_value=httpx.Response(200, json=cut))
        async with httpx.AsyncClient() as client:
            with pytest.raises(NotJudged, match="cut off"):
                await LocalModel(client, "http://localhost:11434", "small").settled("Send the plan", [Message("Ann", False, "2026-09-15", "Thanks for the plan")])

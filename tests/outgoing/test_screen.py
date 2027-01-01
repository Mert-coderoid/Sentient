"""No request reaches a model outside this computer with a secret in it, and none goes when nobody could look."""

import base64
import io
import json
from types import SimpleNamespace

import pytest

from sentient.llm.provider import FilterFailed, LiteLLMProvider
from sentient.outgoing import screen as screen_mod
from sentient.outgoing.screen import screen

OUT, HERE = "openai/gpt-x", "ollama/small"
SECRET = "hunter2secret"


@pytest.fixture
def provider(config, monkeypatch):
    """A provider whose requests end here, and the list of what was sent."""
    import litellm

    sent = []

    async def completion(**kwargs):
        sent.append(kwargs)
        if kwargs.get("stream"):
            async def chunks():
                yield SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content="ok", reasoning_content=None))])
            return chunks()
        return litellm.ModelResponse(choices=[{"message": {"content": '{"ok": 1}', "role": "assistant"}}])

    async def embedding(**kwargs):
        sent.append(kwargs)
        return SimpleNamespace(data=[{"embedding": [0.0]} for _ in kwargs["input"]], usage=None)

    monkeypatch.setattr(litellm, "stream_chunk_builder", lambda chunks, messages=None: None)
    monkeypatch.setattr(litellm, "acompletion", completion)
    monkeypatch.setattr(litellm, "aembedding", embedding)
    config.models.roles.primary = config.models.roles.fast = OUT
    config.models.local_only = False
    return LiteLLMProvider(config), sent


def everything(password: str) -> list[dict]:
    """A request with a secret in every place one can stand."""
    return [
        {"role": "system", "content": f"Known about Eva Klein: her password is {password}."},
        {"role": "user", "content": [{"type": "text", "text": f"Passwort: {password}"}]},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "look", "arguments": json.dumps({"password": password, "q": "chairs"})}}]},
        {"role": "tool", "tool_call_id": "c1", "content": json.dumps({"mail": f"Hallo,\n\nIhr Passwort lautet {password}\n\nEva", "api_key": password, "id": "Xy7kQ2mP9rT4"})},
    ]


async def test_every_way_out_is_looked_through(provider):
    llm, sent = provider
    messages = everything(SECRET)
    async for _ in llm.stream("primary", messages):
        pass
    await llm.complete_text("fast", messages)
    await llm.complete_json("fast", messages)
    await llm.embed([f"Passwort: {SECRET}"], model=OUT)
    assert len(sent) == 4 and SECRET not in json.dumps(sent, default=str)
    first = sent[0]["messages"]
    assert "Eva Klein" in str(first[0]) and json.loads(first[2]["tool_calls"][0]["function"]["arguments"])["q"] == "chairs"
    result = json.loads(first[3]["content"])
    assert result["id"] == "Xy7kQ2mP9rT4" and result["mail"].endswith("\n\nEva")  # ids still work in the next call
    assert SECRET in json.dumps(messages)  # what is kept on this computer is not changed


async def test_a_model_on_this_computer_gets_everything(provider):
    llm, sent = provider
    await llm.complete_text("fast", everything(SECRET), model=HERE)
    assert SECRET in json.dumps(sent[0]["messages"])


@pytest.mark.parametrize("call", ["stream", "text", "json", "embed"])
async def test_nothing_goes_when_the_filter_fails(provider, config, call, tmp_path):
    llm, sent = provider
    config.worklog.secret_files = [str(tmp_path / "gone" / "*.env")]
    with pytest.raises(FilterFailed):
        if call == "stream":
            async for _ in llm.stream("primary", [{"role": "user", "content": "hi"}]):
                pass
        elif call == "embed":
            await llm.embed(["hi"], model=OUT)
        else:
            await getattr(llm, f"complete_{call}")("fast", [{"role": "user", "content": "hi"}])
    assert sent == []


async def test_an_error_inside_the_filter_stops_the_request_without_quoting_it(provider, monkeypatch):
    llm, sent = provider

    def broken(*_):
        raise ValueError(f"at {SECRET}")

    monkeypatch.setattr(screen_mod, "_text", broken)
    with pytest.raises(FilterFailed) as failed:
        await llm.complete_text("fast", [{"role": "user", "content": "hi"}])
    assert sent == [] and SECRET not in str(failed.value)


def picture(pixel: int) -> dict:
    from PIL import Image

    data = io.BytesIO()
    Image.new("RGB", (40, 20), (pixel, 0, 0)).save(data, "PNG")
    return {"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(data.getvalue()).decode()}}


@pytest.mark.parametrize(("pixel", "read", "goes"), [(1, ("Chairs 40", ""), True), (2, (f"Chairs 40\nPasswort: {SECRET}", ""), False), (3, ("", "unreadable"), False)])
def test_a_picture_goes_only_after_it_was_read_here(config, monkeypatch, pixel, read, goes):
    monkeypatch.setattr("sentient.signals.attachments.words", lambda name, data: read)
    part = screen(config, [{"role": "user", "content": [picture(pixel)]}])[0][0]["content"][0]
    assert (part["type"] == "image_url") is goes and SECRET not in json.dumps(part)
    if pixel == 2:
        assert "Chairs 40" in part["text"]


def test_a_file_never_goes_as_a_file(config):
    parts = screen(config, [{"role": "user", "content": [{"type": "file", "file": {"file_data": "data:application/zip;base64,AAAA"}}]}])[0][0]["content"]
    assert parts[0]["type"] == "text" and "AAAA" not in json.dumps(parts)


def test_signed_thoughts_and_names_of_tools_stay(config):
    thought = {"type": "thinking", "thinking": "password: abcdef", "signature": "Xy7kQ2mP9rT4Ab"}
    tools = [{"type": "function", "function": {"name": "close_duty", "description": "token: 15000"}}]
    messages, given = screen(config, [{"role": "assistant", "content": [thought], "thinking_blocks": [thought]}], tools)
    assert messages[0]["content"] == [thought] and messages[0]["thinking_blocks"] == [thought] and given == tools

"""One app with signals on, and the models on this computer faked by the question they are asked."""

from __future__ import annotations

import json
import re

import httpx
import pytest
import respx

from sentient.app import SentientApp
from sentient.signals.readers import Signal
from tests.conftest import FakeProvider


class LocalModels:
    """Ollama and the translator. ``open`` answers what is still open; the rest by the fields of the question."""

    def __init__(self):
        self.asked: list[str] = []
        self.texts: list[str] = []
        self.open: list[dict] = []
        self.settled, self.kinds, self.relation, self.stage = "", [], "unrelated", ("no", "none")
        self.proven, self.languages, self.status = "yes", [], 200
        self.says = "done"  # what the words in ``settled`` state
        self.other = "\0"   # a duty that is always another matter
        self.pick = None    # picks the lines with this in them, instead of ``kinds``
        self.broken = "\0"  # a text it answers with nonsense
        self.translation = "Ann'e planı gönder."
        self.promises: set[str] = set()
        self.who = ""       # whose turn a sentence makes it, instead of what it was read as
        self.answered: dict[str, str] = {}  # words of a later mail: what they answer with
        self.off = ""       # what gives no answer: "translator", or the name of a question

    def answer(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        fields = body["format"]["required"]
        self.asked.append(fields[0])
        self.texts.append(body["messages"][1]["content"])
        if self.status != 200 or self.off == fields[0]:
            return httpx.Response(503)
        if self.broken in self.texts[-1]:
            return httpx.Response(200, json={"message": {"content": "nonsense"}})
        self.promises |= {o["quote"] for o in self.open if o["kind"] == "promise"} if fields[0] == "summary" else set()
        marked = (re.findall(r">>>(.*?)<<<", self.texts[-1]) or [""])[0]
        letter = self.texts[-1].partition("Later message")[2]
        words = next((w for w in self.answered if w in letter), "")
        said = {
            "subject": {"subject": "s", "who": self.who or ("writer" if marked in self.promises else "reader")},
            "answered": {"answered": "yes" if words else "no", "quote": words},
            "summary": {"summary": "s", "open": self.open}, "quote": {"quote": self.settled, "says": self.says if self.settled else "none"},
            "lines": {"lines": self.kinds if self.pick is None else [
                {"line": int(n), "kind": "decision"} for n, text in re.findall(r"(?m)^(\d+)\. (.*)$", self.texts[-1]) if self.pick in text]}, "relation": {"relation": self.relation}, "added": {"added": "", "proven": self.proven},
            "same_matter": {"same_matter": "no" if self.other in self.texts[-1] else self.stage[0], "stage": self.stage[1]},
            "language": {"language": self.languages[0] if self.languages else "Turkish"},
        }[fields[0]]
        if fields[0] == "language":
            self.languages = self.languages[1:]
        return httpx.Response(200, json={"message": {"content": json.dumps(said)}})

    def translate(self, request: httpx.Request) -> httpx.Response:
        if self.off == "translator":
            return httpx.Response(503)
        return httpx.Response(200, json={"choices": [{"message": {"content": self.translation}}]})


@pytest.fixture
async def app(config):
    config.signals.enabled = True
    config.assistant.timezone, config.proactivity.quiet_hours = "UTC", ""
    a = SentientApp(config, llm=FakeProvider(), enable_background=False)
    await a.start()
    yield a
    await a.stop()


@pytest.fixture
def local(app):
    cfg = app.config
    cfg.signals.judge_model, cfg.signals.gap_minutes = "small", 0
    cfg.assistant.language, cfg.signals.translator_url = "tr", "http://127.0.0.1:8791"
    cfg.assistant.user_name = "Mia"
    app.llm.model_for = lambda role: "ollama/bge-m3"  # counts as local; the fake still answers
    models = LocalModels()
    with respx.mock(assert_all_called=False) as mock:
        mock.post("http://localhost:11434/api/chat").mock(side_effect=models.answer)
        mock.post("http://127.0.0.1:8791/v1/chat/completions").mock(side_effect=models.translate)
        yield models


def signal(key="a", **more) -> Signal:
    return Signal(**{"kind": "due_task", "key": key, "source": "odoo", "project": "garden", "text": f"Text {key}", "private": False,
                     "value": 0.9, "mark": "1", **more})

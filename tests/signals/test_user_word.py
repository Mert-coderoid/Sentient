"""The user's word on duties and links over the API and the command line."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from sentient import cli
from sentient.app import SentientApp
from sentient.gateway.app import create_app
from sentient.signals import ledger
from tests.conftest import FakeProvider
from tests.signals.conftest import signal

API = "/api/proactivity"


async def fill(app) -> None:
    now = datetime.now(UTC)
    await app.signals._store([signal("a", kind="todo", text="Fix the plan export", private=True)], now)
    await app.store.execute("INSERT INTO signal_evidence(key, ref, source, at, stage, line, private, how, score, judged_at, closed)"
                            " VALUES('a', 'commit:1', 'git', ?, 'tested', 'print the barcode', 1, 'meaning', 0.7, ?, 1)", (now.isoformat(), now.isoformat()))
    await app.signals.close_duty("a", "done")


@pytest.fixture
def client(config, monkeypatch):
    monkeypatch.setenv("SENTIENT_GATEWAY_TOKEN", "test-token")
    app = SentientApp(config, llm=FakeProvider(), enable_background=False)
    with TestClient(create_app(app)) as c:
        c.headers.update({"Authorization": "Bearer test-token"})
        c.portal.call(fill, app)
        yield c


def test_the_addresses_take_the_users_word(client):
    assert client.get(f"{API}/closings").json() == []  # only what was closed without the user
    [pair] = client.get(f"{API}/links").json()
    assert pair["linked"] is True and pair["related"] is None and pair["closed"] is True and client.get(f"{API}/duties").json() == []
    assert client.post(f"{API}/links", json={"key": "a", "ref": "commit:1"}).status_code == 400
    assert client.post(f"{API}/links", json={"key": "a", "ref": "commit:2", "related": False}).status_code == 404
    assert client.post(f"{API}/links", json={"key": "a", "ref": "commit:1", "related": False}).json() == {"ok": True, "undone": True}
    [duty] = client.get(f"{API}/duties").json()  # what the link ended is open again
    assert duty["postponed_to"] is None
    for days in (0, 91, "3"):
        assert client.post(f"{API}/duties/a", json={"state": "postponed", "days": days}).status_code == 400
    assert client.post(f"{API}/duties/a", json={"state": "postponed", "days": 3}).json() == {"ok": True}
    assert client.get(f"{API}/duties").json()[0]["postponed_to"]
    assert client.post(f"{API}/duties/none", json={"state": "postponed", "days": 3}).status_code == 404


def test_links_are_listed_and_undone_from_the_command_line(config, monkeypatch):
    monkeypatch.setattr(cli, "load_config", lambda: config)

    async def prepare() -> None:
        app = SentientApp(config, llm=FakeProvider(), enable_background=False)
        await app.start()
        await fill(app)
        await app.stop()

    asyncio.run(prepare())
    listed = CliRunner().invoke(cli.app, ["links"]).output
    number = listed.split()[0]
    assert "Fix the plan export" in listed and "print the barcode" in listed and "ended it" in listed
    assert CliRunner().invoke(cli.app, ["links", "--wrong", "nope"]).exit_code == 1
    undone = CliRunner().invoke(cli.app, ["links", "--wrong", number])
    assert undone.exit_code == 0 and "you: two matters" in undone.output and "ended it" not in undone.output


def test_closings_are_listed_and_answered(client, config, monkeypatch):
    monkeypatch.setattr(cli, "load_config", lambda: config)
    app = client.app.state.sentient

    async def close_one() -> None:
        now = datetime.now(UTC)
        await app.signals._store([signal("b", kind="promised", text="Send the plan", private=True)], now)
        await ledger.close(app, "b", "done", "here is the plan", now, by="reply", shown_at=now.isoformat())

    client.portal.call(close_one)
    [closing] = client.get(f"{API}/closings").json()
    listed = CliRunner().invoke(cli.app, ["closed"]).output
    assert "Send the plan" in listed and "here is the plan" in listed and "no answer yet" in listed
    path = f"{API}/closings/{closing['id']}"
    assert client.post(path, json={}).status_code == 400 and client.post(f"{API}/closings/99", json={"right": True}).status_code == 404
    done = CliRunner().invoke(cli.app, ["closed", "--wrong", str(closing["id"])])
    assert "you: wrong, open again" in done.output and "100% wrong" in done.output
    assert [d["key"] for d in client.get(f"{API}/duties").json()] == ["b"]
    assert CliRunner().invoke(cli.app, ["closed", "--right", "99"]).exit_code == 1

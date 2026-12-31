"""A sign-in code goes to the paired phone, against a made-up KDE Connect on a bus of its own (never the user's)."""

import asyncio
import shutil
import subprocess
from types import SimpleNamespace

import pytest

pytest.importorskip("jeepney")
from jeepney import message_bus, new_error, new_method_return
from jeepney.io.asyncio import DBusRouter, Proxy, open_dbus_connection

from sentient.gateway import trusted

pytestmark = pytest.mark.skipif(not shutil.which("dbus-daemon"), reason="needs dbus-daemon")


@pytest.fixture
def bus(monkeypatch):
    run = subprocess.Popen(["dbus-daemon", "--session", "--nofork", "--print-address=1"], stdout=subprocess.PIPE, text=True)
    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", run.stdout.readline().strip())
    yield
    run.terminate()
    run.wait()


async def send(device: str, paired: bool, here: bool) -> tuple[bool, list]:
    conn, calls = await open_dbus_connection("SESSION"), []
    async with DBusRouter(conn) as r:
        await Proxy(message_bus, r).RequestName(trusted.KDE)

    async def serve():
        while True:
            m = await conn.receive()
            f = {k.name: v for k, v in m.header.fields.items()}
            if m.header.message_type.name != "method_call":
                continue
            if not f["path"].startswith("/modules/kdeconnect/devices/mine"):
                await conn.send(new_error(m, "org.example.No"))
            elif f["member"] == "isPaired":
                await conn.send(new_method_return(m, "b", (paired,)))
            elif f["member"] == "Get":
                await conn.send(new_method_return(m, "v", (("b", here),)))
            else:
                calls.append((f["member"], *m.body))
                await conn.send(new_method_return(m))

    serving = asyncio.create_task(serve())
    app = SimpleNamespace(config=SimpleNamespace(handset=SimpleNamespace(device=device), assistant=SimpleNamespace(language="tr")))
    try:
        return await trusted._paired_phone(app, "12345678"), calls
    finally:
        serving.cancel()
        await conn.close()


async def test_the_code_goes_on_the_clipboard_and_the_notice_does_not_show_it(bus):
    went, calls = await send("mine", True, True)
    assert went and calls[0] == ("shareText", "12345678")
    assert calls[1][0] == "sendPing" and "12345678" not in calls[1][1]


@pytest.mark.parametrize(("device", "paired", "here"), [("mine", False, True), ("mine", True, False), ("other", True, True), ("", True, True)])
async def test_nothing_goes_to_a_phone_that_is_unpaired_away_or_not_the_named_one(bus, device, paired, here):
    assert await send(device, paired, here) == (False, [])

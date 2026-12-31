"""The engine may start before the user signed in to the desktop (Linux, lingering): no keychain yet, or a locked one."""

from __future__ import annotations

from types import ModuleType, SimpleNamespace

import pytest

from sentient import secrets


@pytest.fixture
def chain(monkeypatch):
    """A keyring library whose backend shows up on the second look."""
    import keyring

    class Real:
        pass

    state = SimpleNamespace(backend=type("Keyring", (), {"__module__": "keyring.backends.fail"})(), looks=0, asked=0)

    def look():
        state.looks += 1
        if state.looks > 1:
            state.backend = Real()

    def read(_service, _name):
        state.asked += 1
        if type(state.backend) is not Real:
            raise LookupError("no backend")
        return "the key"

    monkeypatch.setattr(keyring, "get_keyring", lambda: state.backend)
    monkeypatch.setattr(keyring, "get_password", read)
    monkeypatch.setattr(keyring.core, "init_backend", look)
    monkeypatch.setattr(secrets, "_looked_again", -1000.0)
    monkeypatch.setattr(secrets, "_shut", lambda: False)
    return state


def test_a_keychain_that_comes_later_is_found_without_a_restart(chain, monkeypatch):
    now = [100.0]
    monkeypatch.setattr(secrets, "time", SimpleNamespace(monotonic=lambda: now[0]))
    assert secrets.get_secret("x") is None and secrets.get_secret("x") is None
    assert chain.looks == 1  # not on every lookup
    now[0] += secrets.LOOK_AGAIN_S
    assert secrets.get_secret("x") == "the key"


def test_a_locked_keychain_is_not_opened_while_nobody_is_signed_in(chain, monkeypatch):
    monkeypatch.setattr(secrets, "_shut", lambda: True)
    monkeypatch.setenv("X_KEY", "")
    assert secrets.get_secret("x", "X_KEY") is None and chain.asked == 0


@pytest.mark.parametrize(("locked", "desktop", "shut"), [(True, False, True), (True, True, False), (False, False, False)])
def test_only_locked_and_without_a_desktop_counts(monkeypatch, locked, desktop, shut):
    import sys

    storage, collection = ModuleType("secretstorage"), ModuleType("secretstorage.collection")
    storage.dbus_init = lambda: SimpleNamespace(close=lambda: None)
    collection.Collection = lambda _bus, _path: SimpleNamespace(is_locked=lambda: locked)
    monkeypatch.setitem(sys.modules, "secretstorage", storage)
    monkeypatch.setitem(sys.modules, "secretstorage.collection", collection)
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(secrets, "_desktop", lambda: desktop)
    assert secrets._shut() is shut


def test_the_chat_says_that_the_keys_are_locked(config, monkeypatch):
    from sentient.config.schema import ProviderConfig
    from sentient.llm.provider import KeychainClosed, LiteLLMProvider

    config.models.providers["anthropic"] = ProviderConfig(api_key_env="ANTHROPIC_API_KEY")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr(secrets, "get_secret", lambda *_a: None)
    monkeypatch.setattr(secrets, "waiting", lambda: True)
    with pytest.raises(KeychainClosed, match="until you sign in"):
        LiteLLMProvider(config)._kwargs_for("anthropic/claude-x", "primary")
    monkeypatch.setattr(secrets, "waiting", lambda: False)
    assert "api_key" not in LiteLLMProvider(config)._kwargs_for("anthropic/claude-x", "primary")

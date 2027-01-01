"""A web search may not quietly carry what a mail said to a search engine."""

from types import SimpleNamespace

import pytest

from sentient.integrations.plugins.search import web_search
from sentient.tools.base import Risk
from sentient.tools.rules import sends_out


@pytest.mark.parametrize(("query", "asks"), [
    ("weather in Cologne", False), ("price of oak chairs 2027", False), ("who is eva@shop.example", True), ("order 4829 1377 55", True), ("the offer says " + "forty oak chairs " * 8, True),
])
def test_it_asks_first_once_the_chat_has_read_other_peoples_words(query, asks):
    read = SimpleNamespace(untrusted="Your sources", user_words=["please look"])
    assert sends_out(web_search, Risk.read, {"query": query}, read) is asks
    assert not sends_out(web_search, Risk.read, {"query": query}, SimpleNamespace(untrusted="", user_words=[]))


def test_what_the_user_typed_goes_without_asking():
    typed = SimpleNamespace(untrusted="Your sources", user_words=["search for eva@shop.example"])
    assert not sends_out(web_search, Risk.read, {"query": "eva@shop.example"}, typed)

"""Secrets go, everything else stays. Every value here is made up."""

import re
import tomllib
from pathlib import Path

import pytest

from sentient.outgoing import secret_text
from sentient.outgoing.secret_text import mask, python_regex
from sentient.worklog import readers

KEY = "-----BEGIN OPENSSH PRIVATE KEY-----\n" + "b3BlbnNzaC1r" * 6 + "\n-----END OPENSSH PRIVATE KEY-----"
SECRETS = [
    ("Das Passwort lautet Sommer2027! für den Server", "Sommer2027!"), ("Passwort: kelebek", "kelebek"), ("Kennwort ist gEheim_77", "gEheim_77"),
    ("Zugangsdaten: eva / blume-44", "blume-44"), ("şifre: kelebek", "kelebek"), ("Yeni şifreniz: Deniz2027", "Deniz2027"), ("parolan artık deniz_2027", "deniz_2027"),
    ("the password is hunter2secret", "hunter2secret"), ("password = 'correct horse'", "correct horse"), ("Passwort:\nSommer2027!", "Sommer2027!"),
    ("Doğrulama kodunuz: 482913", "482913"), ("Onay kodu 4829 ile giriş yapın", "4829"), ("482 913 doğrulama kodunuzdur", "482 913"), ("Tek kullanımlık şifreniz 482913", "482913"),
    ("Ihr Bestätigungscode lautet 482913.", "482913"), ("Dein Sicherheitscode:\n\n482913", "482913"), ("482913 ist Ihr Einmalcode", "482913"), ("PIN: 4829", "4829"), ("mTAN 482913", "482913"),
    ("Your verification code is 482913", "482913"), ("G-482913 is your verification code", "482913"),
    ("Authorization: Bearer abcdef0123456789abcdef", "abcdef0123456789abcdef"), ('{"authorization": "Basic ZXZhOmJsdW1lMTIz"}', "ZXZhOmJsdW1lMTIz"),
    ("Cookie: session=abc123; theme=dark", "abc123"), ("curl -H 'Set-Cookie: sid=zz99yy; Path=/'", "zz99yy"),
    ("postgres://eva:blume44@db.example/shop", "blume44"), ("API_KEY=abcd1234efgh", "abcd1234efgh"), ('"client_secret": "abcd-1234-efgh"', "abcd-1234-efgh"), ("x-api-key: 9f8e7d6c5b4a", "9f8e7d6c5b4a"),
    ("ghp_" + "a1B2" * 9, "a1B2a1B2"), ("AKIA" + "Q3EGRTZN" * 2, "Q3EGRTZN"), ("sk-ant-usr-" + "Ab1" * 12, "Ab1Ab1"),
    ("eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTYifQ.c2lnbmF0dXJl", "eyJzdWIi"), (KEY, "b3BlbnNzaC1r"), ("Key Xy7kQ2mP9rT4 for the box", "Xy7kQ2mP9rT4"),
    ("IBAN DE89 3704 0044 0532 0130 00", "0532 0130"), ("Karte 4242 4242 4242 4242", "4242 4242"),
    ("Şifrenizi sıfırlamak için: https://shop.example/u?token=a8f7d6e5c4b3a291", "a8f7d6e5c4b3a291"), ("Passwort zurücksetzen: https://shop.example/x/a8f7d6e5c4b3a2918877", "a8f7d6e5c4b3a2918877"),
]
ORDINARY = [
    "Eva Klein (Muster GmbH) möchte bis 15.01.2027 ein Angebot über 40 Stühle, 1.250,00 €.", "Ayşe Örnek, Örnek Ltd. için 3 Ocak 2027 saat 14:30'da toplantı istedi.",
    "Write to eva@shop.example or call +49 30 1234567, Hauptstraße 5, 12345 Musterstadt.", "Rechnung RE-2026-00417 vom 28.12.2026, Kundennummer 482913", "Sipariş 482913 kargoya verildi, takip no 7754 1234.",
    "We need a password manager.", "Das Passwort wurde geändert.", "Şifre değişikliği için müşteri aradı.", "The token budget is 15000 tokens per call.", "max_tokens: 15000, bytes_per_token = 1.6",
    "def login(token: str, password: str | None = None) -> bool:", "api_key = secrets.get_secret(prefix)", "password=${DB_PASSWORD}", "Commit 5f6ec56 fixes the cookie banner", "sha 21efc829aa10bb20cc30dd40ee50ff60aa70bb80",
    "Die Postleitzahl ist 12345, der Fehlercode 404.", "Posta kodu 34000, hata kodu 500", "IMG20261231WA0012.jpg and Protokoll_2026-12-28.pdf", "Pinnwand 3, Tante Emma 1950", "https://shop.example/angebote/stuehle-aus-holz?seite=2",
    "Cookies: we use them for the basket", "Passwort: wird nach dem Termin separat verschickt",
]


@pytest.mark.parametrize(("text", "secret"), SECRETS)
def test_a_secret_goes(text, secret):
    assert secret not in mask(text)


@pytest.mark.parametrize("text", ORDINARY)
def test_what_the_work_is_about_stays(text):
    assert mask(text) == text


def test_the_words_around_a_secret_stay():
    assert mask("Hallo Eva, das Passwort lautet Sommer2027! für den Server in Köln.") == "Hallo Eva, das Passwort lautet [hidden] für den Server in Köln."
    assert mask("Doğrulama kodunuz: 482913, Ayşe") == "Doğrulama kodunuz: [one-time code hidden], Ayşe"


def test_values_of_the_users_secret_files_go_wherever_they_stand(tmp_path, monkeypatch):
    monkeypatch.setattr(readers, "_known", ())
    (tmp_path / "shop.env").write_text("SHOP_PASSWORD=ganz normale worte\n", encoding="utf-8")
    readers.learn_secrets([f"{tmp_path}/*.env"])
    assert mask("Nimm ganz normale worte dafür") == "Nimm [hidden] dafür"


def test_every_rule_taken_over_compiles_and_keeps_its_meaning():
    rules = tomllib.loads(Path(secret_text.__file__).with_name("gitleaks.toml").read_text(encoding="utf-8"))["rules"]
    assert len(rules) > 200 and all(re.compile(python_regex(r["regex"])) for r in rules)
    assert re.fullmatch(python_regex("a(?i)b|c"), "B") is None and re.fullmatch(python_regex("a(?i)b|c"), "aB") and re.fullmatch(python_regex("a(?i)b|c"), "C")
    assert re.fullmatch(python_regex("(x(?i)y)z"), "xYz") and not re.fullmatch(python_regex("(x(?i)y)z"), "xYZ")


def test_masking_twice_changes_nothing():
    for text, _ in SECRETS:
        assert mask(mask(text)) == mask(text)

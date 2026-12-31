"""Codes, passwords, bank and payment matters never get written down; ordinary messages do. All of it is made up."""

import pytest

from sentient.handset.sift import keep, tells_password, why_not


@pytest.mark.parametrize(("text", "why"), [
    ("Your verification code is 482913", "code"), ("482913 is your login code", "code"), ("G-482913 ist dein Bestätigungscode", "code"),
    ("Doğrulama kodunuz: 482 913", "code"), ("Giriş kodunuz 2026", "code"), ("Dein Einmalcode lautet A7K29Q", "code"), ("kod 48213", "code"),
    ("482913", "code"), ("482-913", "code"), ("Ihr Code: \uff14\uff18\uff12\uff19\uff11\uff13", "code"), ("co\u200bde 48\u200b2913", "code"),
    ("Şifre: kedi", "password"), ("wifi şifresi kedi12345", "password"), ("Das Passwort ist Sommer", "password"), ("PIN 4821", "password"),
    ("Deine TAN lautet 482913", "password"), ("aB3dE5fG7hJ9", "code"), ("nimm aB3dE5fG7hJ9 bitte", "password"),
    ("https://example.com/reset?token=abc", "link"), ("Sign in: https://example.com/login/abc", "link"),
    ("IBAN DE89 3704 0044 0532 0130 00", "bank"), ("4111 1111 1111 1111", "bank"), ("Hesap numaranı yazar mısın", "bank"),
    ("Kart numaran lazım", "bank"), ("Die Überweisung ist raus", "bank"), ("Bakiyeniz 20 TL", "bank"), ("Kontonummer kommt gleich", "bank"),
    ("Ödeme 450 € alındı", "payment"), ("Rechnung über 99,90 bezahlt", "payment"), ("You paid 12 USD", "payment"),
])
def test_what_is_dropped_whole(text, why):
    assert why_not("Eva", text) == why


@pytest.mark.parametrize("text", [
    "Yarın 10:30'da görüşelim mi?", "Kommst du am 12.01.2027 um 10.30 Uhr?", "Terminbestätigung für den 12.01.2027, 10:00", "Tanja kommt um 10",
    "Wir treffen uns bei Hausnummer 15", "Die Rechnung ist fertig", "Teklif hazır, 2027 için konuşalım", "Kontakt mit dem Kunden", "Das ist extrem gut",
    "Ekstrem bir durum yok", "Der Code ist jetzt live", "Sekreter aradı", "Ich war einmal 2019 dort", "Pınar 5'te gelecek", "Bis morgen im Kontor",
    "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
])
def test_ordinary_messages_stay(text):
    assert why_not("Eva", text) is None and keep(text)


def test_who_writes_counts_and_so_does_the_message_before():
    assert why_not("Volksbank Musterstadt", "Guten Tag") == "bank" and why_not("Frank", "Guten Tag") is None
    assert tells_password("Wie ist das WLAN-Passwort?") and why_not("Eva", "kedi", after_password=True) == "password"
    assert why_not("Eva", "Geldiğimde sana kendim göstereceğim, bekle", after_password=True) is None


def test_what_stays_has_no_number_address_or_link_path():
    said = keep("Ruf +49 170 1234567 an oder schreib eva@example.com, Karte: https://maps.example.com/p/abc")
    assert "1234567" not in said and "eva@" not in said and "/p/abc" not in said and "[maps.example.com]" in said

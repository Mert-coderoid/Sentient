"""What a mail says stays whole; only quotes, signatures and layout go. All mails here are made up."""

from email.message import EmailMessage

import pytest

from sentient.signals.mailtext import from_html, new_words
from sentient.signals.readers import _body

MAILS = {
    "de": ("Hallo Mia,\n\nbitte schick mir bis Freitag die Liste der 40 Stühle.\nDer Raum ist ab 9 Uhr frei.\n\nMit freundlichen Grüßen\nEva Klein\n\n"
           "Muster GmbH | Hauptstraße 5 | 12345 Musterstadt\nTel. +49 30 1234567\nGeschäftsführer: Max Muster",
           ["bis Freitag die Liste der 40 Stühle", "ab 9 Uhr frei", "Eva Klein"], ["Geschäftsführer", "Hauptstraße"]),
    "tr": ("Merhaba Mia,\n\nlisteyi cumaya kadar gönderir misin?\n40 sandalye yeterli.\n\nSaygılarımla,\nAyşe Örnek\nÖrnek Ltd. Şti.\nTel: 0212 000 00 00",
           ["listeyi cumaya kadar gönderir misin", "40 sandalye", "Ayşe Örnek"], ["Ltd. Şti.", "0212"]),
    "en": ("Dear Mia,\n\ncould you send the list of 40 chairs by Friday?\n\nKind regards,\nAnna Example\nHead of Chairs\nwww.example.com",
           ["send the list of 40 chairs by Friday", "Anna Example"], ["Head of Chairs", "example.com"]),
}
QUOTES = [
    "Am Mo., 28. Dez. 2026 um 10:00 Uhr schrieb Eva Klein <eva@shop.example>:\n> Hast du die alte Liste?",
    "Am 28.12.2026 um 10:00 schrieb\nEva Klein <eva@shop.example>:\n\n> Hast du die alte Liste?",
    "On Mon, 28 Dec 2026 at 10:00, Eva Klein <eva@shop.example> wrote:\n\nHast du die alte Liste?",
    "Eva Klein <eva@shop.example>, 28 Ara 2026 Pzt, 10:00 tarihinde şunu yazdı:\n> Hast du die alte Liste?",
    "-----Ursprüngliche Nachricht-----\nVon: Eva\nHast du die alte Liste?",
    "________________________________\nVon: Eva Klein <eva@shop.example>\nGesendet: Montag, 28. Dezember 2026 10:00\nAn: Mia\nBetreff: Liste\n\nHast du die alte Liste?",
    "Kimden: Eva Klein\nGönderildi: 28 Aralık 2026 Pazartesi 10:00\nKime: Mia\nKonu: Liste\n\nHast du die alte Liste?",
]


@pytest.mark.parametrize("language", MAILS)
def test_the_words_between_greeting_and_goodbye_stay(language):
    text, stays, goes = MAILS[language]
    found = new_words(text)
    assert all(s in found for s in stays) and not any(g in found for g in goes)


@pytest.mark.parametrize("quote", QUOTES)
@pytest.mark.parametrize("language", MAILS)
def test_the_mail_it_answers_goes(language, quote):
    text, stays, _ = MAILS[language]
    found = new_words(f"{text}\n\n{quote}")
    assert all(s in found for s in stays) and "alte Liste" not in found


def test_answers_written_between_or_below_a_quote_stay():
    found = new_words("On Mon, Eva Klein <eva@shop.example> wrote:\n> How many chairs?\nForty.\n> Which day?\nFriday.\n\nBest regards\nMia")
    assert "Forty." in found and "Friday." in found and "How many" not in found


@pytest.mark.parametrize("subject", ["WG: Liste", "Fwd: Liste", "İLT: Liste", "AW: WG: Liste"])
def test_a_mail_passed_on_keeps_what_was_passed_on(subject):
    found = new_words("Siehe unten.\n\nVon: Eva Klein <eva@shop.example>\nGesendet: Montag\nAn: Mia\nBetreff: Liste\n\nBitte 40 Stühle bis Freitag.", subject)
    assert "Siehe unten." in found and "40 Stühle bis Freitag" in found


@pytest.mark.parametrize("text", [
    "Von: Montag bis Freitag\nkannst du kommen.", "Viele Grüße an deine Kollegen, sie haben das gut gemacht.\nBitte ruf mich an.",
    "Best regards", "Not: yarın gelmiyorum.", "Am Freitag schrieb ich dir schon: bitte ruf an.\nDas gilt noch.",
])
def test_ordinary_sentences_that_look_like_a_quote_or_goodbye_stay(text):
    assert new_words(text) == text


def test_what_follows_as_a_postscript_stays():
    found = new_words("Hallo Mia,\nbis morgen.\n\nViele Grüße\nEva\nMuster GmbH\n\nPS: Bring die Liste mit.")
    assert "Bring die Liste mit" in found and "GmbH" not in found


def test_html_only_mail_without_layout_logo_and_quote():
    m = EmailMessage()
    m["Subject"] = "Liste"
    m.set_content("<html><head><style>p{color:red}</style></head><body><p>Hallo Mia,</p><p>bitte 40&nbsp;St&uuml;hle<br>bis Freitag.</p>"
                  "<p>Viele Gr&uuml;&szlig;e<br>Eva</p><p><img src='cid:logo'>Muster GmbH</p>"
                  "<blockquote type='cite'><p>alte Liste</p></blockquote></body></html>", subtype="html")
    found = _body(m.as_bytes())
    assert "bitte 40 Stühle\nbis Freitag." in found and "Eva" in found
    assert not any(x in found for x in ("color", "cid:", "GmbH", "alte Liste", "<"))


def test_an_html_mail_that_is_only_a_quote_is_not_empty():
    assert "alte Liste" in from_html("<blockquote>alte Liste</blockquote>")

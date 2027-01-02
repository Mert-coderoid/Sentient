"""Documents keep who they are, say what is in them, and move only after a yes. All people, firms and papers are made up."""

import io
import os
import tempfile
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfWriter

from sentient.app import SentientApp
from sentient.ask_tools import find_everywhere
from sentient.documents import details, einvoice, tools
from sentient.documents.links import named
from sentient.documents.moves import Refused, move
from sentient.gateway.app import create_app
from sentient.signals import attachments
from sentient.signals.judge import NotJudged
from sentient.signals.ledger import Ledger
from tests.conftest import FakeProvider

SOON = date.today() + timedelta(days=12)
BILL = (f"Stadtwerke Beispielheim GmbH\nMusterweg 1\n\nRechnung Nr. 88-12041\nRechnungsdatum: {date.today():%d.%m.%Y}\nHerr Can Örnek\nKundennummer: 4471-22\n\n"
        f"Rechnungsbetrag 73,50 EUR\nBitte überweisen Sie den Betrag bis {SOON:%d.%m.%Y} auf unser Konto.\n")
WASHER = f"Technikhaus Beispiel\n\nRechnung 55213 vom {date.today():%d.%m.%Y}\n1 Waschmaschine Modell W7 499,00 EUR\nBetrag dankend per Karte erhalten.\nGarantie: 24 Monate ab Kaufdatum.\n"
SAYS = {"sender": "Stadtwerke Beispielheim GmbH", "recipient": "Can Örnek", "product": "", "must_act": "yes", "task": "Pay 73.50 EUR",
        "task_quote": f"Bitte überweisen Sie den Betrag bis {SOON:%d.%m.%Y} auf unser Konto.", "deadline": SOON.isoformat(), "amount": "73,50 EUR", "amount_quote": "Rechnungsbetrag 73,50 EUR"}


class Book:
    """The ledger's side of a reading: what the local model answers, and what is opened."""

    def __init__(self, answer):
        self.answer, self.opened, self.asked = answer, [], 0

    async def document(self, system, user, schema):
        self.asked += 1
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer

    async def open(self, **duty):
        self.opened.append(duty)


@pytest.fixture
def home(tmp_path):
    (tmp_path / "papers").mkdir()
    return tmp_path / "papers"


@pytest.fixture
async def app(config, isolated_home, home, monkeypatch):
    monkeypatch.setattr(attachments, "words", lambda name, data, *_: (data.decode("utf-8"), ""))  # the real reader has its own tests
    config.documents.enabled, config.documents.folders = True, [str(home)]
    config.signals.enabled, config.meeting_texts.my_names = True, ["Can Örnek"]
    a = await SentientApp(config, llm=FakeProvider(), enable_background=False).start()
    yield a
    await a.stop()


async def ids(app) -> dict[str, str]:
    return {Path(r["path"]).name: r["doc"] for r in await app.store.fetchall("SELECT path, doc FROM document_places")}


async def ask(app, tool, **arguments) -> dict:
    return await tool.fn(app.agent.tool_context(None, "desktop"), **arguments)


# ---------------------------------------------------------------------------- who a file is
async def test_a_moved_renamed_and_changed_file_stays_the_same_document(app, home):
    (home / "scan.txt").write_text(BILL)
    await app.documents.look()
    doc = (await ids(app))["scan.txt"]
    (home / "2026").mkdir()
    (home / "scan.txt").rename(home / "2026/power.txt")
    await app.documents.look()
    assert await ids(app) == {"power.txt": doc}
    (home / "2026/power.txt").write_text(BILL + "\nZweite Seite mit Erläuterungen zum Verbrauch.")
    await app.documents.look()
    one = await app.documents.one(doc)
    assert one["versions"] == 2 and [h["what"] for h in one["history"]] == ["changed", "moved", "found"] and "scan.txt" in one["history"][1]["detail"]


async def test_renamed_and_changed_at_once_is_still_known(app, home):
    (home / "a.txt").write_text(BILL)
    await app.documents.look()
    doc = (await ids(app))["a.txt"]
    (home / "a.txt").rename(home / "b.txt")
    with (home / "b.txt").open("a") as f:
        f.write("more")
    await app.documents.look()
    assert await ids(app) == {"b.txt": doc}


async def test_copies_are_one_document_until_one_of_them_changes(app, home):
    (home / "a.txt").write_text(BILL)
    (home / "b.txt").write_text(BILL)
    await app.documents.look()
    known = await ids(app)
    assert known["a.txt"] == known["b.txt"]
    assert (await ask(app, tools.documents_list, copies=True))["documents"][0]["places"] == 2
    (home / "b.txt").write_text(BILL + "changed")
    await app.documents.look()
    known = await ids(app)
    assert known["a.txt"] != known["b.txt"]
    assert [link["relation"] for link in await app.documents.links.of(f"document:{known['b.txt']}")].count("came_from") == 1


async def test_an_unchanged_file_is_not_opened_again(app, home, monkeypatch):
    (home / "a.txt").write_text(BILL)
    await app.documents.look()
    monkeypatch.setattr("sentient.documents.survey.fingerprint", lambda p: pytest.fail("opened"))
    monkeypatch.setattr(attachments, "words", lambda *a: pytest.fail("read"))
    assert (await app.documents.look())["read"] == 0


async def test_a_folder_that_cannot_be_read_makes_nothing_gone(app, home):
    (home / "in").mkdir()
    (home / "in/a.txt").write_text(BILL)
    await app.documents.look()
    (home / "in").chmod(0)
    try:
        await app.documents.look()
        assert "a.txt" in await ids(app)
    finally:
        (home / "in").chmod(0o700)
    home.rename(home.with_name("away"))
    await app.documents.look()
    assert "a.txt" in await ids(app)


async def test_a_deleted_file_keeps_its_history_and_comes_back_as_itself(app, home):
    (home / "a.txt").write_text(BILL)
    await app.documents.look()
    doc = (await ids(app))["a.txt"]
    (home / "a.txt").unlink()
    await app.documents.look()
    assert (await app.documents.one(doc))["places"] == [] and (await app.documents.listed())["of"] == 0
    (home / "again.txt").write_text(BILL)
    await app.documents.look()
    assert await ids(app) == {"again.txt": doc}


async def test_code_projects_hidden_files_and_links_are_passed_over(app, home):
    (home / "shop").mkdir()
    for name in ("package.json", "readme.md"):
        (home / "shop" / name).write_text(BILL)
    (home / ".hidden.txt").write_text(BILL)
    (home.parent / "outside.txt").write_text(BILL)
    (home / "link.txt").symlink_to(home.parent / "outside.txt")
    await app.documents.look()
    assert await ids(app) == {} and app.documents.last["program_folders"] == 1


# ---------------------------------------------------------------------------- what is kept out
@pytest.mark.parametrize(("name", "text"), [("şifreler.txt", "mail hunter2secret"), ("Reisepass.txt", "Name Can Örnek Nummer C01X00T47 gültig bis 2030 und mehr Wörter"),
                                            ("scan.txt", "REPUBLIC Name Can one two three four five six\nP<UTOOERNEK<<CAN<<<<<<<<<<<<<<<<<<<<<<<<<<<<")])
async def test_passwords_and_identity_papers_leave_no_words_behind(app, home, name, text):
    (home / name).write_text(text)
    await app.documents.look()
    [doc] = (await ids(app)).values()
    assert (await app.documents.one(doc))["state"] == "kept_out" and await app.documents.text(doc) == ""
    assert (await app.documents.words.fetchone("SELECT (SELECT COUNT(*) FROM texts) + (SELECT COUNT(*) FROM pieces) + (SELECT COUNT(*) FROM piece_words) AS n"))["n"] == 0


async def test_a_letter_that_mentions_an_identity_card_is_read_and_its_password_is_masked(app, home):
    (home / "brief.txt").write_text("Sehr geehrter Herr Örnek, bitte bringen Sie Ihren Personalausweis zum Termin mit. Ihr Passwort: hunter2secret gilt ab sofort.")
    await app.documents.look()
    [doc] = (await ids(app)).values()
    text = await app.documents.text(doc)
    assert "Personalausweis" in text and "hunter2secret" not in text


# ---------------------------------------------------------------------------- what it says
@pytest.mark.parametrize(("text", "wanted"), [
    (BILL, {"type": "invoice", "day": date.today().isoformat(), "invoice_number": "88-12041", "customer_number": "4471-22"}),
    ("Örnek Elektronik A.Ş.\nFatura No: ABC2026000123\nFatura Tarihi: 3 Kasım 2026\n1 adet kulaklık, 2 yıl garanti", {"type": "invoice", "day": "2026-11-03", "warranty_until": "2028-11-03"}),
    ("Sample Shop Ltd\nInvoice No: INV-20931\nInvoice date: 2026-08-31\nOne lamp with 6 months warranty", {"type": "invoice", "day": "2026-08-31", "warranty_until": "2027-02-28"}),
])
def test_rules_read_bills_in_three_languages(text, wanted):
    said = {f.name: f.value for f in details.by_rule("scan.pdf", text)}
    assert wanted.items() <= said.items()


@pytest.mark.parametrize(("text", "wanted"), [
    ("Stadtwerke\nIhre Rechnung\nVertragskonto: 12\nzu Ihrem Stromvertrag", ("invoice", True)),
    ("Kunde 12\nvielen Dank für Ihren Auftrag, zu dem wir Ihnen den Vertrag und unser neues Angebot gern noch einmal erklären.", ("offer", False)),
    ("Örnek A.Ş.\nHizmet Sözleşmesi\nTaraflar arasında, faturalar aylık kesilir.", ("contract", True)),
    ("Muster GmbH\nMietvertrag\nzwischen A und B, die Rechnung folgt", ("contract", True)),
])
def test_a_heading_is_sure_and_a_mention_is_a_guess(text, wanted):
    assert details.type_of("scan.pdf", text) == wanted


async def test_the_model_decides_only_what_was_a_guess(app, home):
    (home / "a.txt").write_text("Kunde 12\nvielen Dank, wir erklären Ihnen hiermit noch einmal den Vertrag über die Lieferung von Strom ausführlich.")
    (home / "b.txt").write_text(BILL)
    await app.documents.look()
    known = await ids(app)
    for _ in range(2):
        await app.documents.read_next(Book({"type": "letter"}))
    fields = await app.documents.fields(known.values())
    assert fields[known["a.txt"]]["type"]["value"] == "letter" and fields[known["b.txt"]]["type"]["value"] == "invoice"


def pdf(xml: str, name: str = "data.xml") -> bytes:
    made, out = PdfWriter(), io.BytesIO()
    made.add_blank_page(100, 100)
    made.add_attachment(name, xml.encode())
    made.write(out)
    return out.getvalue()


UBL = ('<{0} xmlns="urn:oasis:names:specification:ubl:schema:xsd:{0}-2" xmlns:b="urn:b" xmlns:a="urn:a"><b:ID>{1}</b:ID><b:IssueDate>2026-12-02</b:IssueDate>{2}'
       "<a:{3}><a:Party><a:PartyName><b:Name>Beispiel GmbH</b:Name></a:PartyName></a:Party></a:{3}><a:{4}><a:Party><a:PartyLegalEntity><b:RegistrationName>Örnek &amp; Co</b:RegistrationName>"
       '</a:PartyLegalEntity></a:Party></a:{4}><a:{5}><b:PayableAmount currencyID="EUR">1190.5</b:PayableAmount></a:{5}></{0}>')
ORDER = UBL.format("Order", "S00042", "", "SellerSupplierParty", "BuyerCustomerParty", "AnticipatedMonetaryTotal")
INVOICE = UBL.format("Invoice", "RE/2026/0042", "<b:DueDate>2026-12-16</b:DueDate>", "AccountingSupplierParty", "AccountingCustomerParty", "LegalMonetaryTotal")
CII = ('<r:CrossIndustryInvoice xmlns:r="urn:r" xmlns="urn:x"><ExchangedDocument><ID>F-77</ID><IssueDateTime><DateTimeString format="102">20261202</DateTimeString></IssueDateTime></ExchangedDocument>'
       "<SupplyChainTradeTransaction><ApplicableHeaderTradeAgreement><SellerTradeParty><Name>Beispiel GmbH</Name></SellerTradeParty><BuyerTradeParty><Name>Can Örnek</Name></BuyerTradeParty>"
       "</ApplicableHeaderTradeAgreement><ApplicableHeaderTradeSettlement><InvoiceCurrencyCode>EUR</InvoiceCurrencyCode><SpecifiedTradePaymentTerms><DueDateDateTime><DateTimeString>20261216</DateTimeString>"
       "</DueDateDateTime></SpecifiedTradePaymentTerms><SpecifiedTradeSettlementHeaderMonetarySummation><GrandTotalAmount>99.9</GrandTotalAmount></SpecifiedTradeSettlementHeaderMonetarySummation>"
       "</ApplicableHeaderTradeSettlement></SupplyChainTradeTransaction></r:CrossIndustryInvoice>")


@pytest.mark.parametrize(("xml", "by_rule", "wanted"), [
    (INVOICE, "other", {"type": "invoice", "invoice_number": "RE/2026/0042", "day": "2026-12-02", "deadline": "2026-12-16", "amount": "1190.50 EUR", "sender": "Beispiel GmbH", "recipient": "Örnek & Co"}),
    (ORDER, "offer", {"type": "offer", "order_number": "S00042", "day": "2026-12-02", "amount": "1190.50 EUR", "sender": "Beispiel GmbH", "recipient": "Örnek & Co"}),
    (ORDER, "invoice", {"type": "order", "order_number": "S00042", "day": "2026-12-02", "amount": "1190.50 EUR", "sender": "Beispiel GmbH", "recipient": "Örnek & Co"}),
    (CII, "invoice", {"type": "invoice", "invoice_number": "F-77", "day": "2026-12-02", "deadline": "2026-12-16", "amount": "99.90 EUR", "sender": "Beispiel GmbH", "recipient": "Can Örnek"}),
])
def test_an_invoice_inside_a_file_is_read_without_guessing(xml, by_rule, wanted):
    found = einvoice.fields(einvoice.embedded(pdf(xml)), by_rule)
    assert details.as_dict([vars(f) for f in found]) == wanted and {f.origin for f in found} == {"source"}


@pytest.mark.parametrize("data", [b"Rechnung", b"%PDF-1.7 broken", pdf("<html/>"), pdf("no xml"), pdf(INVOICE, "data.txt"), pdf('<!DOCTYPE x [<!ENTITY a "b">]>' + INVOICE)])
def test_anything_else_inside_a_file_is_passed_over(data):
    assert einvoice.embedded(data) is None


async def test_the_data_inside_goes_before_the_page_and_spares_the_model(app, home, monkeypatch):
    monkeypatch.setattr(attachments, "words", lambda name, data, *_: ("Technikhaus Beispiel\nDie Rechnung folgt nach der Lieferung, sobald alles bei Ihnen angekommen ist.\nDatum 05.11.2026", ""))
    (home / "S00042.pdf").write_bytes(pdf(ORDER))
    (home / "bill.pdf").write_bytes(pdf(INVOICE))
    await app.documents.look()
    known = await ids(app)
    got = (await app.documents.fields(known.values()))
    order, bill = got[known["S00042.pdf"]], got[known["bill.pdf"]]
    assert (order["type"]["value"], order["type"]["origin"], order["day"]["value"]) == ("order", "source", "2026-12-02") and bill["deadline"]["value"] == "2026-12-16"
    assert {link["relation"] for link in await app.documents.links.of(f"document:{known['S00042.pdf']}")} >= {"from", "for"}
    assert await app.documents.waiting() == 1  # the bill: what has to be done is a question for the model


async def test_a_paper_to_the_client_is_the_clients_and_one_that_names_it_is_a_suggestion(app, home, monkeypatch):
    app.config.signals.clients = ["Örnek"]
    monkeypatch.setattr(attachments, "words", lambda name, data, *_: ("Technikhaus Beispiel\nDas Gerät steht bei Örnek im Lager und wird in den nächsten Tagen geholt.", ""))
    (home / "S00042.pdf").write_bytes(pdf(ORDER))
    (home / "note.pdf").write_bytes(pdf("<html/>"))
    await app.documents.look()
    known = await ids(app)
    ties = {r["a"][9:]: r["origin"] for r in await app.store.fetchall("SELECT a, origin FROM links WHERE relation = 'belongs_to'")}
    assert ties == {known["S00042.pdf"]: "source", known["note.pdf"]: "maybe"}


async def test_papers_read_before_the_rules_learned_something_are_looked_at_once_more(app, home, monkeypatch):
    monkeypatch.setattr(attachments, "words", lambda name, data, *_: ("Technikhaus Beispiel\nVielen Dank für Ihr Vertrauen, wir melden uns in den nächsten Tagen bei Ihnen.", ""))
    (home / "S00042.pdf").write_bytes(pdf(ORDER))
    await app.documents.look()
    doc = (await ids(app))["S00042.pdf"]
    await app.store.execute("DELETE FROM document_fields")
    await app.documents.set_field(doc, "type", "offer")
    await app.store.execute("UPDATE documents SET rules = 0")
    monkeypatch.setattr(attachments, "words", lambda name, data, *_: pytest.fail("its words are known"))
    await app.documents.look()
    got = (await app.documents.fields([doc]))[doc]
    assert got["type"] == {"value": "offer", "origin": "user", "quote": ""} and got["order_number"]["value"] == "S00042"
    await app.store.execute("DELETE FROM document_fields")
    await app.documents.look()  # only once
    assert (await app.documents.fields([doc]))[doc] == {}


def test_no_warranty_is_invented():
    assert not [f for f in details.by_rule("a.pdf", "Rechnung vom 03.11.2026\n1 Lampe 20,00 EUR") if f.name == "warranty_until"]


async def test_a_bill_becomes_a_duty_with_its_proof(app, home):
    (home / "scan.txt").write_text(BILL)
    await app.documents.look()
    book = Book(SAYS)
    assert await app.documents.read_next(book) and not await app.documents.read_next(book)
    [duty] = book.opened
    assert duty["source"] == "document" and duty["private"] and duty["due"] == SOON.isoformat() and duty["person"] == SAYS["sender"]
    found = (await ask(app, tools.documents_list, about="stadtwerke beispielheim"))["documents"]
    assert found[0]["amount"] == "73.50 EUR" and found[0]["deadline"] == SOON.isoformat()


async def test_what_the_paper_does_not_say_is_dropped(app, home):
    (home / "scan.txt").write_text(BILL)
    await app.documents.look()
    book = Book(SAYS | {"sender": "Another Firm Inc", "amount": "735,00 EUR", "task_quote": "You must call us at once.", "product": "Solar panel"})
    await app.documents.read_next(book)
    [doc] = (await ids(app)).values()
    known = (await app.documents.fields([doc]))[doc]
    assert not {"sender", "task", "deadline", "product"} & set(known) and book.opened == [] and known["amount"]["value"] == "73.50 EUR"


@pytest.mark.parametrize("to", ["Örnek Handels GmbH", "Can Başka", ""])
async def test_a_bill_to_somebody_else_is_not_the_users_duty(app, home, to):
    (home / "scan.txt").write_text(BILL.replace("Herr Can Örnek", to))
    await app.documents.look()
    book = Book(SAYS | {"recipient": to})
    await app.documents.read_next(book)
    assert book.opened == [] and (await app.documents.listed(due_until=SOON.isoformat()))["of"] == 1  # still found by its day


async def test_an_old_paper_opens_nothing(app, home):
    old = BILL.replace(f"{date.today():%d.%m.%Y}", "03.02.2024").replace(f"{SOON:%d.%m.%Y}", "17.02.2024")
    (home / "old.txt").write_text(old)
    await app.documents.look()
    book = Book(SAYS | {"deadline": "2024-02-17", "task_quote": "Bitte überweisen Sie den Betrag bis 17.02.2024 auf unser Konto."})
    await app.documents.read_next(book)
    assert book.asked == 1 and book.opened == []


async def test_a_paper_the_model_cannot_read_is_left_after_two_tries(app, home):
    (home / "scan.txt").write_text(BILL)
    await app.documents.look()
    book = Book(NotJudged("no"))
    for _ in range(2):
        with pytest.raises(NotJudged):
            await app.documents.read_next(book)
    assert not await app.documents.read_next(book) and book.asked == 2


async def test_the_users_word_stands_above_rules_and_model(app, home):
    (home / "scan.txt").write_text(BILL)
    await app.documents.look()
    [doc] = (await ids(app)).values()
    assert (await ask(app, tools.documents_correct, id=doc, field="sender", value="Energie Muster"))["done"]
    assert (await ask(app, tools.documents_correct, id=doc, field="deadline", value=""))["done"]
    await app.documents.read_next(Book(SAYS))
    fields = (await app.documents.fields([doc]))[doc]
    assert fields["sender"]["value"] == "Energie Muster" and "deadline" not in fields


# ---------------------------------------------------------------------------- what belongs together
async def test_same_number_ties_and_a_wrong_tie_stays_undone(app, home):
    (home / "bill.txt").write_text(WASHER.replace("Rechnung 55213", "Rechnung Nr. 55213"))
    (home / "repair.txt").write_text("Reparaturbericht zur Waschmaschine\nRechnungsnummer: 55213\nDie Pumpe wurde kostenlos getauscht und geprüft.")
    await app.documents.look()
    known = await ids(app)
    [link] = await app.documents.links.of(f"document:{known['bill.txt']}")
    assert link["to"] == f"document:{known['repair.txt']}" and link["relation"] == "same_matter"
    assert (await ask(app, tools.documents_correct, untie=link["link"]))["done"]
    await app.documents.links.by_number(known["bill.txt"])
    assert await app.documents.links.of(f"document:{known['bill.txt']}") == []


async def test_papers_that_say_the_same_are_told_apart_from_copies_and_from_likenesses(app, home):
    long = BILL + " ".join(f"Posten{i} Strom für den Monat" for i in range(30))
    for name, text in (("a.txt", long), ("same.txt", long.replace("\n", "\n\n")), ("new.txt", long.replace("Posten7 ", "Posten99 ")), ("other.txt", WASHER * 4), ("short.txt", "Rechnung Nr. 88 " * 4)):
        (home / name).write_text(text)
    await app.documents.look()
    known = await ids(app)

    async def ties() -> set:
        names = {v: k for k, v in known.items()}
        return {(*sorted(names[r[side][9:]] for side in "ab"), r["relation"]) for r in await app.store.fetchall(
            "SELECT a, b, relation FROM links WHERE ended_at IS NULL AND relation IN ('same_words', 'nearly_same')")}

    assert await ties() == {("a.txt", "same.txt", "same_words"), ("a.txt", "new.txt", "nearly_same"), ("new.txt", "same.txt", "nearly_same")}
    (home / "same.txt").write_text(" ".join(f"Ganz anderes Wort{i}" for i in range(40)))
    await app.documents.look()
    assert await ties() == {("a.txt", "new.txt", "nearly_same")}


async def test_one_product_gathers_its_papers(app, home):
    (home / "bill.txt").write_text(WASHER)
    (home / "manual.txt").write_text("Bedienungsanleitung\nSchließen Sie das Gerät an und lesen Sie alle Hinweise sorgfältig durch.")
    await app.documents.look()
    known = await ids(app)
    for name in known:
        assert (await ask(app, tools.documents_tie, id=known[name], to="product", name="Waschmaschine W7"))["tied"]
    assert {d["name"] for d in (await ask(app, tools.documents_list, about="waschmaschine w7"))["documents"]} == set(known)


async def test_a_name_that_is_only_alike_is_a_suggestion_and_a_merge_can_be_undone(app):
    links = app.documents.links
    a, b = await links.thing("organisation", "Muster Energie GmbH", "model"), await links.thing("organisation", "MUSTER Energie G.m.b.H.", "model")
    assert a == b
    c = await links.thing("organisation", "Muster Energie Service Nord", "model")
    d = await links.thing("organisation", "Muster Energie Service", "model")
    assert len({a, c, d}) == 3 and [s["relation"] for s in await links.suggestions()] == ["same_as"]
    assert await links.merge(d, c) and await links.thing("organisation", "Muster Energie Service", "model") == c
    assert await links.split(d) and await links.thing("organisation", "Muster Energie Service", "model") == d


async def test_two_legal_forms_are_two_firms_and_a_name_without_one_is_only_a_suggestion(app):
    links = app.documents.links
    gmbh, ag = await links.thing("organisation", "Orion GmbH", "source"), await links.thing("organisation", "Orion AG", "source")
    assert gmbh != ag and await links.suggestions() == []
    bare = await links.thing("organisation", "Orion", "model")
    assert bare not in (gmbh, ag) and {s["relation"] for s in await links.suggestions()} == {"same_as"} and len(await links.suggestions()) == 2
    assert await links._named("Orion GmbH") == [gmbh, bare] and set(await links._named("orion")) == {gmbh, ag, bare}


@pytest.mark.parametrize(("name", "wanted"), [
    ("Orion GmbH & Co. KG", ("orion", "gmbh kg")), ("Yıldız Elektrik San. ve Tic. A.Ş.", ("yildiz elektrik", "as")), ("Deniz Tekstil Ltd. Şti.", ("deniz tekstil", "ltd")),
    ("Orion Deutschland GmbH", ("orion", "de gmbh")), ("Gartenfreunde e. V.", ("gartenfreunde", "ev")), ("As Motor", ("as motor", "")), ("AG", ("ag", "")), ("Can Örnek", ("can ornek", ""))])
def test_a_name_and_its_legal_form(name, wanted):
    assert named(name) == wanted


def bill(sender: str, number="2026-0042", customer="", more="") -> str:
    return (f"{sender}\nRechnung Nr. {number}\nRechnungsdatum: 05.10.2026\n" + (f"Kundennummer: {customer}\n" if customer else "")
            + f"Wir berechnen Ihnen die vereinbarten Leistungen wie besprochen. {more}\n")


async def ties(app, relation: str) -> dict[tuple[str, str], str]:
    names = {f"document:{v}": k for k, v in (await ids(app)).items()}
    return {tuple(sorted((names[r["a"]], names[r["b"]]))): r["origin"] for r in await app.store.fetchall("SELECT a, b, origin FROM links WHERE ended_at IS NULL AND relation = ?", (relation,))}


async def test_the_same_number_from_two_firms_is_no_tie_and_from_an_unknown_one_a_suggestion(app, home):
    (home / "pluto.txt").write_text(bill("Pluto GmbH"))
    (home / "saturn.txt").write_text(bill("Saturn GmbH", more="Vielen Dank"))
    await app.documents.look()
    known = await ids(app)
    assert await ties(app, "same_matter") == {("pluto.txt", "saturn.txt"): "maybe"}  # nobody knows yet who sent them
    for name in ("pluto", "saturn"):
        await app.documents.set_field(known[f"{name}.txt"], "sender", f"{name.title()} GmbH")
    assert await ties(app, "same_matter") == {}
    await app.documents.set_field(known["saturn.txt"], "sender", "Pluto GmbH")
    assert await ties(app, "same_matter") == {("pluto.txt", "saturn.txt"): "source"}


async def test_the_customer_number_beside_it_proves_the_same_firm(app, home):
    (home / "bill.txt").write_text(bill("Pluto", customer="K-20417"))
    (home / "again.txt").write_text(bill("Pluto", customer="K-20417", more="Zweite Ausfertigung für Ihre Unterlagen"))
    await app.documents.look()
    assert await ties(app, "same_matter") == {("again.txt", "bill.txt"): "source"}


async def test_a_corrected_sender_takes_the_paper_out_of_the_old_ones_results(app, home):
    (home / "bill.txt").write_text(bill("Pluto GmbH"))
    await app.documents.look()
    [doc] = (await ids(app)).values()
    await app.documents.set_field(doc, "sender", "Pluto GmbH")
    assert (await app.documents.listed(about="Pluto GmbH"))["of"] == 1
    await app.documents.set_field(doc, "sender", "Saturn GmbH")
    assert (await app.documents.listed(about="Pluto GmbH"))["of"] == 0 and (await app.documents.listed(about="Saturn GmbH"))["of"] == 1
    old = await app.store.fetchone("SELECT ended_by FROM links WHERE relation = 'from' AND ended_at IS NOT NULL")
    assert old["ended_by"] == "source"  # kept as history, and the user never said that this firm is wrong for good
    await app.documents.set_field(doc, "sender", "Pluto GmbH")
    assert (await app.documents.listed(about="Pluto GmbH"))["of"] == 1


async def test_a_tie_stays_while_one_of_its_grounds_holds(app, home):
    for name in ("a.txt", "b.txt"):
        (home / name).write_text(f"Pluto GmbH {name}\nRechnungsnummer: 2026-0042\nBestellnummer: B-77120\nKundennummer: K-20417\nWir danken für Ihren Auftrag und das Vertrauen in uns.")
    await app.documents.look()
    known = await ids(app)
    [link] = await app.store.fetchall("SELECT id FROM links WHERE relation = 'same_matter'")
    assert len(await app.documents.links.grounds(link["id"])) == 2
    (home / "b.txt").write_text("Pluto GmbH\nBestellnummer: B-77120\nKundennummer: K-20417\nWir danken für Ihren Auftrag und das Vertrauen in uns.")
    await app.documents.look()
    assert [g["ground"] for g in await app.documents.links.grounds(link["id"])] == ["number:order_number B-77120"] and len(await ties(app, "same_matter")) == 1
    (home / "b.txt").write_text("Pluto GmbH\nKundennummer: K-20417\nWir danken für Ihren Auftrag und das Vertrauen in uns.")
    await app.documents.look()
    assert await ties(app, "same_matter") == {}
    await app.documents.links.tie(f"document:{known['a.txt']}", f"document:{known['b.txt']}", "same_matter", "user")
    await app.documents.look()
    assert await ties(app, "same_matter") == {("a.txt", "b.txt"): "user"}


async def test_what_a_field_says_names_the_version_it_was_read_in(app, home):
    (home / "bill.txt").write_text(bill("Pluto GmbH"))
    await app.documents.look()
    [doc] = (await ids(app)).values()
    await app.documents.read_closely(await app.store.fetchone("SELECT d.*, NULL AS day FROM documents d"), Book(SAYS | {"sender": "Pluto GmbH", "recipient": "", "amount": "", "amount_quote": "", "must_act": "no"}))
    (home / "bill.txt").write_text(bill("Pluto GmbH", number="2026-0043"))
    await app.documents.look()
    fields = (await app.documents.one(doc))["fields"]
    assert fields["sender"]["earlier_version"] and not fields["invoice_number"].get("earlier_version") and fields["invoice_number"]["value"] == "2026-0043"


async def test_a_paper_that_cannot_be_read_any_more_keeps_what_was_known_and_a_secret_one_loses_it(app, home, monkeypatch):
    (home / "bill.txt").write_text(bill("Pluto GmbH"))
    await app.documents.look()
    [doc] = (await ids(app)).values()
    monkeypatch.setattr(attachments, "words", lambda name, data, *_: ("", "broken"))
    (home / "bill.txt").write_text("x")
    await app.documents.look()
    assert (await app.documents.one(doc))["fields"]["invoice_number"]["earlier_version"]
    (home / "bill.txt").rename(home / "passwort.txt")
    (home / "passwort.txt").write_text("y")
    await app.documents.look()
    assert (await app.documents.one(doc))["fields"] == {}


async def test_only_the_words_of_the_newest_version_are_searched(app, home):
    (home / "bill.txt").write_text(bill("Pluto GmbH", more="Zwetschgenkuchen"))
    await app.documents.look()
    (home / "bill.txt").write_text(bill("Pluto GmbH", more="Apfelstrudel"))
    await app.documents.look()
    assert (await app.documents.words.fetchone("SELECT COUNT(DISTINCT hash) AS n FROM pieces"))["n"] == 1
    assert (await app.documents.words.fetchone("SELECT COUNT(*) AS n FROM piece_words WHERE piece_words MATCH 'Zwetschgenkuchen'"))["n"] == 0
    assert (await app.documents.words.fetchone("SELECT COUNT(*) AS n FROM texts"))["n"] == 2  # what it said before can still be read


async def test_the_end_of_a_long_paper_is_found_and_one_cut_by_an_earlier_version_is_read_again(app, home):
    long = BILL + "\n".join(f"Absatz {i}: Der Verbrauch wird jeden Monat abgelesen und dem Kunden mitgeteilt." for i in range(900)) + "\nDie Zählernummer lautet Quittenbaum."
    (home / "long.txt").write_text(long)
    await app.documents.look()
    [hit] = await app.documents.search("", ["quittenbaum"])
    assert "Quittenbaum" in hit["text"] and "only_the_beginning_was_read" not in await app.documents.one(hit["doc"])
    await app.documents.words.execute("UPDATE texts SET text = substr(text, 1, 20000), most = 20000")
    await app.documents.words.execute("DELETE FROM piece_words")
    await app.documents.words.execute("DELETE FROM pieces")
    assert (await app.documents.one(hit["doc"]))["only_the_beginning_was_read"] and await app.documents.search("", ["quittenbaum"]) == []
    await app.documents._read_again()
    await app.documents.look()
    assert len(await app.documents.search("", ["quittenbaum"])) == 1


async def test_a_long_table_is_searched_by_words_and_only_its_beginning_by_meaning(app, home):
    (home / "liste.csv").write_text("Artikel;Menge;Lager\n" + "\n".join(f"Schraube Nummer {i};{i};Halle" for i in range(2000)) + "\nQuittenbaum;1;Halle")
    await app.documents.look()
    kinds = {r["m"]: r["n"] for r in await app.documents.words.fetchall("SELECT model = 'words only' AS m, COUNT(*) AS n FROM pieces GROUP BY 1")}
    assert kinds[0] == 10 and kinds[1] > 10
    assert len(await app.documents.search("", ["quittenbaum"])) == 1


async def test_a_correction_reaches_the_duty_that_came_from_the_paper(app, home):
    (home / "scan.txt").write_text(BILL)
    await app.documents.look()
    [doc] = (await ids(app)).values()
    await app.documents.read_closely(await app.store.fetchone("SELECT d.*, NULL AS day FROM documents d"), await Talker(SAYS).on(app))
    duty = await app.store.fetchone("SELECT * FROM signals")
    assert duty["due_at"] == SOON.isoformat() and duty["closed_at"] is None
    later = (SOON + timedelta(days=9)).isoformat()
    await app.documents.set_field(doc, "deadline", later)
    await app.documents.set_field(doc, "sender", "Energie Muster")
    duty = await app.store.fetchone("SELECT * FROM signals")
    assert (duty["due_at"], duty["person"]) == (later, "Energie Muster")
    await app.documents.set_field(doc, "task", "")
    assert (await app.store.fetchone("SELECT closed_at FROM signals"))["closed_at"]


class Talker:
    """A real ledger whose model gives one answer."""

    def __init__(self, answer):
        self.answer = answer

    async def on(self, app):
        ledger = Ledger(app, None, None, datetime.now(UTC))

        async def document(*_):
            return self.answer

        ledger.document = document
        return ledger


async def test_a_collection_fills_itself(app, home):
    (home / "bill.txt").write_text(BILL)
    await app.documents.look()
    assert (await ask(app, tools.documents_collection, name="Bills", type="invoice"))["holds_now"] == 1
    (home / "washer.txt").write_text(WASHER)
    await app.documents.look()
    assert (await ask(app, tools.documents_list, collection="bills"))["of"] == 2


async def test_warranties_that_end_soon(app, home):
    (home / "washer.txt").write_text(WASHER)
    (home / "bill.txt").write_text(BILL)
    await app.documents.look()
    far = (date.today() + timedelta(days=900)).isoformat()
    assert [d["name"] for d in (await ask(app, tools.documents_list, warranty_until=far))["documents"]] == ["washer.txt"]
    assert (await ask(app, tools.documents_list, warranty_until=(date.today() + timedelta(days=30)).isoformat()))["of"] == 0


# ---------------------------------------------------------------------------- moving
async def test_a_list_changes_nothing_until_yes_and_can_be_taken_back(app, home):
    (home / "scan.txt").write_text(BILL)
    (home / "washer.txt").write_text(WASHER)
    (home / "notes.txt").write_text("just a few words of no known kind at all, ten or more of them")
    await app.documents.look()
    before, known = sorted(p.name for p in home.iterdir()), await ids(app)
    plan = await ask(app, tools.documents_plan, folder=str(home), scheme="type_year")
    assert plan["files"] == 2 and sorted(p.name for p in home.iterdir()) == before
    done = await ask(app, tools.documents_carry_out, plan=plan["plan"])
    assert done["failed"] == 0 and (home / "notes.txt").exists() and not (home / "scan.txt").exists()
    after = await ids(app)
    assert set(after.values()) == set(known.values())  # the same documents, at new places
    await ask(app, tools.documents_carry_out, plan=plan["plan"], take_back=True)
    assert await ids(app) == known and (home / "scan.txt").read_text() == BILL


async def _in_two_folders(app, home) -> tuple[Path, Path]:
    short, long = home / "a.txt", home / "bills of the house" / "power.txt"
    long.parent.mkdir()
    for place in (short, long):
        place.write_text(BILL)
    await app.documents.look()
    return short, long


async def test_a_copy_is_found_in_each_folder_it_lies_in(app, home):
    _, long = await _in_two_folders(app, home)
    [d] = (await ask(app, tools.documents_list, folder=str(long.parent)))["documents"]
    assert d["path"] == str(long) and d["places"] == 2
    assert not (await app.documents.listed(folder=str(home / "bills")))["of"]  # a folder whose name only begins alike


async def test_without_a_folder_a_copy_is_shown_once_at_its_shortest_place(app, home):
    short, _ = await _in_two_folders(app, home)
    for asked in ({}, {"copies": True}, {"type": "invoice"}):
        [d] = (await app.documents.listed(**asked))["documents"]
        assert d["path"] == str(short) and d["places"] == 2


async def test_a_folder_is_put_in_order_with_its_own_copy(app, home):
    short, long = await _in_two_folders(app, home)
    plan = await ask(app, tools.documents_plan, folder=str(long.parent), scheme="type_year")
    [row] = await app.store.fetchall("SELECT source, target FROM file_moves WHERE plan = ?", (plan["plan"],))
    assert row["source"] == str(long) and Path(row["target"]).is_relative_to(long.parent)
    await ask(app, tools.documents_carry_out, plan=plan["plan"])
    assert short.exists() and not long.exists()


@pytest.fixture
def other_disk(tmp_path):
    shm = Path("/dev/shm")
    if not shm.is_dir() or not os.access(shm, os.W_OK) or shm.stat().st_dev == tmp_path.stat().st_dev:
        pytest.skip("no second file system here")
    with tempfile.TemporaryDirectory(dir=shm) as d:
        yield Path(d).resolve()


async def test_a_file_stays_where_it_is_when_the_other_folder_is_on_another_disk(app, home, other_disk):
    (home / "a.txt").write_text(BILL)
    (home / "away").symlink_to(other_disk)
    await app.documents.look()
    plan = await app.documents.moves.plan("x", [{"doc": (await ids(app))["a.txt"], "folder": "away/2026/bills"}])
    done = await app.documents.moves.carry_out(plan["plan"])
    assert done["failed"] == 1 and (home / "a.txt").read_text() == BILL and not any(other_disk.iterdir())
    assert "another disk" in done["moves"][0]["error"]


def test_carrying_out_asks_the_user_and_planning_does_not():
    assert tools.documents_carry_out.risk.name == "write" and not tools.documents_carry_out.internal and not tools.documents_carry_out.allow_for_chat
    assert tools.documents_plan.internal


async def test_nothing_is_overwritten_and_a_changed_file_stays(app, home):
    (home / "a.txt").write_text(BILL)
    (home / "b.txt").write_text(WASHER)
    await app.documents.look()
    known = await ids(app)
    plan = await app.documents.moves.plan("x", [{"doc": known["a.txt"], "folder": "in", "name": "one"}, {"doc": known["b.txt"], "folder": "in", "name": "two"}])
    (home / "in").mkdir()
    (home / "in/one.txt").write_text("somebody else's")
    (home / "b.txt").write_text("changed since")
    done = await app.documents.moves.carry_out(plan["plan"])
    assert done["failed"] == 2 and (home / "in/one.txt").read_text() == "somebody else's"
    assert (home / "a.txt").read_text() == BILL and (home / "b.txt").read_text() == "changed since"
    with pytest.raises(Refused):
        await app.documents.moves.carry_out(plan["plan"])


async def test_a_list_cannot_leave_the_folders(app, home):
    (home / "a.txt").write_text(BILL)
    await app.documents.look()
    doc = (await ids(app))["a.txt"]
    plan = await app.documents.moves.plan("x", [{"doc": doc, "folder": "../../out", "name": "../../x"}])
    [row] = await app.store.fetchall("SELECT target FROM file_moves WHERE plan = ?", (plan["plan"],))
    assert Path(row["target"]).resolve().is_relative_to(home)


async def test_a_crash_between_the_two_steps_leaves_one_file(app, home):
    (home / "a.txt").write_text(BILL)
    await app.documents.look()
    plan = await app.documents.moves.plan("x", [{"doc": (await ids(app))["a.txt"], "name": "b"}])
    await app.store.execute("UPDATE file_moves SET state = 'doing' WHERE plan = ?", (plan["plan"],))
    os.link(home / "a.txt", home / "b.txt")
    await app.documents.moves.recover()
    assert [p.name for p in home.iterdir()] == ["a.txt"] and (await app.documents.moves.show(plan["plan"]))["failed"] == 1


def test_a_link_is_never_moved(tmp_path):
    (tmp_path / "real.txt").write_text("x")
    (tmp_path / "link.txt").symlink_to(tmp_path / "real.txt")
    with pytest.raises(Refused):
        move(str(tmp_path / "link.txt"), str(tmp_path / "new.txt"), "x")


# ---------------------------------------------------------------------------- the chat, the window, the phone
async def test_the_shared_search_finds_papers_by_word_and_by_sender(app, home):
    (home / "scan.txt").write_text(BILL)
    await app.documents.look()
    await app.documents.read_next(Book(SAYS))
    [hit] = (await ask(app, find_everywhere, words="Rechnungsbetrag", sources=["document"]))["results"]
    assert hit["document_id"] and hit["kind"] == "invoice"
    assert (await ask(app, find_everywhere, person="Can Örnek", sources=["document"]))["results"]


async def test_only_the_users_own_question_gets_in(app, home):
    (home / "scan.txt").write_text(BILL)
    await app.documents.look()
    context = app.agent.tool_context(None, "desktop")
    context.origin = "proactive"
    assert await tools.documents_list.fn(context) == tools.NOT_ASKED and await tools.documents_show.fn(context, id="x") == tools.NOT_ASKED
    assert await tools.documents_list.fn(app.agent.tool_context(None, "mcp")) == tools.NOT_ASKED


def test_the_window_opens_the_file_and_carries_out_a_list(config, isolated_home, home, monkeypatch):
    monkeypatch.setenv("SENTIENT_GATEWAY_TOKEN", "t")
    monkeypatch.setattr(attachments, "words", lambda name, data, *_: (data.decode("utf-8"), ""))
    config.documents.enabled, config.documents.folders = True, [str(home)]
    (home / "scan.txt").write_text(BILL)
    (home / "Reisepass.txt").write_text("Name Can Örnek")
    core = SentientApp(config, llm=FakeProvider(), db_path=isolated_home / "n.db", enable_background=False)
    with TestClient(create_app(core)) as web:
        web.portal.call(core.documents.look)
        known = web.portal.call(ids, core)
        assert web.get("/api/documents").status_code == 401
        web.headers.update({"Authorization": "Bearer t"})
        assert web.get("/api/documents").json()["states"] == {"read": 1, "kept_out": 1}
        assert web.get(f"/api/documents/{known['scan.txt']}/file").text == BILL
        assert web.get(f"/api/documents/{known['Reisepass.txt']}/file").status_code == 200  # the user's own eyes
        assert web.get("/api/documents/nothing/file").status_code == 404
        plan = web.portal.call(core.documents.moves.plan, "x", [{"doc": known["scan.txt"], "name": "power"}])["plan"]
        assert web.post(f"/api/documents/plans/{plan}/carry-out").json()["failed"] == 0 and (home / "power.txt").exists()
        assert web.post(f"/api/documents/plans/{plan}/carry-out").status_code == 409


async def test_a_file_sent_from_the_phone_is_read_first_and_told(app, home, monkeypatch):
    app.config.assistant.language = "tr"
    (home / "older.txt").write_text(WASHER)
    await app.documents.look()
    (home / "scan.txt").write_text(BILL)
    await app.documents.sent_from_phone(str(home / "scan.txt"))
    told = []

    async def tell(**notice):
        told.append(notice)

    monkeypatch.setattr(app.proactivity, "tell", tell)
    await app.documents.read_next(Book(SAYS))
    assert told[0]["text"] == f"Gönderdiğin dosyayı okudum: fatura, gönderen Stadtwerke Beispielheim GmbH. Tutar: 73.50 EUR. Son gün {SOON:%d.%m.%Y}."
    await app.documents.read_next(Book(SAYS | {"task_quote": ""}))
    assert len(told) == 1  # the other one was only lying there


async def test_a_list_a_task_carried_out_is_found_and_taken_back_from_a_chat(app, home):
    (home / "a.txt").write_text(BILL)
    await app.documents.look()
    made = await tools.documents_plan.fn(app.agent.tool_context(None, "task"), title="Tidy", files=[{"doc": (await ids(app))["a.txt"], "folder": "in"}])
    await tools.documents_carry_out.fn(app.agent.tool_context(None, "task"), plan=made["plan"])
    assert (home / "in/a.txt").exists()
    [found] = (await ask(app, tools.documents_plan, earlier=True))["lists"]
    assert (found["plan"], found["state"], len(found["moves"])) == (made["plan"], "done", 1)
    await ask(app, tools.documents_carry_out, plan=found["plan"], take_back=True)
    assert (home / "a.txt").exists() and not (home / "in/a.txt").exists()

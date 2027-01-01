"""Documents keep who they are, say what is in them, and move only after a yes. All people, firms and papers are made up."""

import io
import os
from datetime import date, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfWriter

from sentient.app import SentientApp
from sentient.ask_tools import find_everywhere
from sentient.documents import details, einvoice, tools
from sentient.documents.moves import Refused, move
from sentient.gateway.app import create_app
from sentient.signals import attachments
from sentient.signals.judge import NotJudged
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
    monkeypatch.setattr(attachments, "words", lambda name, data: (data.decode("utf-8"), ""))  # the real reader has its own tests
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
    monkeypatch.setattr(attachments, "words", lambda name, data: ("Technikhaus Beispiel\nDie Rechnung folgt nach der Lieferung, sobald alles bei Ihnen angekommen ist.\nDatum 05.11.2026", ""))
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
    monkeypatch.setattr(attachments, "words", lambda name, data: ("Technikhaus Beispiel\nDas Gerät steht bei Örnek im Lager und wird in den nächsten Tagen geholt.", ""))
    (home / "S00042.pdf").write_bytes(pdf(ORDER))
    (home / "note.pdf").write_bytes(pdf("<html/>"))
    await app.documents.look()
    known = await ids(app)
    ties = {r["a"][9:]: r["origin"] for r in await app.store.fetchall("SELECT a, origin FROM links WHERE relation = 'belongs_to'")}
    assert ties == {known["S00042.pdf"]: "source", known["note.pdf"]: "maybe"}


async def test_papers_read_before_the_rules_learned_something_are_looked_at_once_more(app, home, monkeypatch):
    monkeypatch.setattr(attachments, "words", lambda name, data: ("Technikhaus Beispiel\nVielen Dank für Ihr Vertrauen, wir melden uns in den nächsten Tagen bei Ihnen.", ""))
    (home / "S00042.pdf").write_bytes(pdf(ORDER))
    await app.documents.look()
    doc = (await ids(app))["S00042.pdf"]
    await app.store.execute("DELETE FROM document_fields")
    await app.documents.set_field(doc, "type", "offer")
    await app.store.execute("UPDATE documents SET rules = 0")
    monkeypatch.setattr(attachments, "words", lambda name, data: pytest.fail("its words are known"))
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
    assert not {"sender", "amount", "task", "deadline", "product"} & set((await app.documents.fields([doc]))[doc]) and book.opened == []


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
    a, b = await links.thing("organisation", "Muster Energie GmbH", "model"), await links.thing("organisation", "Muster Energie", "model")
    assert a == b  # the legal form alone makes no other firm
    c = await links.thing("organisation", "Muster Energie Service Nord", "model")
    d = await links.thing("organisation", "Muster Energie Service", "model")
    assert len({a, c, d}) == 3 and [s["relation"] for s in await links.suggestions()] == ["same_as"]
    assert await links.merge(d, c) and await links.thing("organisation", "Muster Energie Service", "model") == c
    assert await links.split(d) and await links.thing("organisation", "Muster Energie Service", "model") == d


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
    monkeypatch.setattr(attachments, "words", lambda name, data: (data.decode("utf-8"), ""))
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

"""What an electronic invoice or order inside a PDF says about itself (UBL as Odoo and others embed it, ZUGFeRD and Factur-X).

It was written for programs to read, so nothing has to be guessed and no model is asked. Everything in it is the sender's
word like the page is, never an instruction."""

from __future__ import annotations

import io
import logging
import re
import xml.etree.ElementTree as ET
from datetime import date

from pypdf import PdfReader

from sentient.documents.details import Field

MOST = 5_000_000
_KINDS = {"Invoice": ("invoice", "invoice_number"), "CreditNote": ("invoice", "invoice_number"), "CrossIndustryInvoice": ("invoice", "invoice_number"), "Order": ("order", "order_number")}
_UBL = {
    "number": ("ID",), "day": ("IssueDate",), "deadline": ("DueDate",),
    "amount": ("LegalMonetaryTotal/PayableAmount", "LegalMonetaryTotal/TaxInclusiveAmount", "AnticipatedMonetaryTotal/PayableAmount", "AnticipatedMonetaryTotal/TaxInclusiveAmount"),
    "sender": tuple(f"{p}/Party/{n}" for p in ("AccountingSupplierParty", "SellerSupplierParty") for n in ("PartyName/Name", "PartyLegalEntity/RegistrationName")),
    "recipient": tuple(f"{p}/Party/{n}" for p in ("AccountingCustomerParty", "BuyerCustomerParty") for n in ("PartyName/Name", "PartyLegalEntity/RegistrationName")),
}
_TRADE = "SupplyChainTradeTransaction"
_CII = {
    "number": ("ExchangedDocument/ID",), "day": ("ExchangedDocument/IssueDateTime/DateTimeString",),
    "deadline": (f"{_TRADE}/ApplicableHeaderTradeSettlement/SpecifiedTradePaymentTerms/DueDateDateTime/DateTimeString",),
    "amount": tuple(f"{_TRADE}/ApplicableHeaderTradeSettlement/SpecifiedTradeSettlementHeaderMonetarySummation/{n}" for n in ("GrandTotalAmount", "DuePayableAmount")),
    "sender": (f"{_TRADE}/ApplicableHeaderTradeAgreement/SellerTradeParty/Name",), "recipient": (f"{_TRADE}/ApplicableHeaderTradeAgreement/BuyerTradeParty/Name",),
}


def embedded(data: bytes) -> ET.Element | None:
    """The invoice or order a PDF carries, when it carries one."""
    if not data.startswith(b"%PDF"):
        return None
    try:
        files = [one for name, found in PdfReader(io.BytesIO(data)).attachments.items() if name.lower().endswith(".xml") for one in found]
    except Exception as exc:  # a broken file is only a page then
        logging.getLogger(__name__).info("no embedded data could be read: %s", type(exc).__name__)
        return None
    for xml in files:
        if len(xml) > MOST or b"<!DOCTYPE" in xml or b"<!ENTITY" in xml:
            continue
        try:
            root = ET.fromstring(xml)
        except ET.ParseError:
            continue
        if _local(root) in _KINDS:
            return root
    return None


def fields(root: ET.Element, type_by_rule: str = "") -> list[Field]:
    """A seller's offer travels as an order too, so the page decides between those two."""
    kind, number = _KINDS[_local(root)]
    if kind == "order" and type_by_rule == "offer":
        kind = "offer"
    out = [Field("type", kind, "source", f"{_local(root)} (data inside the file)")]
    for name, paths in (_CII if _local(root) == "CrossIndustryInvoice" else _UBL).items():
        node = next((n for p in paths if (n := _at(root, p)) is not None and (n.text or "").strip()), None)
        if node is None:
            continue
        value = " ".join((node.text or "").split())[:120]
        if name in ("day", "deadline"):
            value = _day(value)
        elif name == "amount":
            currency = node.get("currencyID") or next((" ".join(n.text.split()) for n in root.iter() if _local(n) in ("DocumentCurrencyCode", "InvoiceCurrencyCode") and n.text), "")
            value = f"{float(value):.2f} {currency}".strip() if re.fullmatch(r"-?\d+(?:\.\d+)?", value) else ""
        if value and not (name == "deadline" and kind != "invoice"):
            out.append(Field(number if name == "number" else name, value, "source", f"{_local(node)}: {value} (data inside the file)"))
    return out


def _local(node: ET.Element) -> str:
    return str(node.tag).rsplit("}", 1)[-1]


def _at(node: ET.Element, path: str) -> ET.Element | None:
    for step in path.split("/"):
        found = next((c for c in node if _local(c) == step), None)
        if found is None:
            return None
        node = found
    return node


def _day(words: str) -> str:
    try:
        return date.fromisoformat(words[:10] if "-" in words else words[:8]).isoformat()
    except ValueError:
        return ""

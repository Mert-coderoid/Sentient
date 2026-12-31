"""What of a phone message may be kept. Decided before anything is written down.

A message that gives away a code, a password or something about a bank account or a payment is dropped whole, and so is one
that only looks like it: a lost message is a smaller harm than a kept secret. What remains still loses numbers,
addresses and the paths of links (``worklog.readers.hide``)."""

from __future__ import annotations

import re
import unicodedata

from sentient.integrations.redact import hide_secrets
from sentient.worklog import readers

MAX_CHARS = 1000

_INVISIBLE = re.compile(r"[\u00ad\u200b-\u200f\u202a-\u202e\u2060-\u2064\ufeff]")
_DATE = re.compile(r"\b\d{4}-\d\d-\d\d\b|\b\d\d?[./]\d\d?[./](?:\d{4}|\d\d)?|\b\d\d?[:.]\d\d\b(?!\d)")
_YEAR = re.compile(r"\b(?:19|20)\d\d\b")
_URL = re.compile(r"\b(?:https?://|www\.)([^\s/?#]+)[^\s]*", re.IGNORECASE)
_DOOR = re.compile(r"[?&#/=._-](?:token|code|otp|key|auth|reset|verif\w*|confirm\w*|magic|login|signin|sso|pay\w*|passw\w*|invite)\b", re.IGNORECASE)

_PASSWORD = re.compile(
    r"\b(?:şifre|sifre|parola|passwor[dt]|passwörter|kennwort|kennwörter|passphrase|passcode|zugangsdaten|api.?key|2fa)\w*|\bsecrets?\b"
    r"|\b(?:pin|puk|otp|cvv|cvc)\b|\b(?:m|sms|push|photo)?-?tan\b(?=\W*(?:nr|nummer|kod|code|lautet|ist|:|\d))",
    re.IGNORECASE,
)
_SURE_CODE = re.compile(
    r"doğrulama|dogrulama|onay kod|giriş kod|güvenlik kod|tek kullanım|aktivasyon|verif|one.?time|security code|log.?in code|sign.?in code"
    r"|bestätigung|einmal(?:code|pass|kenn|pin|ig)|sicherheitscode|anmeldecode|aktivierungs|authenti",
    re.IGNORECASE,
)
_CODE = re.compile(r"\b(?:kod|code)\w*|\w+(?:kodu|code)\b", re.IGNORECASE)
_NUMBER = re.compile(r"(?<![\d+])(?:[A-Z]{1,3}-)?\d(?:[ -]?\d){3,7}(?![\d])")
_MIXED = re.compile(r"(?<!\w)(?=\w*[^\W\d_])(?=\w*\d)[^\W_]{6,}(?!\w)")

_BANK = re.compile(
    r"\b(?:iban|havale|dekont|bakiye|lastschrift|abbuchung|girokonto|girocard|kreditkarte|bankverbindung|bankkonto|paypal|klarna)\w*"
    r"|\b(?:bic|swift|eft|ekstre(?:si|niz)?)\b|\bkonto(?:s|stand|nummer|auszug|daten|inhaber)?\b"
    r"|\bbanka\w*|\b(?:kredi|banka) kart|\bkart(?:ın|ınız)?(?:ın|la)? (?:no|numara)|\bhesap (?:no|numara|hareket)|\büberw[ei]+s\w*"
    r"|\bkartennummer\b|\b(?:credit|debit|bank) card|\bcard number|\b(?:bank )?account number|\bbank (?:account|transfer|details)|online-?banking",
    re.IGNORECASE,
)
_IBAN = re.compile(r"\b[A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){3,}", re.IGNORECASE)
_DIGITS = re.compile(r"(?<!\d)\d(?:[ -]?\d){12,18}(?!\d)")
_PAYMENT = re.compile(
    r"\b(?:ödeme|ödedi|ödeyin|ödenm|ödendi|ödeyec|borc|borç|tahsil|fatura|para (?:gönder|yatır|iste)|zahl(?:ung|en)|bezahl|gutschrift|mahnung"
    r"|rechnung|payment|paid|invoice|transfer|refund|erstattung|iade)\w*",
    re.IGNORECASE,
)
_MONEY = re.compile(r"(?:€|\$|£|₺|\b(?:eur|euro|tl|try|usd|gbp|lira|dolar|dollar)\w*)\s*\d|\d\s*(?:€|\$|£|₺|(?:eur|euro|tl|try|usd|gbp|lira|dolar|dollar)\w*\b)|\d[.,]\d\d\b",
                    re.IGNORECASE)
_BANK_NAME = re.compile(
    r"\w*bank(?:ası|asi|a)?\b|\bsparkasse|\bpaypal|\bklarna|\bvisa\b|\bmastercard|\bn26\b|\brevolut|\bwise\b|\btrade republic|\bpapara|\biyzico"
    r"|\bstripe\b|\bsumup|\bamex|\bamerican express|\bbitpanda|\bcoinbase|\bbinance|\bcomdirect|\bing\b|\bdkb\b|\bgaranti|\bakbank|\bziraat",
    re.IGNORECASE,
)


def _luhn(digits: str) -> bool:
    total = sum(d if i % 2 == 0 else (d * 2 - 9 if d > 4 else d * 2) for i, d in enumerate(int(c) for c in reversed(digits)))
    return total % 10 == 0


def plain(text: str) -> str:
    """Without signs nobody sees and with ordinary digits and letters, so a code can't hide behind them."""
    return _INVISIBLE.sub("", unicodedata.normalize("NFKC", text or ""))


def tells_password(text: str) -> bool:
    return bool(_PASSWORD.search(plain(text)))


def why_not(who: str, text: str, after_password: bool = False) -> str | None:
    """Why this message must not be kept: password | code | link | bank | payment. None: it may be.
    ``after_password``: the message before it in the same conversation was about one."""
    who, text = plain(who), plain(text)
    if _BANK_NAME.search(who):
        return "bank"
    if _PASSWORD.search(text) or readers.known_secret(text):
        return "password"
    bare = _URL.sub(" ", text)
    if any(_DOOR.search(m[0]) for m in _URL.finditer(text)):
        return "link"
    if after_password and len(bare.split()) <= 3:
        return "password"
    if hide_secrets(text) != text:
        return "code"
    if _IBAN.search(bare) or _BANK.search(bare) or any(_luhn(re.sub(r"\D", "", m[0])) for m in _DIGITS.finditer(bare)):
        return "bank"
    undated = _DATE.sub(" ", bare)
    if _PAYMENT.search(undated) and _MONEY.search(undated):
        return "payment"
    if _SURE_CODE.search(undated) and (_NUMBER.search(undated) or _MIXED.search(undated)):
        return "code"
    undated = _YEAR.sub(" ", undated)
    if _CODE.search(undated) and (_NUMBER.search(undated) or _MIXED.search(undated)):
        return "code"
    words = undated.split()
    if (len(words) == 1 and (_NUMBER.fullmatch(words[0]) or _MIXED.fullmatch(words[0]))) or re.fullmatch(r"\s*\d{3}[ -]\d{3,4}\s*", undated):
        return "code"  # nothing but a number or a mix of letters and digits
    if readers.looks_random(bare):
        return "password"
    return None


def keep(text: str) -> str:
    """The words to write down: links by their site only, no contact details, shortened."""
    return readers.clean(_URL.sub(lambda m: f"[{m[1].lower()}]", plain(text)), MAX_CHARS)

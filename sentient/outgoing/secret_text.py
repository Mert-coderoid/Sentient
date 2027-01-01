"""Takes passwords, keys, tokens, codes and bank numbers out of a text and leaves everything else: names, addresses, dates
and what the text is about stay, because without them nobody can work with it.

Three kinds of evidence, all in code: values from the user's own secret files; the shape of a key (gitleaks' rules for
known services, sign-in headers, cookies, private keys, random-looking strings); and a word such as "password", "şifre"
or "Bestätigungscode" next to a value. What has none of these can't be recognised: a password made of ordinary words
without such a word near it, or one split over two messages."""

from __future__ import annotations

import math
import re
import tomllib
from collections import Counter
from collections.abc import Callable
from functools import lru_cache
from pathlib import Path

from sentient.integrations.redact import (
    CODE_PLACEHOLDER,
    LINK_PLACEHOLDER,
    _carries_secret,
    hide_secrets,
)
from sentient.tools import sensitive
from sentient.worklog import readers

HIDDEN = "[hidden]"

_WORD = (r"(?:passwor[dt]|passwörter|passphrase|passcode|kennwort|kennwörter|parola|şifre|sifre|zugangscode|login-?daten|zugangsdaten"
         r"|geheimnis|pwd)(?![a-zäöüßçğış]*(?:manager|verwaltung|yönetici))[a-zäöüßçğış]{0,12}")
_TYPES = r"(?:str|string|none|null|nil|true|false|bool|int|bytes|any|optional|required|\*+|\.{2,}|…|\[hidden\])"
_VALUE = r"(?:\"[^\"\n]+\"|'[^'\n]+'|`[^`\n]+`|[^\s\"'`]+)"
# a value with a digit or a sign in it, as no ordinary word of a sentence has
_ODD = r"(?=[^\s]*[\d!#$%&*+=@^~?_])[^\s\"'`,;()]{5,}"
_NUMBER = r"(?<![\d.,:/-])(?:\d{3}[ -]\d{3}|\d{4,8})(?![\d%€$]|[.,:/-]\d)"
_CODE_WORD = (
    r"(?:doğrulama|onay|güvenlik|giriş|aktivasyon|kurtarma|erişim)\s+(?:kodu|şifresi)\w*|tek kullanımlık\s+(?:şifre|kod|parola)\w*|(?:sms|otp)\s+(?:kodu|şifresi)\w*"
    r"|(?:bestätigungs|sicherheits|verifizierungs|verifikations|anmelde|zugangs|freischalt|aktivierungs|prüf|login-|sms-)codes?|einmal(?:code|passwort|kennwort|pin)\w*"
    r"|verification code|security code|one[- ]time (?:code|password|pin)|login code|sign-?in code|recovery code|2fa[- ]code|\b(?:otp|m?tan|puk|pin)(?:[- ]?(?:code|kodu|nummer|numarası|no))?"
)
_KEY_NAME = r"[\w.-]*(?:passw(?:or)?d?|pwd|passphrase|token|secret|api[_-]?key|access[_-]?key|private[_-]?key|credentials?|session[_-]?id)[\w-]*"


def _keep_word(m: re.Match) -> str:
    return f"{m['word']}{HIDDEN}"


def _named(m: re.Match) -> str:
    """NAME = value as settings, code and logs write it. Names of types, calls and plain counts are no secrets."""
    value = m["value"].strip("\"'`")
    if len(value) < 6 or re.fullmatch(r"[\d.,]+", value) or re.match(r"[A-Za-z_][\w.]*[([{]|\$\{?\w|<", value):
        return m[0]
    if not (re.search(r"\d", value) and re.search(r"[^\W\d]", value)) and not (m["value"][:1] in "\"'" and len(value) >= 8 and " " not in value):
        return m[0]
    return f"{m['word']}{HIDDEN}"


_SHAPES: list[tuple[re.Pattern, str | Callable[[re.Match], str]]] = [
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY(?: BLOCK)?-----[\s\S]*?(?:-----END [A-Z ]*PRIVATE KEY(?: BLOCK)?-----|\Z)"), HIDDEN),
    (re.compile(r"(?P<word>\b(?:proxy-)?authorization[\"']?\s*[:=]\s*[\"']?)(?:(?:bearer|basic|token|digest|apikey)\s+)?[^\s\"',}]{6,}", re.IGNORECASE), _keep_word),
    (re.compile(r"(?P<word>\b(?:bearer|basic)\s+)(?=[\w.~+/=-]*[\dA-Z=])[\w.~+/=-]{16,}", re.IGNORECASE), _keep_word),
    (re.compile(r"(?P<word>\b(?:set-)?cookie[\"']?\s*[:=]\s*[\"']?)[^\s=;\"']+=[^\n\"']+", re.IGNORECASE), _keep_word),
    (re.compile(r"\b(?:(?:sk|ghp|gho|ghs|github_pat|xox[a-z]|glpat)[-_]|AKIA)[\w-]{12,}"), HIDDEN),
    (re.compile(r"\beyJ[\w-]{8,}\.[\w-]{8,}(?:\.[\w-]*)?"), HIDDEN),
    (re.compile(r"(?P<word>\b[a-z][\w+.-]*://[^\s/@:]*:)[^\s/@]+(?=@)", re.IGNORECASE), _keep_word),
    (re.compile(r"(?P<word>\bsshpass\s+-p\s*|\s--?(?:password|passwd|token|api-key)[= ])(?!-)" + _VALUE, re.IGNORECASE), _keep_word),
    (re.compile(rf"(?P<word>\b{_WORD}(?:[ \t]+[^\W\d]+){{0,3}}[ \t]*(?:[:=]|->|→)[ \t]*\n?[ \t]*)(?!{_TYPES}(?![\w])|\$[({{]|[^\W\d]+[^\S\n]+[^\W\d]+[^\S\n]+[^\W\d]+){_VALUE}(?:[ \t]*/[ \t]*{_VALUE})?", re.IGNORECASE), _keep_word),
    (re.compile(rf"(?P<word>\b{_WORD}[ \t]+(?:(?:lautet|ist|is|was|olarak|şu|şöyle|now|jetzt|nun|artık)[ \t]+){{0,2}}[\"'`(]?){_ODD}", re.IGNORECASE), _keep_word),
    (re.compile(rf"(?P<word>\b{_KEY_NAME}[\"']?[^\S\n]*[:=][^\S\n]*)(?P<value>{_VALUE})", re.IGNORECASE), _named),
    (re.compile(rf"(?P<word>(?<!\w)(?:{_CODE_WORD})\b(?:[^\d\n]{{0,40}}|[^\d\n]{{0,40}}\n\s*))(?:{_NUMBER})", re.IGNORECASE), lambda m: f"{m['word']}{CODE_PLACEHOLDER}"),
    (re.compile(rf"(?:{_NUMBER})(?P<word>[^\d\n.]{{0,30}}(?<!\w)(?:{_CODE_WORD})\b)", re.IGNORECASE), lambda m: f"{CODE_PLACEHOLDER}{m['word']}"),
]
_URL = re.compile(r"https?://[^\s<>\"'\])}]+", re.IGNORECASE)
_SIGN_IN = re.compile(
    r"passwort|kennwort|anmelde|einloggen|bestätig|freischalt|aktivier|şifre|parola|giriş yap|oturum aç|doğrula|onayla|etkinleştir|sıfırla", re.IGNORECASE)


def mask(text: str, *, random: bool = True) -> str:
    """``text`` without secrets. ``random=False`` leaves random-looking strings, for a value its name calls an id."""
    if not text or not isinstance(text, str):
        return text
    for value in readers._known:
        text = text.replace(value, HIDDEN)
    for pattern, put in _SHAPES:
        text = pattern.sub(put, text)
    text = _links(hide_secrets(text))
    low = text.lower()
    for rule in _rules():
        if any(k in low for k in rule.keywords):
            text = rule.sub(text)
    if random:
        text = readers._RANDOM.sub(HIDDEN, text)
    return _bank(text)


def _links(text: str) -> str:
    """Sign-in links in German and Turkish mails; the English ones are found by ``hide_secrets``."""
    def put(m: re.Match) -> str:
        return LINK_PLACEHOLDER if _SIGN_IN.search(text[max(0, m.start() - 160):m.start()]) and _carries_secret(m[0].rstrip(".,;:!?")) else m[0]

    return _URL.sub(put, text)


def _bank(text: str) -> str:
    plain = sensitive._plain(text)
    out, at = [], 0
    for start, end, kind, unsure in sorted(sensitive._spans(plain)):
        if start < at or kind not in (sensitive.CARD, sensitive.IBAN) or unsure:
            continue
        out += [plain[at:start], sensitive._finding(plain, (start, end, kind, unsure)).masked]
        at = end
    return "".join(out) + plain[at:] if out else text


# ---------------------------------------------------------------------------- keys of known services
class _Rule:
    def __init__(self, entry: dict):
        self.regex = re.compile(python_regex(entry["regex"]))
        self.keywords = [k.lower() for k in entry["keywords"]] or [""]
        self.entropy, self.group = entry.get("entropy", 0), entry.get("secretGroup", 0)

    def sub(self, text: str) -> str:
        def put(m: re.Match) -> str:
            group = self.group or next((n for n, g in enumerate(m.groups(), 1) if g), 0)
            secret = m[group]
            if self.entropy and _entropy(secret) <= self.entropy:
                return m[0]
            start = m.start(group) - m.start()
            return f"{m[0][:start]}{HIDDEN}{m[0][start + len(secret):]}"

        return self.regex.sub(put, text)


@lru_cache(maxsize=1)
def _rules() -> list[_Rule]:
    return [_Rule(r) for r in tomllib.loads(Path(__file__).with_name("gitleaks.toml").read_text(encoding="utf-8"))["rules"]]


def _entropy(text: str) -> float:
    return -sum(n / len(text) * math.log2(n / len(text)) for n in Counter(text).values())


def python_regex(pattern: str) -> str:
    """A Go pattern for Python. Go lets ``(?i)`` stand anywhere and holds to the end of its group; Python wants a group of its own."""
    pattern = pattern.replace(r"\z", r"\Z").replace("[:alnum:]", "A-Za-z0-9")
    out: list[str] = []
    opened = [""]  # the flag groups to close, one entry for each open group
    i, in_class = 0, False
    while i < len(pattern):
        c = pattern[i]
        if c == "\\":
            out.append(pattern[i:i + 2])
            i += 2
            continue
        if in_class:
            in_class = c != "]"
            out.append(r"\[" if c == "[" else c)
        elif c == "[":
            in_class = True
            out.append(c)
        elif flag := re.match(r"\(\?(-?[a-z]+)\)", pattern[i:]):
            out.append((")" if opened[-1] else "") + f"(?{flag[1]}:")
            opened[-1] = flag[1]
            i += len(flag[0])
            continue
        elif c == "(":
            opened.append("")
            out.append(c)
        elif c == ")":
            out.append(")" * (2 if opened.pop() else 1))
        elif c == "|" and opened[-1]:
            out.append(f")|(?{opened[-1]}:")
        else:
            out.append(c)
        i += 1
    return "".join(out) + (")" if opened[-1] else "")

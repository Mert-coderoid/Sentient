"""What one mail says, without what comes along with it: the mails it quotes, the signature, legal notices and layout.

The words between the greeting and the goodbye are the mail, so nothing here removes them. When a rule would leave
nothing, the text stays as it came. Patterns for English, German and Turkish mail programs."""

from __future__ import annotations

import html
import re
from difflib import SequenceMatcher

_BREAK = re.compile(r"<(?:br|/p|/div|/tr|/li|/h\d|/table|/blockquote|hr)\b[^>]*>", re.IGNORECASE)
_QUOTE_START = re.compile(r"<(?:blockquote\b|div[^>]+(?:gmail_quote|yahoo_quoted|divRplyFwdMsg|appendonsend))[^>]*>", re.IGNORECASE)
_NOT_TEXT = re.compile(r"<(style|script|head|title)\b.*?</\1>|<!--.*?-->|<[^>]+>", re.IGNORECASE | re.DOTALL)

_QUOTED = re.compile(r"\s*>")
_MARK = r"[>*_ \t]*"
# "On ... wrote:", which mail programs break into two lines when it is long
_WROTE = re.compile(
    rf"(?:{_MARK}(?:on|am)\b.{{5,200}}\b(?:wrote|schrieb)\b.{{0,120}}:|.{{0,200}}\b(?:şunu yazdı|şunları yazdı|tarihinde .{{0,120}}yazdı|yazmış)\b.{{0,40}}:)\s*",
    re.IGNORECASE)
_DIVIDER = re.compile(
    r"\s*-{2,}\s*(?:original|ursprüngliche|weitergeleitete|forwarded|özgün|orijinal|asıl|iletilen|yönlendirilen)\b.*", re.IGNORECASE)
_HEADER = re.compile(
    rf"{_MARK}(?P<name>from|von|kimden|gönderen|sent|gesendet|date|datum|gönderildi|gönderme tarihi|tarih|to|an|kime|alıcı|cc|bilgi|subject|betreff|konu){_MARK}:{_MARK}\S",
    re.IGNORECASE)
_SENDER = {"from", "von", "kimden", "gönderen"}
_FORWARD = re.compile(r"\s*(?:(?:re|aw|ynt|yan)\s*:\s*)*(?:fwd?|wg|ilt|İLT)\s*:", re.IGNORECASE)

_DASHES = re.compile(r"\s*(?:--|__)\s*")
_GOODBYE = re.compile(
    r"\W*(?:(?:mit\s+)?(?:freundlichen?|besten?|lieben?|vielen?|herzlichen?|schönen?|sonnigen?)\s+gr(?:ü|ue)(?:ß|ss)(?:en?)?|gr(?:u|ü)(?:ß|ss)e?|mfg|vg|lg"
    r"|(?:best|kind|warm|many)\s+regards|regards|best wishes|all the best|sincerely(?: yours)?|yours (?:sincerely|faithfully)|cheers|br"
    r"|(?:en içten |içten )?saygılar(?:ımla|ımızla)?|(?:en iyi |iyi )dilekler(?:imle|imizle)|iyi çalışmalar(?: dilerim)?|sevgiler(?:le|imle)?|kolay gelsin)"
    r"(?:\s*(?:aus|from|ve|und|and|/|\|)\s.{0,40})?[\s,.!\u2013-]*", re.IGNORECASE)
_MORE = re.compile(r"\s*(?:p\.?\s?s\.?|n\.?b\.?|not|nachtrag)\s*[:.]\s*\S", re.IGNORECASE)
_SENT_FROM = re.compile(r"\s*(?:sent from my|get outlook for|von meinem .{2,30}gesendet|gesendet von|.{2,30}(?:umdan|ımdan|imden|ümden) gönderildi)\b.*", re.IGNORECASE)
_PICTURE = re.compile(r"\[(?:cid|image|bild|resim|logo)\b[^\]\n]*\]|<(?:cid|https?|mailto):[^>\n]*>", re.IGNORECASE)
NAME_LINES, NAME_CHARS = 1, 60
SAME_MAIL = 0.5            # so much of an earlier mail must stand in the quote before what differs counts as an answer
SAME_START = 5             # words in a row: above the first of them stand only the quoted mail's sender and day
SAME_END = 3               # words in a row: a greeting and a name are the last of a quoted mail
COMPARED_WORDS = 4000
CONTEXT_CHARS, ANSWERS_CHARS = 200, 3000


def from_html(page: str, *, quoted: bool = False) -> str:
    """The words of an HTML mail, line by line as they are shown, up to the mail it quotes, or with ``quoted`` all of them."""
    if not quoted and (quote := _QUOTE_START.search(page)) and re.search(r"\w", html.unescape(_NOT_TEXT.sub(" ", page[:quote.start()]))):
        page = page[:quote.start()]
    page = _NOT_TEXT.sub(" ", _BREAK.sub("\n", re.sub(r"\s+", " ", page)))
    return "\n".join(" ".join(line.split()) for line in html.unescape(page).splitlines())


def _lines(text: str) -> list[str]:
    return _PICTURE.sub("", text.replace("\r\n", "\n").replace("\u200b", "").replace("\ufeff", "")).split("\n")


def new_words(text: str, subject: str = "") -> str:
    """What the sender wrote in this mail. A mail passed on without a word of their own keeps what was passed on."""
    lines = _lines(text)
    own, _ = _unquoted(lines)
    if _FORWARD.match(subject) and len(" ".join(_unsigned(own)).split()) < len(" ".join(lines).split()):
        own = [line.lstrip("> ") for line in lines]  # the mail it passes on is what it is about
    kept = "\n".join(_unsigned(own)).strip() or "\n".join(own).strip() or text.strip()
    return re.sub(r"\n\s*\n\s*\n+", "\n\n", kept)


def answers_within(text: str, earlier: list[str]) -> str:
    """What the sender wrote between the lines of the mail they answer, each after the words it follows. Many people
    answer that way, and nothing marks it: it is what the quoted mail says and the ``earlier`` ones don't."""
    lines = _lines(text)
    quoted = lines[_unquoted(lines)[1]:]
    words = [(w, n) for n, line in enumerate(quoted) for w in re.findall(r"\w+", line.lower())][:COMPARED_WORDS]
    best: tuple[int, list, int] = (0, [], 0)
    for other in earlier if words else []:
        known = re.findall(r"\w+", "\n".join(_lines(other)).lower())[:COMPARED_WORDS]
        blocks = [b for b in SequenceMatcher(None, known, [w for w, _ in words], autojunk=False).get_matching_blocks() if b.size]
        best = max(best, (sum(b.size for b in blocks), blocks, min(len(known), len(words))), key=lambda found: found[0])
    same, blocks, whole = best
    long = [b for b in blocks if b.size >= SAME_START]
    if same < SAME_MAIL * whole or not long:
        return ""  # it quotes a mail that isn't here: what is new in it can't be told
    old = {i for b in blocks for i in range(b.b, b.b + b.size)}
    end = max(b.b + b.size for b in blocks if b.size >= SAME_END)
    new = {words[i][1] for i in range(long[0].b, end) if i not in old}
    last = words[min(end, len(words) - 1)][1]
    new |= {n for i, (_, n) in enumerate(words) if i not in old and n == last}  # written behind the last words
    out: list[str] = []
    for n in sorted(new):
        line = quoted[n].strip()
        if _HEADER.match(line) or _DIVIDER.fullmatch(line) or _WROTE.fullmatch(line) or not re.search(r"[^\W\d_]", line):
            continue
        before = next((quoted[i].strip() for i in range(n - 1, -1, -1) if re.search(r"\w", quoted[i])), "")
        alone = not any(i in old for i, (_, at) in enumerate(words) if at == n)
        if alone and before and n - 1 not in new:
            out.append(f"> {before[-CONTEXT_CHARS:]}")
        out.append(line)
    return "\n".join(out)[:ANSWERS_CHARS]


def _unquoted(lines: list[str]) -> tuple[list[str], int]:
    """``(the lines that are no quote, where the quoted mail begins)``."""
    out: list[str] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        pair = f"{line} {lines[i + 1].strip()}" if i + 1 < len(lines) else line
        ends = 1 if _WROTE.fullmatch(line) else 2 if line.strip() and _WROTE.fullmatch(pair) else 0
        if ends:
            after = next((other for other in lines[i + ends:] if other.strip()), "")
            if not _QUOTED.match(after):
                break  # nothing marks where the quoted mail ends, so it goes on to the end
            i += ends
            continue
        if _DIVIDER.fullmatch(line) or _headers_start(lines, i):
            break
        if not _QUOTED.match(line):
            out.append(line)
        i += 1
    return out, i


def _headers_start(lines: list[str], i: int) -> bool:
    """A sender line with two more header lines right below: one alone ("Von: Montag bis Freitag") is ordinary text."""
    first = _HEADER.match(lines[i])
    if not first or first["name"].lower() not in _SENDER:
        return False
    return sum(bool(_HEADER.match(line)) for line in [x for x in lines[i + 1:i + 8] if x.strip()][:4]) >= 2


def _unsigned(lines: list[str]) -> list[str]:
    for i, line in enumerate(lines):
        before = any(re.search(r"\w", x) for x in lines[:i])
        if _SENT_FROM.fullmatch(line):
            return lines[:i]
        if not before or not (_DASHES.fullmatch(line) or _GOODBYE.fullmatch(line)):
            continue
        rest = lines[i + 1:]
        names = []
        if _GOODBYE.fullmatch(line):
            names = [x for x in rest if x.strip()][:NAME_LINES]
            names = [x for x in names if len(x) <= NAME_CHARS and not re.search(r"[\d@|]|https?:|www\.", x)]
        more = next((n for n, x in enumerate(rest) if _MORE.match(x)), None)
        return [*lines[:i], *([line] if _GOODBYE.fullmatch(line) else []), *names, *(rest[more:] if more is not None else [])]
    return lines

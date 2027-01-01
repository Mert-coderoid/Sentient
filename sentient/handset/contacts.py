"""Names for phone numbers, from the contact cards KDE Connect keeps on this computer."""

from __future__ import annotations

import quopri
import re
from pathlib import Path

CARDS = Path("~/.local/share/kpeoplevcard")
ENDS = 9  # one source writes +49 170, the next 0170


def digits(number: str) -> str:
    return re.sub(r"\D", "", number)


def bare(label: str) -> str:
    """The name on the card, as a notification shows it: without the number that keeps two cards apart."""
    return re.sub(r" \(\d{4}\)$", "", label)


def names(device: str = "", folder: Path = CARDS) -> dict[str, str]:
    """End of the number -> name. A name two cards share gets its number, so that two people never become one."""
    found: dict[str, str] = {}
    cards: dict[str, set[Path]] = {}
    for card in sorted(folder.expanduser().glob(f"*{device}*/*.vcf")):
        name, numbers = "", []
        for line in re.sub(r"=\r?\n", "", card.read_text(encoding="utf-8", errors="replace")).splitlines():
            head, _, value = line.partition(":")
            if head.split(";")[0] == "FN" and not name:
                name = (quopri.decodestring(value.encode()).decode("utf-8", "replace") if "QUOTED-PRINTABLE" in head.upper() else value).strip()
            elif head.split(";")[0] == "TEL" and len(digits(value)) >= 5:
                numbers.append(digits(value))
        if name:
            cards.setdefault(name.casefold(), set()).add(card)
            found |= dict.fromkeys((n[-ENDS:] for n in numbers), name)
    return {end: f"{name} ({end[-4:]})" if len(cards[name.casefold()]) > 1 else name for end, name in found.items()}

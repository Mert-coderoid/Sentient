"""What a signal says, in the user's language. Rules write these, no model does."""

from __future__ import annotations

from datetime import date
from typing import Any

# Fields hold names, numbers and days. ``line`` and ``subject`` hold text and are allowed only after ``judge`` rewrote or
# translated it, or in what only a model reads (see ``Signal.text``).
_EN = {
    "waiting_on_you": "{person} wrote {days} days ago",
    "waiting_on_them": "{person} hasn't answered your question for {days} days",
    "due_note": "{day}, {project}: {line}",
    "due_task": "Due {day}, {project}: {line}",
    "agent_waiting": "Claude has been waiting {hours} hours for an answer in {project}: {line}",
    "unfinished": "{project} has {count} changed files that were never committed, untouched for {days} days. Commit them or throw them away",
    "review": "Your review is wanted in {project}: {line}",
    "assigned": "Assigned to you in {project}: {line}",
    "seen_before": "About the page you are reading: you have a note on it in {project} ({day}): {line}",
    "tell_waiting_on_you": "{person}: {action}",
    "tell_waiting_on_them": "{person} hasn't answered you for {days} days. Send a reminder if you still need it. Subject: {subject}",
    "tell_due": "{project}: {action}",
    "tell_agent_waiting": "{project}, Claude is waiting for you: {action}",
    "tell_review": "{project}: your review is wanted. Subject: {subject}",
    "tell_assigned": "{project}: this is assigned to you: {subject}",
    "deadline": "By {day}.",
    "also": "In the same project: {line}",
    "why": "{summary} Source: {source}. A model on this computer judged it; nothing left the computer.",
    "title": "Suggestion",
}
_TR = {
    "waiting_on_you": "{person} {days} gün önce yazdı",
    "waiting_on_them": "{person} {days} gündür soruna cevap vermedi",
    "due_note": "{day}, {project}: {line}",
    "due_task": "Son gün {day}, {project}: {line}",
    "agent_waiting": "Claude {project} projesinde {hours} saattir cevap bekliyor: {line}",
    "unfinished": "{project} projesinde {count} dosyadaki değişiklik {days} gündür kaydedilmeden duruyor. Commit et ya da vazgeç",
    "review": "{project} deposunda senden inceleme bekleniyor: {line}",
    "assigned": "{project} deposunda sana atanmış: {line}",
    "seen_before": "Şu an okuduğun sayfanın konusunda {project} projesinde notun var ({day}): {line}",
    "tell_waiting_on_you": "{person}: {action}",
    "tell_waiting_on_them": "{person} {days} gündür sana cevap vermedi. Hâlâ gerekiyorsa hatırlat. Konu: {subject}",
    "tell_due": "{project}: {action}",
    "tell_agent_waiting": "{project} projesinde Claude seni bekliyor: {action}",
    "tell_review": "{project}: senden inceleme bekleniyor. Konu: {subject}",
    "tell_assigned": "{project}: bu iş sana atanmış: {subject}",
    "deadline": "Son gün {day}.",
    "also": "Aynı projede: {line}",
    "why": "{summary} Kaynak: {source}. Bu bilgisayardaki model değerlendirdi, dışarıya bir şey gönderilmedi.",
    "title": "Öneri",
}
_DAYS = ("Pazartesi", "Salı", "Çarşamba", "Perşembe", "Cuma", "Cumartesi", "Pazar")
_MONTHS = ("Ocak", "Şubat", "Mart", "Nisan", "Mayıs", "Haziran", "Temmuz", "Ağustos", "Eylül", "Ekim", "Kasım", "Aralık")
_SOURCES = {"mail": "posta", "journal": "proje günlüğü", "odoo": "Odoo görevleri", "claude_code": "Claude Code",
            "git": "Git", "github": "GitHub", "browser": "tarayıcı"}


def say(language: str, kind: str, **fields: Any) -> str:
    turkish = (language or "").lower().startswith("tr")
    for name, value in fields.items():
        if isinstance(value, date):  # always the date: "tomorrow" is wrong once it is read tomorrow
            fields[name] = (f"{value.day} {_MONTHS[value.month - 1]} {_DAYS[value.weekday()]}" if turkish
                            else f"{value:%A} {value.day} {value:%B}")
    if turkish and "source" in fields:
        fields["source"] = _SOURCES.get(fields["source"], fields["source"])
    return (_TR if turkish else _EN)[kind].format(**fields)


def language_name(code: str) -> str:
    """The language's English name, as models know it."""
    return {"tr": "Turkish", "de": "German", "fr": "French", "es": "Spanish"}.get((code or "").lower()[:2], "English")

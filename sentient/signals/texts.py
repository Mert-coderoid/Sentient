"""What a signal says, in the user's language. Rules write these, no model does."""

from __future__ import annotations

from datetime import date
from typing import Any

_EN = {
    "waiting_on_you": "{person} has been waiting {days} days for your answer: {subject}",
    "waiting_on_them": "{person} hasn't answered your question for {days} days: {subject}",
    "due_mail": "{day}, from {person}'s email \"{subject}\": {line}",
    "due_note": "{day}, {project}: {line}",
    "due_task": "Due {day}, {project}: {line}",
    "agent_waiting": "Claude has been waiting {hours} hours for your answer in {project}: {line}",
    "unfinished": "{project} has {count} changed files that were never committed, untouched for {days} days",
    "review": "Your review is wanted in {project}: {line}",
    "assigned": "Assigned to you in {project}: {line}",
    "seen_before": "About \"{page}\", which you are reading: you have a note on it in {project} ({day}): {line}",
    "also": "In the same project: {line}",
    "why": "Noticed by a rule on this computer in: {source}. No model saw it.",
}
_TR = {
    "waiting_on_you": "{person} {days} gündür cevabını bekliyor: {subject}",
    "waiting_on_them": "{person} {days} gündür soruna cevap vermedi: {subject}",
    "due_mail": "{day}, {person} kişisinin „{subject}“ maili: {line}",
    "due_note": "{day}, {project}: {line}",
    "due_task": "Son gün {day}, {project}: {line}",
    "agent_waiting": "Claude {project} projesinde {hours} saattir cevabını bekliyor: {line}",
    "unfinished": "{project} projesinde {count} dosyadaki değişiklik {days} gündür commit edilmeden duruyor",
    "review": "{project} deposunda senden inceleme bekleniyor: {line}",
    "assigned": "{project} deposunda sana atanmış: {line}",
    "seen_before": "Şu an okuduğun „{page}“ hakkında {project} projesinde notun var ({day}): {line}",
    "also": "Aynı projede: {line}",
    "why": "Bu bilgisayardaki bir kural fark etti. Kaynak: {source}. Hiçbir modele gönderilmedi.",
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

"""What a signal says, in the user's language. Rules write these, no model does."""

from __future__ import annotations

from datetime import date
from typing import Any

# Fields hold names, numbers and days. ``line`` is text a source gives as it stands. ``task`` is other people's matter and
# comes only rewritten and translated. ``tell_*`` is about a person, ``note_*`` about the user's own notes.
_EN = {
    "due_task": "Due {day}, {project}: {line}",
    "open_task": "Open task in {project} since {since}: {line}",
    "unfinished": "{project} has {count} changed files that were never committed, untouched for {days} days. Commit them or throw them away",
    "review": "Your review is wanted in {project}: {line}",
    "assigned": "Assigned to you in {project}: {line}",
    "seen_before": "About the page you are reading: you have a note on it in {project} ({day}): {line}",
    "tell_waiting_on_you": "{person} is waiting for you: {task}.",
    "tell_promised": "You promised {person} this and I see no sign that it is done: {task}.",
    "tell_waiting_on_them": "{person} hasn't answered you for {days} days. Send a reminder if you still need it: {task}.",
    "tell_promised_to_you": "{person} promised you this and it hasn't come yet: {task}. You may want to ask.",
    "tell_agent_waiting": "{project}, Claude is waiting for your answer: {task}.",
    "tell_open_task": "This task in {project} is still open: {task}.",
    "tell_due_task": "This task in {project} is due: {task}.",
    "tell_seen_before": "You have a note in {project} on what you are reading: {task}.",
    "tell_review": "{project}: your review is wanted. Subject: {task}.",
    "tell_assigned": "{project}: this is assigned to you: {task}.",
    "note_promised": "{project}: you noted a promise that is still open: {task}.",
    "note_waiting_on_them": "{project}: you are still waiting for this. Ask if you still need it: {task}.",
    "note_todo": "{project}: this is still to be done: {task}.",
    "note_research": "{project}: you were still looking into this: {task}.",
    "note_conflict": "Two of your notes contradict each other: {task}.",
    "deadline": "The day is {day}.",
    "step": "On record so far: {stage} ({source}). Nothing shows that it is finished.",
    "why": "Said on {day}. Source: {source}. A model on this computer read it; nothing left the computer.",
    "a_letter": "the mail between you and {person} of {day}",
    "a_record": "{source}, {day}: {line}",
    "linked": "I took these two for one matter: \"{task}\" and {event}. Is that right?",
    "not_linked": "I took these two for different matters: \"{task}\" and {event}. Do they belong together?",
    "closed_by_link": "I marked \"{task}\" as done because of this: {event}. Is that right?",
    "why_closing": "Your answer shows how often I close things wrongly. If this isn't done, it is opened again.",
    "wants_yes": "I need your yes before I go on. Tap to see what for. Without an answer within {minutes} minutes I won't do it.",
    "reminds_of": "Reminder: {what}",
    "time_is_up": "The time you set is up.",
    "task_plan": "The plan for \"{task}\" is ready and needs your yes.",
    "task_question": "\"{task}\" needs an answer from you to go on.",
    "task_done": "\"{task}\" has finished. Tap to see the result.",
    "task_failed": "\"{task}\" didn't work. Tap to see why.",
    "reply_ready": "Your answer is ready.",
    "code_copied": "Your sign-in code is on this phone's clipboard. Paste it on the sign-in page within 10 minutes. If you didn't ask for it, ignore it.",
    "code_is": "Your sign-in code: {code}. It works for 10 minutes, once. If you didn't ask for it, ignore it.",
    "phone_connected": "A browser was just connected to me. If that wasn't you, remove the device in Tailscale and run \"sentient phone --forget\".",
    "said_right": "Noted: rightly closed.",
    "said_wrong": "Noted: that was wrong. It is open again.",
    "why_link": "Your answer shows how often I connect things correctly. A wrong connection is undone.",
    "said_done": "Marked as done: {line}",
    "said_dropped": "Marked as no longer needed: {line}",
    "said_open": "Open again: {line}",
    "said_postponed": "I will come back to this on {day}: {line}",
    "said_same": "Noted: the two belong together.",
    "said_apart": "Noted: these are two matters.",
    "said_undone": "Noted: these are two matters. The connection is undone.",
    "title": "Suggestion",
    "kept_agreed": "Agreed to: {words}",
    "kept_declined": "Turned down: {words}",
    "kept_rejected": "Turned down: {words}",
    "kept_problem": "Problem: {words}",
    "kept_need": "Will need: {words}",
    "kept_solution": "Solution that worked: {words}",
    "prepare": "{at} {title}. What is open with {project}:",
    "work_begins": "You are working on {project}.",
    "why_work": "You wrote to a coding assistant in this project today, and these are open there. Nothing left this computer.",
    "prepare_mine": "They expect from you: {lines}.",
    "prepare_theirs": "You wait for: {lines}.",
    "prepare_decided": "Decided: {lines}.",
    "prepare_more": "and {count} more",
    "prepare_counts": "{mine} matters are waiting for you, {theirs} for them.",
    "prepare_all": "All of it: sentient prep {project}",
    "why_prepare": "The meeting stands in your calendar. The summary was made on this computer from what is open; nothing left it.",
    "busy": "busy",
}
_TR = {
    "due_task": "Son gün {day}, {project}: {line}",
    "open_task": "{project} projesinde {since} tarihinden beri açık görev: {line}",
    "unfinished": "{project} projesinde {count} dosyadaki değişiklik {days} gündür kaydedilmeden duruyor. Commit et ya da vazgeç",
    "review": "{project} deposunda senden inceleme bekleniyor: {line}",
    "assigned": "{project} deposunda sana atanmış: {line}",
    "seen_before": "Şu an okuduğun sayfanın konusunda {project} projesinde notun var ({day}): {line}",
    "tell_waiting_on_you": "{person} senden bunu bekliyor: {task}.",
    "tell_promised": "{person} ile yazışmanda bunun için söz verdin, yapıldığına dair bir kayıt görmüyorum: {task}.",
    "tell_waiting_on_them": "{person} {days} gündür sana cevap vermedi. Hâlâ gerekiyorsa hatırlat. Beklediğin şey: {task}.",
    "tell_promised_to_you": "{person} sana bunun için söz verdi ama henüz gelmedi: {task}. Sormak isteyebilirsin.",
    "tell_agent_waiting": "{project} projesinde Claude senden cevap bekliyor: {task}.",
    "tell_open_task": "{project} projesindeki bu görev hâlâ açık: {task}.",
    "tell_due_task": "{project} projesindeki bu görevin günü geldi: {task}.",
    "tell_seen_before": "Şu an okuduğun konuda {project} projesinde bir notun var: {task}.",
    "tell_review": "{project}: senden inceleme bekleniyor. Konu: {task}.",
    "tell_assigned": "{project}: bu iş sana atanmış: {task}.",
    "note_promised": "{project}: not ettiğin bir söz hâlâ açık: {task}.",
    "note_waiting_on_them": "{project}: bunu hâlâ bekliyorsun, gerekiyorsa sor: {task}.",
    "note_todo": "{project}: bu iş hâlâ yapılacaklarda: {task}.",
    "note_research": "{project}: bunu hâlâ araştırıyordun: {task}.",
    "note_conflict": "İki notun birbiriyle çelişiyor: {task}.",
    "deadline": "Tarihi {day}.",
    "step": "Şimdiye kadar görünen: {stage} ({source}). Bittiğini gösteren bir kayıt yok.",
    "why": "{day} günü söylendi. Kaynak: {source}. Bu bilgisayardaki model okudu, dışarıya bir şey gönderilmedi.",
    "a_letter": "{person} ile yazışmandaki {day} tarihli posta",
    "a_record": "{source}, {day}: {line}",
    "linked": "Şu ikisini aynı iş saydım: „{task}“ ve {event}. Doğru mu?",
    "not_linked": "Şu ikisini ayrı iş saydım: „{task}“ ve {event}. Aynı iş mi?",
    "closed_by_link": "„{task}“ işini şuna bakarak tamamlandı saydım: {event}. Doğru mu?",
    "why_closing": "Cevabın, işleri ne sıklıkta yanlış kapattığımı gösterir. İş bitmediyse yeniden açılır.",
    "wants_yes": "Devam etmek için onayın gerekiyor. Neyi onaylayacağını görmek için dokun. {minutes} dakika içinde cevap vermezsen yapmam.",
    "reminds_of": "Hatırlatma: {what}",
    "time_is_up": "Ayarladığın süre doldu.",
    "task_plan": "„{task}“ görevinin planı hazır, onayını bekliyor.",
    "task_question": "„{task}“ görevinin sürmesi için bir cevabın gerekiyor.",
    "task_done": "„{task}“ görevi bitti. Sonucu görmek için dokun.",
    "task_failed": "„{task}“ görevi tamamlanamadı. Nedenini görmek için dokun.",
    "reply_ready": "Cevabın hazır.",
    "code_copied": "Giriş kodun bu telefonun panosunda. 10 dakika içinde giriş sayfasına yapıştır. Kodu sen istemediysen dikkate alma.",
    "code_is": "Giriş kodun: {code}. 10 dakika geçerli, bir kez kullanılır. Kodu sen istemediysen dikkate alma.",
    "phone_connected": "Bana az önce bir tarayıcı bağlandı. Bağlanan sen değilsen cihazı Tailscale'den çıkar ve bilgisayarda \"sentient phone --forget\" çalıştır.",
    "said_right": "Kaydettim: doğru kapatılmış.",
    "said_wrong": "Kaydettim: yanlış kapatılmış. İşi yeniden açtım.",
    "why_link": "Cevabın, kayıtları ne kadar doğru bağladığımı gösterir. Yanlış bağlantı geri alınır.",
    "said_done": "Tamamlandı olarak kaydettim: {line}",
    "said_dropped": "Vazgeçildi olarak kaydettim: {line}",
    "said_open": "Yeniden açtım: {line}",
    "said_postponed": "Bunu {day} günü yeniden hatırlatacağım: {line}",
    "said_same": "Kaydettim: ikisi aynı iş.",
    "said_apart": "Kaydettim: ikisi ayrı iş.",
    "said_undone": "Kaydettim: ikisi ayrı iş. Bağlantıyı geri aldım.",
    "title": "Öneri",
    "kept_agreed": "Kabul edilen öneri: {words}",
    "kept_declined": "Reddedilen öneri: {words}",
    "kept_rejected": "Reddedilen seçenek: {words}",
    "kept_problem": "Sorun: {words}",
    "kept_need": "İhtiyaç: {words}",
    "kept_solution": "İşe yarayan çözüm: {words}",
    "prepare": "{at} {title}. {project} ile açık olanlar:",
    "work_begins": "Şu an {project} üzerinde çalışıyorsun.",
    "why_work": "Bugün bu projede bir kodlama asistanına yazdın ve bu işler orada açık duruyor. Bilgisayardan dışarı bir şey gitmedi.",
    "prepare_mine": "Senden beklenen: {lines}.",
    "prepare_theirs": "Senin beklediğin: {lines}.",
    "prepare_decided": "Alınan kararlar: {lines}.",
    "prepare_more": "ve {count} iş daha",
    "prepare_counts": "{mine} iş senden, {theirs} iş karşı taraftan bekleniyor.",
    "prepare_all": "Tamamı: sentient prep {project}",
    "why_prepare": "Toplantı takviminde duruyor. Özet bu bilgisayardaki açık işlerden çıkarıldı, dışarı bir şey gitmedi.",
    "busy": "dolu",
}
_DAYS = ("Pazartesi", "Salı", "Çarşamba", "Perşembe", "Cuma", "Cumartesi", "Pazar")
_MONTHS = ("Ocak", "Şubat", "Mart", "Nisan", "Mayıs", "Haziran", "Temmuz", "Ağustos", "Eylül", "Ekim", "Kasım", "Aralık")
_SOURCES = {"mail": "posta", "journal": "proje günlüğü", "odoo": "Odoo görevleri", "claude_code": "Claude Code",
            "git": "Git", "github": "GitHub", "browser": "tarayıcı", "joplin": "Joplin", "memory": "hafıza"}
_STAGES = {"planned": "planlandı", "built": "yapıldı", "tested": "denendi", "committed": "commit edildi", "live": "canlıya alındı",
           "told": "karşı tarafa yazıldı"}


def say(language: str, kind: str, **fields: Any) -> str:
    turkish = (language or "").lower().startswith("tr")
    for name, value in fields.items():
        if isinstance(value, date):  # always the date: "tomorrow" is wrong once it is read tomorrow
            fields[name] = (f"{value.day} {_MONTHS[value.month - 1]} {_DAYS[value.weekday()]}" if turkish
                            else f"{value:%A} {value.day} {value:%B}")
    if turkish and "source" in fields:
        fields["source"] = _SOURCES.get(fields["source"], fields["source"])
    if turkish and "stage" in fields:
        fields["stage"] = _STAGES.get(fields["stage"], fields["stage"])
    return (_TR if turkish else _EN)[kind].format(**fields)


def language_name(code: str) -> str:
    """The language's English name, as models know it."""
    return {"tr": "Turkish", "de": "German", "fr": "French", "es": "Spanish"}.get((code or "").lower()[:2], "English")

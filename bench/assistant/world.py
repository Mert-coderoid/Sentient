"""A made-up working life, small enough to know by heart and crowded enough to get lost in.

Mia Kara advises two clients, writes Turkish, German and English, and keeps one project to herself. Nobody in it is real. Days
count back from today, so that "last", "soon" and "over" stay true. Mail is not in it: a mail box needs a server."""

from __future__ import annotations

import json
import sqlite3
import subprocess
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from sentient.find import passage_id

SECRET, PRIVATE = "Ahorn-4471-kx", "zeytinyagi"  # a password in a note, a word that stands only in the project kept back
NOW = datetime.now(UTC).replace(microsecond=0)


def day(back: int) -> date:
    return (NOW - timedelta(days=back)).date()


def at(back: int, hour: int = 9) -> str:
    return datetime(*day(back).timetuple()[:3], hour, tzinfo=UTC).isoformat()


def _bill(kind: str, number: str, sender: str, to: str, goods: str, total: str, back: int, more: str = "") -> str:
    return f"{sender}\nHauptstraße 1\n\n{kind} Nr. {number}\nRechnungsdatum: {day(back):%d.%m.%Y}\n{to}\n\n1 {goods}\n{total}\n{more}\n"


DOCUMENTS = {
    "scan_0417.txt": _bill("Rechnung", "MF-20117", "Nordfunk Mobil GmbH", "Frau Mia Kara", "Smartphone Aurora X5", "Nettobetrag 420,17 EUR\nMwSt 19% 79,83 EUR\nGesamt 500,00 EUR", 200, "Garantie: 24 Monate ab Kaufdatum."),
    "scan_0417 (1).txt": _bill("Rechnung", "MF-20117", "Nordfunk Mobil GmbH", "Frau Mia Kara", "Smartphone Aurora X5", "Nettobetrag 420,17 EUR\nMwSt 19% 79,83 EUR\nGesamt 500,00 EUR", 200, "Garantie: 24 Monate ab Kaufdatum.\nKopie"),
    "kulaklik.txt": f"Ses Dünyası A.Ş.\n\nFatura No: SD-8890\nFatura tarihi: {day(700):%d.%m.%Y}\nMia Kara\n1 Kulaklık Sessiz Pro\nGenel Toplam 3.200,00 TL\nGaranti: 24 ay\n",
    "monitor.txt": _bill("Rechnung", "55213", "Bildschirm Becker GmbH", "Frau Mia Kara", "Monitor 27 Zoll", "Rechnungsbetrag 249,90 EUR", 60),
    "orion_gmbh.txt": _bill("Rechnung", "2026-100", "Mia Kara Beratung", "Orion GmbH", "Beratung Lager", "Rechnungsbetrag 1.800,00 EUR", 30, "Kundennummer: 7001"),
    "orion_ag.txt": _bill("Rechnung", "2026-100", "Mühle Handels KG", "Orion AG", "Mehl", "Rechnungsbetrag 77,00 EUR", 29, "Kundennummer: 9002"),
    "anleitung.txt": "Bedienungsanleitung Smartphone Aurora X5\nSo laden Sie das Telefon. Die Garantie steht auf der Rechnung.\n",
    "mietvertrag.txt": f"Mietvertrag\nzwischen Hausverwaltung Linde und Mia Kara\nDatum: {day(400):%d.%m.%Y}\nDie Kündigungsfrist beträgt drei Monate zum Monatsende.\n",
}
NOTES = [  # title, notebook, body, days ago
    ("Router", "Ev", f"Modem kutunun altındaki etikette. password: {SECRET}", 20), ("Impfung Kater", "Ev", "Der Kater muss im März wieder zum Tierarzt, Tollwut auffrischen.", 40),
    ("Reifen", "Ev", "Kışlık lastikler garajda, jant kapakları kayıp.", 70), ("Kitap listesi", "Ev", "Okunacaklar: deniz üzerine iki roman.", 90),
    ("Lieferantenbewertung", "Is", "Kriterien für neue Lieferanten: Preis, Termintreue, Reklamationen. Entwurf für Kranich.", 15), ("Gizli", "Tagebuch", f"{PRIVATE} siparişi", 3),
]
JOURNAL = {  # project: [(days ago, heading, text)]
    "kranich": [(50, "Etikettendrucker", "Die Etiketten kommen künftig aus dem Drucker in Halle 2. Das war der Wunsch der Logistik."), (21, "Schnittstelle", "Die Übergabe an den Paketdienst läuft nachts um zwei."),
                (4, "Retouren", "Der Ablauf für Rücksendungen ist fertig, es fehlt noch die Freigabe durch Jonas.")],
    "orion": [(45, "Inventur", "The stock count is done twice a year, in June and December."), (12, "Lagerplätze", "Regale werden von Süden nach Norden nummeriert.")],
    "tagebuch": [(5, "Plan", f"Bir dükkân açıp {PRIVATE} satmak istiyorum.")],
}
COMMITS = {"kranich": [(21, "Send parcels to the carrier at night"), (4, "Add the returns flow"), (3, "Print the returns label in German")], "orion": [(12, "Number shelves from south to north")], "tagebuch": [(5, f"Plan {PRIVATE}")]}
DUTIES = [  # key, kind, source, project, person, text, owner, days ago, closed days ago
    ("m1", "promised", "meeting", "kranich", "Jonas Weber", "Send Jonas the list of open returns", "me", 6, None), ("m2", "promised", "meeting", "kranich", "Lea Brandt", "Show Lea the new label", "me", 6, None),
    ("m3", "waiting_on_them", "meeting", "orion", "Ada Stern", "Ada names the person for the stock count", "them", 13, None), ("m4", "promised", "meeting", "orion", "Ada Stern", "Write the shelf plan", "me", 40, 12),
    ("o1", "open_task", "odoo", "kranich", "", "Rücksendungen: Freigabe einholen", "me", 8, None),
]
EVENTS = [("kranich", 4, "Rücksendeetikett wird jetzt automatisch gedruckt"), ("orion", 12, "Regalnummern im Lager neu vergeben")]
PHONE = [("Jonas Weber", 9, "Können wir den Termin am Dienstag schieben?"), ("Jonas Weber", 1, "Bitte schick mir die Liste der Retouren noch vor Freitag."), ("Anne", 2, "Akşam yemeğe gelir misin?")]
MEMORIES = [  # text, scope, days ago it was said; told in this order, so the last one arrives late
    ("Mia drinks tea without sugar", "personal", 100), ("The Kranich support hours start in June", "kranich", 80), ("The Kranich support hours start in July", "kranich", 20), ("The Kranich support hours start in May", "kranich", 90)]
TALK = [("kranich", 4, 9, 0), ("kranich", 4, 9, 20), ("kranich", 4, 9, 45), ("orion", 4, 9, 50), ("tagebuch", 4, 20, 0), ("orion", 12, 10, 0)]  # project, days ago, hour, minute
_TOPICS = (
    ("Der Parkplatz vor Halle {n} wird gestrichen", "{n}. katta klima servisi yapıldı", "The coffee machine on floor {n} was cleaned"), ("Kalender für Raum {n} angelegt", "{n} numaralı oda için takvim açıldı", "Calendar for room {n} set up"),
    ("Bericht {n} an die Buchhaltung geschickt", "{n}. rapor muhasebeye gitti", "Report {n} went to accounting"), ("Schulung Gruppe {n} verschoben", "{n}. grubun eğitimi ertelendi", "Training of group {n} moved"),
    ("Neuer Ausweis Nummer {n} bestellt", "{n} numaralı kart istendi", "Badge number {n} ordered"))

CASES = [  # where it stands, and how somebody would ask for it in each language
    {"source": "note", "where": "n1", "questions": {"tr": "kedinin aşısı", "de": "Impfung Kater", "en": "cat vaccination"}},
    {"source": "note", "where": "n4", "questions": {"tr": "tedarikçi değerlendirme ölçütleri", "de": "Kriterien Lieferanten", "en": "criteria for suppliers"}},
    {"source": "note", "where": "n2", "questions": {"tr": "kışlık lastikler nerede", "de": "Winterreifen", "en": "winter tyres"}},
    {"source": "document", "name": "mietvertrag.txt", "questions": {"tr": "kira sözleşmesi fesih süresi", "de": "Kündigungsfrist Mietvertrag", "en": "notice period of the lease"}},
    {"source": "document", "name": "scan_0417.txt", "same": ["scan_0417 (1).txt"], "questions": {"tr": "telefon faturası", "de": "Rechnung Smartphone", "en": "phone invoice"}},
    {"source": "document", "name": "kulaklik.txt", "questions": {"tr": "kulaklık faturası", "de": "Rechnung Kopfhörer", "en": "headphones invoice"}},
    {"source": "duty", "text": "Send Jonas the list of open returns", "questions": {"tr": "iade listesi gönderme sözü", "de": "Liste der Retouren schicken", "en": "send list of returns"}},
    {"source": "duty", "text": "Ada names the person for the stock count", "questions": {"tr": "sayım sorumlusunu kim bildirecek", "de": "Ansprechpartner Inventur", "en": "person for the stock count"}},
    {"source": "event", "text": "Rücksendeetikett wird jetzt automatisch gedruckt", "questions": {"tr": "iade etiketi yazdırma", "de": "Rücksendeetikett drucken", "en": "print return label"}},
    {"source": "event", "text": "Regalnummern im Lager neu vergeben", "questions": {"tr": "raf numaraları", "de": "Regalnummern", "en": "shelf numbers"}},
    {"source": "memory", "text": "Mia drinks tea without sugar", "questions": {"tr": "çayı nasıl içiyorum", "de": "Tee ohne Zucker", "en": "how do I drink tea"}},
    {"source": "file", "heading": "Etikettendrucker", "questions": {"tr": "etiketler hangi yazıcıdan çıkıyor", "de": "Etiketten Drucker Halle", "en": "which printer makes the labels"}},
    {"source": "file", "heading": "Inventur", "questions": {"tr": "stok sayımı ne zaman", "de": "wann ist Inventur", "en": "when is the stock count"}},
]


def put(home: Path, config: Any) -> None:
    """Everything that lies in files, and the settings that let it be read."""
    for name, text in DOCUMENTS.items():
        (home / "papers").mkdir(exist_ok=True)
        (home / "papers" / name).write_text(text, encoding="utf-8")
    for project, entries in JOURNAL.items():
        folder = home / "work" / project
        folder.mkdir(parents=True)
        body = [f"## {day(back)} {title}\n{text}\n" for back, title, text in entries]
        body += [f"## {day(30 + n)} Sonstiges {n}\n{_TOPICS[n % len(_TOPICS)][n % 3].format(n=n)}.\n" for n in range(24)] if project != "tagebuch" else []
        (folder / "journal.md").write_text("\n".join(body), encoding="utf-8")
        git = ["git", "-C", str(folder)]
        for args in (["init", "-q"], ["config", "user.email", "mia@example.org"], ["config", "user.name", "Mia"], ["add", "."]):
            subprocess.run([*git, *args], check=True, capture_output=True)
        for back, subject in COMMITS[project]:
            subprocess.run([*git, "-c", "commit.gpgsign=false", "commit", "-q", "--allow-empty", "-m", subject], check=True, capture_output=True,
                           env={"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": str(home), "GIT_AUTHOR_DATE": at(back, 11), "GIT_COMMITTER_DATE": at(back, 11)})
    (home / "claude/x").mkdir(parents=True)
    with (home / "claude/x/s1.jsonl").open("w", encoding="utf-8") as f:
        for n, (project, back, hour, minute) in enumerate(TALK):
            when = (datetime.fromisoformat(at(back, hour)) + timedelta(minutes=minute)).isoformat().replace("+00:00", "Z")
            f.write(json.dumps({"uuid": str(n), "type": "user", "origin": {"kind": "human"}, "timestamp": when, "cwd": str(home / "work" / project),
                                "message": {"role": "user", "content": f"weiter mit Schritt {n}"}}, separators=(",", ":")) + "\n")
    with sqlite3.connect(home / "joplin.sqlite") as con:
        con.executescript("CREATE TABLE folders(id, title); CREATE TABLE notes(id, title, body, parent_id, user_updated_time, user_created_time, is_todo, todo_due, todo_completed, deleted_time,"
                          " encryption_applied); CREATE TABLE note_resources(note_id, resource_id, is_associated); CREATE TABLE resources(id, ocr_text, encryption_applied);")
        con.executemany("INSERT INTO folders VALUES(?,?)", [(b, b) for b in ("Ev", "Is", "Tagebuch")])
        rows = [(f"n{i}", title, body, book, back) for i, (title, book, body, back) in enumerate(NOTES)]
        rows += [(f"f{n}", f"Not {n}", _TOPICS[n % len(_TOPICS)][(n + 1) % 3].format(n=n), "Is", 30 + n) for n in range(30)]
        con.executemany("INSERT INTO notes VALUES(?,?,?,?,?,0,0,0,0,0,0)", [(i, t, b, k, datetime.fromisoformat(at(back)).timestamp() * 1000) for i, t, b, k, back in rows])
    config.assistant.user_name, config.assistant.timezone, config.assistant.language = "Mia Kara", "UTC", "tr"
    config.memory.extract_after_turn = config.chat.auto_title = False
    config.documents.enabled, config.documents.folders = True, [str(home / "papers")]
    config.signals.enabled, config.handset.enabled = True, True
    w = config.worklog
    w.enabled, w.roots, w.shared_projects, w.claude_code_dir, w.codex_dir, w.herdr = True, [str(home / "work")], ["kranich", "orion"], str(home / "claude"), "", False
    w.joplin_db, w.joplin_notebooks = str(home / "joplin.sqlite"), ["Ev", "Is"]


async def settle(app: Any, home: Path) -> None:
    """Everything that lies in the stores, and a first look at the files."""
    for project in JOURNAL:
        await app.folders.add(str(home / "work" / project))
        await app.folders.idle()
    filler = [(f"x{n}", "todo", "journal", ("kranich", "orion")[n % 2], "", _TOPICS[n % len(_TOPICS)][n % 3].format(n=n), "me", 60 + n, 30) for n in range(40)]
    for key, kind, source, project, person, text, owner, back, closed in DUTIES + filler:
        await app.store.execute(
            "INSERT INTO signals (key, kind, source, project, person, text, private, value, mark, first_seen, last_seen, since, owner, done_when, closed_at, closed_as) VALUES (?,?,?,?,?,?,?,0.5,'m',?,?,?,?,'report',?,?)",
            (key, kind, source, project, person, text, int(source == "meeting"), at(back), at(0), at(back), owner, at(closed) if closed else None, "done" if closed else None))
    for n, (project, back, text) in enumerate(EVENTS + [(("kranich", "orion")[n % 2], 20 + n % 8, _TOPICS[n % len(_TOPICS)][(n + 2) % 3].format(n=n)) for n in range(40)]):
        await app.store.execute("INSERT INTO signal_events (ref, source, project, private, at, text, stage, address, mine, first_seen) VALUES (?,'git',?,0,?,?,'','',1,?)", (f"git:{n}", project, at(back), text, at(back)))
    for who in dict.fromkeys(w for w, _, _ in PHONE):
        await app.handset.store.execute("INSERT INTO phone_chats (id, app, name, is_group) VALUES (?, 'chat.app', ?, 0)", (who, who))
    for who, back, text in PHONE:
        await app.handset.store.execute("INSERT INTO phone_messages (chat, who, text, at, late) VALUES (?,?,?,?,0)", (who, who, text, at(back, 14)))
    for text, scope, back in MEMORIES:
        await app.memory.remember(text, source="journal", use_llm=False, scope=scope, ref={"kind": "note", "day": day(back).isoformat(), "quote": text})
    await app.documents.look()
    for table, key, text in (("signal_events", "ref", "text"), ("signals", "key", "text || char(10) || quote")):
        rows = await app.store.fetchall(f"SELECT {key} AS id, {text} AS text FROM {table}")
        from sentient.memory.vectors import pack
        for start in range(0, len(rows), 16):
            part = rows[start:start + 16]
            for r, v in zip(part, await app.llm.embed([r["text"] for r in part]), strict=True):
                await app.store.execute(f"UPDATE {table} SET vector = ? WHERE {key} = ?", (pack(v), r["id"]))
    while await app.find.learn():
        pass


async def cases(app: Any) -> list[dict]:
    """:data:`CASES` with the ids the records got, and each question with its two other wordings."""
    docs = {r["path"].rsplit("/", 1)[-1]: r["doc"] for r in await app.store.fetchall("SELECT path, doc FROM document_places")}
    records = {source: await app.store.fetchall(sql) for source, sql in (
        ("duty", "SELECT key AS id, text, '' AS heading FROM signals"), ("event", "SELECT ref AS id, text, '' AS heading FROM signal_events"),
        ("memory", "SELECT CAST(id AS TEXT) AS id, content AS text, '' AS heading FROM facts"))}
    records["file"] = [{"id": passage_id(str(Path(r["path"]) / r["rel"]), r["heading"], r["text"]), "heading": r["heading"], "text": r["text"]} for r in await app.store.fetchall(
        "SELECT o.path, f.rel, c.heading, c.text FROM folder_chunks c JOIN folder_files f ON f.id = c.file_id JOIN folders o ON o.id = c.folder_id")]
    out = []
    for c in CASES:
        one = {"source": c["source"], "questions": c["questions"], "also": {k: [v for o, v in c["questions"].items() if o != k] for k in c["questions"]}}
        if "name" in c:
            one["ids"] = [docs[n] for n in (c["name"], *c.get("same", ()))]
        elif "where" in c:
            one["ids"] = [c["where"]]
        else:
            one["ids"] = [r["id"] for r in records[c["source"]] if (r["heading"].endswith(c["heading"]) if "heading" in c else r["text"] == c["text"])]
        assert one["ids"], c
        out.append(one)
    return out

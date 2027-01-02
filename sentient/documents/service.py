"""The user's documents, known by what they hold: where each lies and lay, its versions and copies, what it says about
itself, and what it is tied to.

A file may lie on this computer, on the phone or in Google Drive (:mod:`sentient.documents.elsewhere`): a document is one, and its
places are many. The files stay where they are and are only read; ``moves`` is the one place that touches them, and only after a yes. Words are
kept apart (private/documents.db), masked, and never for passwords and identity papers. Pictures are papers
too: what one shows, when it was taken and which other file is the same picture comes from :mod:`sentient.photos`. Nothing here asks a paid model: rules
read most of it, the model on this computer reads letters, bills and contracts once, as part of the day's local questions.
An unchanged file is neither hashed nor read again, and a folder that can't be read makes nothing "gone"."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections import Counter
from collections.abc import Iterable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from sentient import paths
from sentient.documents import archive, details, einvoice, survey
from sentient.documents.elsewhere import Elsewhere, allowed, source_of
from sentient.documents.links import Links
from sentient.documents.moves import Moves
from sentient.files.extract import IMAGE_SUFFIXES
from sentient.folders.private import Rules
from sentient.folders.service import excerpt
from sentient.llm.locality import runs_here
from sentient.outgoing.secret_text import mask
from sentient.photos import MARKS as PICTURES
from sentient.photos import TABLE as LOOKS
from sentient.services import Service
from sentient.signals import attachments
from sentient.signals.judge import NotJudged
from sentient.signals.ledger import Ledger, close
from sentient.signals.texts import say
from sentient.store.db import Store, new_id

log = logging.getLogger(__name__)

WORDS = """
CREATE TABLE IF NOT EXISTS texts (hash TEXT PRIMARY KEY, text TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS pieces (id INTEGER PRIMARY KEY, hash TEXT NOT NULL, text TEXT NOT NULL, model TEXT NOT NULL DEFAULT '', vector BLOB);
CREATE INDEX IF NOT EXISTS idx_pieces_hash ON pieces(hash);
CREATE VIRTUAL TABLE IF NOT EXISTS piece_words USING fts5(name, text, tokenize='unicode61 remove_diacritics 2');
"""
READ_PER_LOOK, READ_S = 120, 600     # files whose words are read in one look while the user is away, and how long it may take
BUSY_FILES, BUSY_PIECES = 40, 48     # and while they work: a new download is there soon, an old pile waits
PICTURES_PER_LOOK, BUSY_NEW = 600, 300
WITH_FIELDS = {"", "paper", "screen", "device"}  # of any other picture a type is believed only when a heading names it
PIECE, PIECES, EMBED = 1200, 500, 4  # a question waits for the batch before it, so a batch is small
MOST_CHARS, FILE_S = 400_000, 120    # about 150 full pages; what was cut off is said, never passed over
TABLES, TABLE_PIECES, WORDS_ONLY = {".xlsx", ".xlsm", ".xls", ".ods", ".csv"}, 10, "words only"  # a thousand rows mean nothing to the embedding model
TRIES, RECENT_DAYS = 2, 14
UNSORTED_DAYS = 3  # a new photo waits this long for what it shows, which tells an identity card better than its words
RULES = 5  # raised when the rules learn something, so that what is known already is looked at once more
NEAR = 0.55
MINE = ("type", "sender", "recipient", "product", "day", "amount", "deadline", "task", "warranty_until")  # what the user may set


def now_iso() -> str:
    return datetime.now(UTC).isoformat()


class DocumentService(Service):
    name = "documents"

    def __init__(self, app: Any):
        super().__init__(app)
        self.words = Store(paths.home() / "private" / "documents.db")
        self.links, self.moves = Links(app), Moves(app)
        self.elsewhere, self.archive = Elsewhere(app), archive.Archive(app)
        self._looking = asyncio.Lock()
        self._open = False
        self.last: dict[str, Any] = {}

    @property
    def cfg(self) -> Any:
        return self.app.config.documents

    def roots(self) -> list[Path]:
        """Every folder that is read: the documents' own and the photos'."""
        return list(dict.fromkeys([*self.folders(), *self.app.photos.roots()]))

    def folders(self) -> list[Path]:
        return [p.resolve() for f in self.cfg.folders if (p := Path(f).expanduser()).is_dir()]

    # ------------------------------------------------------------------ lifecycle
    async def start(self) -> None:
        from sentient.documents.tools import DocumentsPlugin, TidyPlugin

        await self.app.store.db.executescript(Path(__file__).with_name("schema.sql").read_text(encoding="utf-8"))
        for table, column, kind in (("documents", "rules", "INTEGER NOT NULL DEFAULT 0"), ("things", "form", "TEXT NOT NULL DEFAULT ''"), ("document_fields", "hash", "TEXT NOT NULL DEFAULT ''"),
                                    ("documents", "taken", "TEXT NOT NULL DEFAULT ''"), ("documents", "shows", "TEXT NOT NULL DEFAULT ''"),
                                    ("document_places", "source", "TEXT NOT NULL DEFAULT ''")):
            await self.app.store.ensure_column(table, column, kind)
        await self.app.store.db.execute(archive.TABLE)
        await self.links.older_ties()
        await self.app.store.db.commit()
        for plugin in (DocumentsPlugin, TidyPlugin):
            if self.app.registry.plugin(plugin.id) is None:
                self.app.registry.register(plugin())
            self.app.registry.set_hidden(plugin.id, not self.cfg.enabled)
        if not self.cfg.enabled:
            return
        file = self.words.path
        file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        file.touch(mode=0o600)
        await self.words.open()
        await self.words.db.executescript(WORDS + LOOKS)
        await self.words.ensure_column("texts", "most", "INTEGER NOT NULL DEFAULT 20000")  # how much of it was read at most
        await self._read_again()
        self._open = True
        await self.moves.recover()
        await asyncio.to_thread(self.elsewhere.clear)
        if self.app.enable_background:
            if self.elsewhere.on() or self.cfg.archive:
                self.run_every(self.cfg.elsewhere_minutes * 60, self.elsewhere.round, name="elsewhere", initial_delay=180)
            self.run_every(self.cfg.look_minutes * 60, self.look, name="look", initial_delay=60)

    async def stop(self) -> None:
        await super().stop()
        if self._open:
            self._open = False
            await self.words.close()

    # ------------------------------------------------------------------ which files there are
    def _walk(self, rules: Rules | None) -> survey.Listing:
        """All files of the documents' folders, and of the photos' folders the pictures."""
        cfg, most = self.cfg, int(self.cfg.max_file_mb * 1_000_000)
        out, photos = survey.walk(self.folders(), cfg.leave_out, most, rules), survey.walk(self.app.photos.roots(), cfg.leave_out, most)
        out.files = {p: s for p, s in photos.files.items() if Path(p).suffix.lower() in IMAGE_SUFFIXES and not self.app.photos.left_out(p)} | out.files
        out.unread += photos.unread
        if any(rule.read is not None for rule in cfg.rules):
            out.files = {p: s for p, s in out.files.items() if allowed(cfg.rules, p)["read"]}
        return out

    async def held(self, *what: str) -> set[str]:
        """Documents that a rule holds back from one of these. One of its places is enough: a copy elsewhere doesn't set it free."""
        rules = self.cfg.rules
        if not any(getattr(rule, w) is False for rule in rules for w in what):
            return set()
        return {r["doc"] for r in await self.app.store.fetchall("SELECT doc, path FROM document_places") if not all(allowed(rules, r["path"])[w] for w in what)}

    async def not_all_there(self) -> dict[str, dict]:
        """For an answer: which sources may hold more than is known here."""
        return {"may_be_missing": stale} if self.elsewhere.on() and (stale := await self.elsewhere.stale()) else {}

    async def _by_rules(self) -> None:
        """A rule made later counts for what is known already, and one taken back lets it be read again."""
        held = await self.held("read", "index")
        for r in await self.app.store.fetchall("SELECT id, name, kind, hash, shows, state, why FROM documents WHERE state != 'kept_out' OR why = 'rule'"):
            if r["id"] in held and r["state"] != "kept_out":
                await self._read(r)
            elif r["id"] not in held and r["why"] == "rule":
                await self.app.store.execute("UPDATE documents SET state = 'new', why = '', read_hash = '' WHERE id = ?", (r["id"],))

    async def look(self) -> dict[str, Any]:
        """Find what is new, moved, changed or gone, and read the words of what is new."""
        if not self._open:
            return {}
        async with self._looking:
            began, store = time.monotonic(), self.app.store
            await self._by_rules()
            meetings = self.app.config.meeting_texts
            rules = Rules(meetings.folder_names, meetings.file_words, meetings.leave_out) if meetings.enabled else None
            roots = self.roots()
            listing = await asyncio.to_thread(self._walk, rules)
            rows = {r["path"]: r for r in await store.fetchall("SELECT * FROM document_places")}
            known = {p: survey.Place(p, r["doc"], r["hash"], r["inode"]) for p, r in rows.items()}
            # a folder that is away, or a part of it that can't be read, says nothing about its files
            gone = {p for p in known if p not in listing.files and any(Path(p).is_relative_to(r) for r in roots)
                    and not any(Path(p).is_relative_to(u) for u in listing.unread)}
            fresh: dict[str, tuple[str, int]] = {}
            busy, pictures = not self.app.signals.user_away, 0
            for path, seen in listing.files.items():
                r = rows.get(path)
                if r and (r["size"], r["mtime_ns"]) == (seen.size, seen.mtime_ns):
                    continue
                if busy and Path(path).suffix.lower() in IMAGE_SUFFIXES and (pictures := pictures + 1) > BUSY_NEW:
                    continue
                try:
                    fresh[path] = (await asyncio.to_thread(survey.fingerprint, path), seen.inode)
                except OSError:
                    gone.discard(path)
            if pictures > BUSY_NEW:  # one that waits may be one that moved
                gone = {p for p in gone if Path(p).suffix.lower() not in IMAGE_SUFFIXES}
            ever = {r["hash"]: r["doc"] for r in await store.fetchall("SELECT hash, doc FROM document_versions ORDER BY seen_at")}
            steps = survey.settle(known, gone, fresh, ever)
            await self._write(steps, gone, fresh, listing)
            read = await self._read_new(began)
            self.last = {"files": len(listing.files), "new": Counter(s.what for s in steps), "gone": len(gone), "read": read, "program_folders": listing.passed,
                         "too_big": listing.too_big, "unread_folders": len(listing.unread), "seconds": round(time.monotonic() - began, 1), "at": now_iso()}
            return self.last

    async def _write(self, steps: list[survey.Step], gone: set[str], fresh: dict[str, tuple[str, int]], listing: survey.Listing) -> None:
        db, at = self.app.store.db, now_iso()
        before = {r["path"]: r["doc"] for r in await db.execute_fetchall("SELECT path, doc FROM document_places")}
        made: dict[str, str] = {}
        for s in steps:
            seen, doc = listing.files[s.path], s.doc or made.get(s.hash) or new_id()
            name = Path(s.path).name
            if not s.doc and s.hash not in made:
                made[s.hash] = doc
                await db.execute("INSERT INTO documents(id, name, kind, hash, first_seen) VALUES(?,?,?,?,?)", (doc, name, Path(name).suffix.lower(), s.hash, at))
                if s.of:
                    await db.execute("INSERT INTO links(a, b, relation, origin, why, at) VALUES(?,?,'came_from','source','a copy that was changed',?)",
                                     (f"document:{doc}", f"document:{s.of}", at))
            elif s.what != "copied":
                await db.execute("UPDATE documents SET name = ?, kind = ?, hash = ? WHERE id = ?", (name, Path(name).suffix.lower(), s.hash, doc))
            await db.execute("INSERT OR IGNORE INTO document_versions(doc, hash, size, seen_at) VALUES(?,?,?,?)", (doc, s.hash, seen.size, at))
            await db.execute("INSERT INTO document_history(doc, at, what, detail) VALUES(?,?,?,?)", (doc, at, s.what, f"{s.was} → {s.path}" if s.was and s.was != s.path else s.path))
            await db.execute("INSERT OR REPLACE INTO document_places(path, doc, hash, size, mtime_ns, inode, seen_at, source) VALUES(?,?,?,?,?,?,?,?)",
                             (s.path, doc, s.hash, seen.size, seen.mtime_ns, seen.inode, at, source_of(s.path)))
        for path in fresh.keys() - {s.path for s in steps}:  # touched, but the same content
            seen = listing.files[path]
            await db.execute("UPDATE document_places SET size = ?, mtime_ns = ?, inode = ? WHERE path = ?", (seen.size, seen.mtime_ns, seen.inode, path))
        moved = {s.was for s in steps}
        for path in gone:
            await db.execute("DELETE FROM document_places WHERE path = ?", (path,))
            if path not in moved:
                await db.execute("INSERT INTO document_history(doc, at, what, detail) VALUES(?,?,'gone',?)", (before[path], at, path))
        await db.commit()

    # ------------------------------------------------------------------ files that lie elsewhere
    async def settle_there(self, source: str, fresh: dict[str, str], there: dict[str, Any], gone: set[str]) -> dict[str, str]:
        """Give files of another source (``{path: hash}``) their place among the documents; ``{path: document}``. ``gone`` loses those that only moved."""
        rows = await self.app.store.fetchall("SELECT path, doc, hash, inode FROM document_places")
        ever = {r["hash"]: r["doc"] for r in await self.app.store.fetchall("SELECT hash, doc FROM document_versions ORDER BY seen_at")}
        new = {p: (digest, -1) for p, digest in fresh.items()}  # no file has this inode
        steps = survey.settle({r["path"]: survey.Place(r["path"], r["doc"], r["hash"], r["inode"]) for r in rows}, gone, new, ever)
        moved = {s.was for s in steps} & gone
        await self._write(steps, moved, new, survey.Listing({p: survey.Seen(there[p].size, there[p].mtime_ns, 0) for p in fresh}))
        gone -= moved
        return {r["path"]: r["doc"] for r in await self.app.store.fetchall("SELECT path, doc FROM document_places WHERE source = ?", (source,)) if r["path"] in fresh}

    async def unread_there(self, source: str) -> set[str]:
        """Places of documents that lie only there and weren't read to the end: Sentient was stopped, or a rule was taken back."""
        return {r["path"] for r in await self.app.store.fetchall(
            "SELECT p.path FROM document_places p JOIN documents d ON d.id = p.doc WHERE p.source = ? AND d.read_hash != d.hash AND p.hash = d.hash"
            " AND NOT EXISTS (SELECT 1 FROM document_places h WHERE h.doc = d.id AND h.source = '')", (source,))}

    async def forget_places(self, gone: set[str]) -> None:
        if gone:
            await self._write([], gone, {}, survey.Listing())

    async def read_copies(self, here: dict[str, tuple[str, Path]]) -> None:
        """Read files brought from elsewhere, while the copies are here."""
        for doc, (_, copy) in here.items():
            r = await self.app.store.fetchone("SELECT id, name, kind, hash, read_hash, asked_at, shows, first_seen FROM documents WHERE id = ?", (doc,))
            if r["read_hash"] != r["hash"]:
                await self._read(dict(r) | {"path": str(copy)})
        await self._embed()

    # ------------------------------------------------------------------ their words
    async def _pictures(self, began: float) -> None:
        """When each new picture was taken, how it looks and what kind it is: so that bills are read before holidays, and identity papers never."""
        away, held = self.app.signals.user_away, await self.held("index")
        for r in await self.app.store.fetchall(
                f"SELECT d.id, d.name, d.hash, p.path, p.mtime_ns FROM documents d JOIN document_places p ON p.doc = d.id AND p.hash = d.hash WHERE p.source = '' AND d.kind IN ({PICTURES}) AND d.taken = '' GROUP BY d.id"
                " ORDER BY d.asked_at IS NULL, p.mtime_ns DESC LIMIT ?", (10 * PICTURES_PER_LOOK if away else BUSY_NEW,)):
            if time.monotonic() - began > READ_S / 2 or self.app.stopped:
                break
            if r["id"] in held:
                continue
            try:
                await self.app.photos.keep(r, await asyncio.to_thread(Path(r["path"]).read_bytes))
            except OSError:
                continue  # tried again at the next look
        await self.app.photos.sort()

    async def _read_new(self, began: float) -> int:
        await self._pictures(began)
        away, wait = self.app.signals.user_away, (datetime.now(UTC) - timedelta(days=UNSORTED_DAYS)).isoformat()
        rows = await self.app.store.fetchall(
            "SELECT d.id, d.name, d.kind, d.hash, d.asked_at, d.shows, d.first_seen, (SELECT path FROM document_places p WHERE p.doc = d.id AND p.hash = d.hash AND p.source = '' LIMIT 1) AS path FROM documents d"
            f" WHERE d.read_hash != d.hash AND EXISTS (SELECT 1 FROM document_places p WHERE p.doc = d.id AND p.source = '') ORDER BY d.asked_at IS NULL, d.kind IN ({PICTURES}), d.shows != 'paper', COALESCE(NULLIF(d.taken, ''), d.first_seen) DESC LIMIT ?", (100_000,))
        photos = [r for r in rows if r["kind"] in IMAGE_SUFFIXES]
        rows = [r for r in rows if r["kind"] not in IMAGE_SUFFIXES][:READ_PER_LOOK if away else BUSY_FILES]
        by_rclip = self.app.photos.roots() if self.app.photos.program() else []
        rows += [r for r in photos if r["asked_at"] or r["shows"] or r["first_seen"] < wait or not any(Path(r["path"] or "/").is_relative_to(f) for f in by_rclip)][:max(0, (PICTURES_PER_LOOK if away else BUSY_FILES) - len(rows))]
        done = 0
        for r in await self.app.store.fetchall("SELECT id, name, kind, hash, shows FROM documents WHERE shows = 'identity' AND state != 'kept_out' AND read_hash = hash"):
            await self._read(r)  # what it shows was learned after its words
        for r in rows:
            if r["path"] is None:
                continue
            if time.monotonic() - began > READ_S or self.app.stopped:
                break
            await self._read(r)
            done += 1
        for r in await self.app.store.fetchall(
                "SELECT d.id, d.name, d.kind, d.hash, d.asked_at, d.shows, d.first_seen, (SELECT path FROM document_places p WHERE p.doc = d.id AND p.hash = d.hash ORDER BY source LIMIT 1) AS path FROM documents d"
                " WHERE d.state = 'read' AND d.read_hash = d.hash AND d.rules < ? ORDER BY d.first_seen DESC LIMIT ?", (RULES, READ_PER_LOOK)):
            if time.monotonic() - began > READ_S or self.app.stopped:
                break
            if r["path"] is not None and details.keep_out(r["name"], text := await self.text(r["id"]), r["kind"] in IMAGE_SUFFIXES):
                await self._read(r)
            elif r["path"] is not None:
                await self._facts(r, text)
                done += 1
        if done:
            here = await self.app.store.fetchall(f"SELECT id, read_hash FROM documents WHERE state = 'read' AND (kind NOT IN ({PICTURES}) OR shows IN ('', 'paper')) AND EXISTS (SELECT 1 FROM document_places p WHERE p.doc = documents.id)")
            texts = {t["hash"]: t["text"] for t in await self.words.fetchall("SELECT hash, text FROM texts")}
            await self.links.by_words({r["id"]: texts.get(r["read_hash"], "") for r in here})
            await self._out_of_index()
        await self._embed()
        return done

    async def _read(self, r: Any) -> None:
        picture = r["kind"] in IMAGE_SUFFIXES
        text, why, state = "", "rule" if r["id"] in await self.held("read", "index") else "identity" if r["shows"] == "identity" else details.keep_out(r["name"], ""), "kept_out"
        if not why:
            known = await self.words.fetchone("SELECT text FROM texts WHERE hash = ? AND (most >= ? OR length(text) < most - 100)", (r["hash"], MOST_CHARS))
            if known:
                text = known["text"]
            else:
                try:
                    data = await asyncio.to_thread(Path(r["path"]).read_bytes)
                except OSError:
                    return  # tried again at the next look
                text, why = await asyncio.to_thread(attachments.words, r["name"], data, MOST_CHARS, FILE_S)
            if out := details.keep_out(r["name"], text, picture):
                text, why = "", out
            elif why:
                state = "unreadable"
            elif len(text.split()) < details.MIN_WORDS:
                state, text = "picture" if picture else "unreadable", ""
                why = "" if state == "picture" else "empty"
            else:
                state, text = "read", mask(text)
        await self.app.store.execute("UPDATE documents SET state = ?, why = ?, read_hash = ? WHERE id = ?", (state, why, r["hash"], r["id"]))
        if picture and state in ("read", "picture"):
            await self.app.photos.tie_copies(r, text)
        if state != "read":
            await self._drop_words(r["hash"])
            if state == "kept_out":  # one that only can't be read says nothing against what was known
                await self.app.photos.forget(r["id"], r["hash"])
                for origin in ("guess", "source", "model"):
                    await self._keep(r["id"], [], origin)
                await self._ties(r["id"])
            return
        await self._keep_words(r["hash"], r["name"], text)
        await self._facts(r, text)

    async def _facts(self, r: Any, text: str) -> None:
        """What rules find in the words, and what the file says in data made for programs, which goes first."""
        if r["kind"] == ".pdf" and source_of(r["path"]):  # not here now: what its data for programs said stays, and it isn't brought again for a new rule
            await self.app.store.execute("UPDATE documents SET rules = ? WHERE id = ?", (RULES, r["id"]))
            return
        found = {f.name: f for f in details.by_rule(r["name"], text)}
        if r["kind"] in IMAGE_SUFFIXES and r["shows"] not in WITH_FIELDS and found["type"].origin == "guess":
            found = {}  # a chat about a bill is no bill
        if r["kind"] == ".pdf":
            try:
                data = await asyncio.to_thread(Path(r["path"]).read_bytes)
            except OSError:
                return  # tried again at the next look
            if (root := await asyncio.to_thread(einvoice.embedded, data)) is not None:
                inside = {f.name: f for f in einvoice.fields(root, found["type"].value)}
                found |= inside
                if inside["type"].value != "invoice" and r["asked_at"] is None and {"sender", "recipient", "amount"} <= inside.keys():
                    await self.app.store.execute("UPDATE documents SET deep_hash = hash WHERE id = ?", (r["id"],))  # the model could add nothing
        fields = list(found.values())
        await self.app.store.execute("UPDATE documents SET rules = ? WHERE id = ?", (RULES, r["id"]))
        for origin in ("guess", "source"):
            await self._keep(r["id"], [f for f in fields if f.origin == origin], origin, r["hash"])
        await self._ties(r["id"], text)

    async def _ties(self, doc: str, text: str = "") -> None:
        """What is known about it now, and only that, says what it is tied to. Every change of a field ends here."""
        r = await self.app.store.fetchone("SELECT name, (SELECT path FROM document_places p WHERE p.doc = d.id ORDER BY source, length(path) LIMIT 1) AS path FROM documents d WHERE id = ?", (doc,))
        fields = (await self.fields([doc]))[doc]
        await self.links.by_fields(doc, fields)
        await self.links.by_number(doc)
        parties = "\n".join(f["value"] for k in ("recipient", "sender") if (f := fields.get(k)) and f["origin"] in ("source", "user"))
        await self.links.to_project(doc, f"{r['name']}\n{(text or await self.text(doc))[:20_000]}", r["path"] or "", parties)

    async def _keep_words(self, digest: str, name: str, text: str) -> None:
        if await self.words.fetchone("SELECT 1 FROM pieces WHERE hash = ?", (digest,)):
            return
        db = self.words.db
        await db.execute("INSERT INTO texts(hash, text, most) VALUES(?,?,?) ON CONFLICT(hash) DO UPDATE SET text = excluded.text, most = excluded.most", (digest, text, MOST_CHARS))
        table = Path(name).suffix.lower() in TABLES
        for n, piece in enumerate(pieces(text)):
            row = await db.execute("INSERT INTO pieces(hash, text, model) VALUES(?,?,?)", (digest, piece, WORDS_ONLY if table and n >= TABLE_PIECES else ""))
            await db.execute("INSERT INTO piece_words(rowid, name, text) VALUES(?,?,?)", (row.lastrowid, name.replace("_", " "), piece))
        await db.commit()

    async def _read_again(self) -> None:
        """Long papers that an earlier version read only the beginning of. One that isn't there any more keeps what it has."""
        for t in await self.words.fetchall("SELECT hash FROM texts WHERE most < ? AND length(text) >= most - 100", (MOST_CHARS,)):
            r = await self.app.store.execute("UPDATE documents SET read_hash = '', deep_hash = CASE WHEN deep_hash = hash THEN deep_hash ELSE '' END WHERE read_hash = ? AND EXISTS (SELECT 1 FROM document_places p WHERE p.hash = documents.hash)", (t["hash"],))
            if r.rowcount:
                await self._from_index(t["hash"])

    async def _from_index(self, digest: str) -> None:
        await self.words.db.execute("DELETE FROM piece_words WHERE rowid IN (SELECT id FROM pieces WHERE hash = ?)", (digest,))
        await self.words.db.execute("DELETE FROM pieces WHERE hash = ?", (digest,))
        await self.words.db.commit()

    async def _out_of_index(self) -> None:
        """Versions nobody has any more aren't searched, and take no place among the nearest. Their text stays, to say what changed."""
        now = {r["read_hash"] for r in await self.app.store.fetchall("SELECT DISTINCT read_hash FROM documents")}
        for r in await self.words.fetchall("SELECT DISTINCT hash FROM pieces"):
            if r["hash"] not in now:
                await self._from_index(r["hash"])

    async def _drop_words(self, digest: str) -> None:
        await self._from_index(digest)
        await self.words.execute("DELETE FROM texts WHERE hash = ?", (digest,))

    def _model(self) -> str:
        """The embedding model when it runs on this computer, else "": words alone are searched then."""
        model = self.app.llm.model_for("embedding") or ""
        return model if model and runs_here(self.app.config, model) else ""

    async def _embed(self) -> None:
        from sentient.memory.vectors import pack

        if not (model := self._model()):
            return
        began, done = time.monotonic(), 0
        while (rows := await self.words.fetchall("SELECT id, text FROM pieces WHERE model NOT IN (?, ?) ORDER BY id DESC LIMIT ?", (model, WORDS_ONLY, EMBED))):
            if time.monotonic() - began > READ_S or self.app.stopped or (done >= BUSY_PIECES and not self.app.signals.user_away):
                return
            try:
                vectors = await self.app.llm.embed([r["text"] for r in rows], model=model)
            except Exception as exc:
                log.info("documents wait for the embedding model: %s", type(exc).__name__)
                return
            await self.words.db.executemany("UPDATE pieces SET vector = ?, model = ? WHERE id = ?", [(pack(v), model, r["id"]) for r, v in zip(rows, vectors, strict=True)])
            await self.words.db.commit()
            done += len(rows)

    async def _cut(self, digest: str) -> bool:
        return self._open and await self.words.fetchone("SELECT 1 FROM texts WHERE hash = ? AND length(text) >= most - 100", (digest,)) is not None

    async def text(self, doc: str) -> str:
        r = await self.app.store.fetchone("SELECT read_hash FROM documents WHERE id = ? AND state = 'read'", (doc,))
        found = await self.words.fetchone("SELECT text FROM texts WHERE hash = ?", (r["read_hash"],)) if r and self._open else None
        return found["text"] if found else ""

    # ------------------------------------------------------------------ what is known about one
    async def _keep(self, doc: str, fields: list[details.Field], origin: str, version: str = "") -> None:
        """Put what one origin says now in place of what it said before. The user's word is never replaced by a rule or a model."""
        db, at = self.app.store.db, now_iso()
        old = {r["name"]: r for r in await db.execute_fetchall("SELECT id, name, value, origin FROM document_fields WHERE doc = ? AND ended_at IS NULL", (doc,))}
        new = {f.name: f for f in fields}
        strength = {"guess": 0, "model": 1, "source": 2, "user": 3}
        for name, r in old.items():
            if r["origin"] == origin and (name not in new or new[name].value != r["value"]):
                await db.execute("UPDATE document_fields SET ended_at = ? WHERE id = ?", (at, r["id"]))
        for name, f in new.items():
            r = old.get(name)
            if r and r["origin"] == origin and r["value"] == f.value:
                await db.execute("UPDATE document_fields SET hash = ? WHERE id = ?", (version, r["id"]))
            if r and (r["value"] == f.value or (r["origin"] != origin and strength[r["origin"]] > strength[origin])):
                continue
            if r and r["origin"] != origin:
                await db.execute("UPDATE document_fields SET ended_at = ? WHERE id = ?", (at, r["id"]))
            await db.execute("INSERT INTO document_fields(doc, name, value, origin, quote, at, hash) VALUES(?,?,?,?,?,?,?)", (doc, name, f.value, f.origin, f.quote, at, version))
        await db.commit()

    async def set_field(self, doc: str, name: str, value: str) -> bool:
        """The user corrects or adds something. An empty value takes it away."""
        if name not in MINE or await self.app.store.fetchone("SELECT 1 FROM documents WHERE id = ?", (doc,)) is None:
            return False
        value = " ".join(value.split())
        if name == "type" and value not in details.TYPES:
            return False
        if name in ("day", "deadline", "warranty_until") and value:
            date.fromisoformat(value)
        await self.app.store.execute("UPDATE document_fields SET ended_at = ? WHERE doc = ? AND name = ? AND ended_at IS NULL", (now_iso(), doc, name))
        # an empty word of the user's stays as a row, so that the next reading doesn't bring the wrong value back
        await self.app.store.execute("INSERT INTO document_fields(doc, name, value, origin, at) VALUES(?,?,?,'user',?)", (doc, name, value, now_iso()))
        await self._ties(doc)
        if name in ("task", "deadline", "sender", "recipient", "day"):
            await self._duty(doc, Ledger(self.app, None, None, datetime.now(UTC)), corrected=True)
        return True

    async def fields(self, docs: Iterable[str]) -> dict[str, dict[str, dict]]:
        ids = list(docs)
        out: dict[str, dict[str, dict]] = {d: {} for d in ids}
        for at in range(0, len(ids), 500):
            part = ids[at:at + 500]
            for r in await self.app.store.fetchall(
                    "SELECT f.doc, f.name, f.value, f.origin, f.quote, f.hash != '' AND f.hash != d.hash AS older FROM document_fields f JOIN documents d ON d.id = f.doc"
                    f" WHERE f.ended_at IS NULL AND f.value != '' AND f.doc IN ({','.join('?' * len(part))})", part):
                out[r["doc"]][r["name"]] = {"value": r["value"], "origin": r["origin"], "quote": r["quote"]} | ({"earlier_version": True} if r["older"] else {})
        return out

    async def one(self, doc: str) -> dict | None:
        r = await self.app.store.fetchone("SELECT * FROM documents WHERE id = ?", (doc,))
        if r is None:
            return None
        return {
            "id": doc, "name": r["name"], "state": r["state"], "why": r["why"], "first_seen": r["first_seen"], "fields": (await self.fields([doc]))[doc],
            "places": [p["path"] for p in await self.app.store.fetchall("SELECT path FROM document_places WHERE doc = ? ORDER BY source, path", (doc,))],
            "versions": (await self.app.store.fetchone("SELECT COUNT(*) AS n FROM document_versions WHERE doc = ?", (doc,)))["n"],
            "history": [dict(h) for h in await self.app.store.fetchall("SELECT at, what, detail FROM document_history WHERE doc = ? ORDER BY id DESC LIMIT 12", (doc,))],
            "links": await self.links.of(f"document:{doc}"), **({"picture": p} if (p := await self.app.photos.about(doc)) else {}), **({"only_the_beginning_was_read": True} if await self._cut(r["read_hash"]) else {}),
        }

    # ------------------------------------------------------------------ finding them
    async def search(self, query: str, words: list[str], limit: int = 20) -> list[dict]:
        """``{doc, text}`` best first: by words and by meaning."""
        if not self._open:
            return []
        from sentient.memory.vectors import pack

        score: dict[int, float] = {}
        wanted = " OR ".join(f'"{w}"*' for w in words if any(c.isalnum() for c in w)).replace('""', '"')
        if wanted:
            for n, r in enumerate(await self.words.fetchall("SELECT rowid FROM piece_words WHERE piece_words MATCH ? ORDER BY bm25(piece_words, 4.0, 1.0) LIMIT 60", (wanted,))):
                score[r["rowid"]] = 1 / (60 + n)
        if (model := self._model()) and query.strip():
            try:
                [v] = await self.app.llm.embed([query], model=model)
                near = await self.words.fetchall("SELECT id, vec_distance_cosine(vector, ?) AS d FROM pieces WHERE model = ? ORDER BY d LIMIT 60", (pack(v), model))
                for n, r in enumerate(r for r in near if 1 - r["d"] >= NEAR):
                    score[r["id"]] = score.get(r["id"], 0) + 1 / (60 + n)
            except Exception as exc:
                log.info("documents are searched by words only: %s", type(exc).__name__)
        if not score:
            return []
        best = sorted(score, key=score.__getitem__, reverse=True)[:120]
        pieces = {r["id"]: r for r in await self.words.fetchall(f"SELECT id, hash, text FROM pieces WHERE id IN ({','.join('?' * len(best))})", best)}
        docs = {r["hash"]: r["id"] for r in await self.app.store.fetchall("SELECT id, read_hash AS hash FROM documents WHERE state = 'read' AND EXISTS (SELECT 1 FROM document_places p WHERE p.doc = documents.id)")}
        out: dict[str, dict] = {}
        for i in best:
            if (p := pieces.get(i)) and (doc := docs.get(p["hash"])):
                out.setdefault(doc, {"doc": doc, "text": excerpt(p["text"], words, 400)})
        return list(out.values())[:limit]

    async def listed(self, *, type: str = "", about: str = "", words: str = "", since: str = "", until: str = "", due_until: str = "", warranty_until: str = "",
                     folder: str = "", copies: bool = False, state: str = "", limit: int = 30) -> dict:
        """Documents by what is known about them, the newest first. This is what a collection keeps: the wish, not the files."""
        rows = {r["id"]: dict(r) for r in await self.app.store.fetchall(
            "SELECT d.id, d.name, d.kind, d.state, COALESCE(NULLIF(d.taken, ''), d.first_seen) AS first_seen, (SELECT COUNT(*) FROM document_places p WHERE p.doc = d.id) AS places,"
            " (SELECT path FROM document_places p WHERE p.doc = d.id ORDER BY source, length(path) LIMIT 1) AS path FROM documents d") if r["places"]}
        fields = await self.fields(rows)
        order = {h["doc"]: n for n, h in enumerate(await self.search(words, words.split(), 60))} if words.strip() else {}
        tied = await self.links.documents_about(about) if about.strip() else set()
        today, name = date.today().isoformat(), details.fold(about)
        loose = not (words.strip() or about.strip() or folder or state or type)  # thousands of photos would hide the papers
        if folder:  # a copy counts in every folder it lies in, and is shown at its place there
            root, here = Path(folder).expanduser().resolve(), {}
            for p in await self.app.store.fetchall("SELECT doc, path FROM document_places ORDER BY length(path)"):
                if Path(p["path"]).is_relative_to(root):
                    here.setdefault(p["doc"], p["path"])
            rows = {d: r | {"path": here[d]} for d, r in rows.items() if d in here}

        def fits(d: str, r: dict) -> bool:
            f = {k: v["value"] for k, v in fields[d].items()}
            day = f.get("day") or r["first_seen"][:10]
            if loose and r["kind"] in IMAGE_SUFFIXES and f.get("type", "other") == "other":
                return False
            return ((not type or f.get("type") == type) and (not state or r["state"] == state) and (not copies or r["places"] > 1) and (not words.strip() or d in order)
                    and (not since or day >= since) and (not until or day <= until)
                    and (not due_until or today <= f.get("deadline", "") <= due_until) and (not warranty_until or today <= f.get("warranty_until", "") <= warranty_until)
                    and (not name or d in tied or any(name in details.fold(f.get(k, "")) for k in ("sender", "recipient", "product")) or name in details.fold(r["name"])))

        def key(d: str) -> Any:
            f = fields[d]
            by = "warranty_until" if warranty_until else "deadline" if due_until else ""
            return (0, f[by]["value"]) if by else (order.get(d, 0), _falling(f.get("day", {}).get("value") or rows[d]["first_seen"][:10]))

        found = sorted((d for d, r in rows.items() if fits(d, r)), key=key)
        return {"of": len(found), "documents": [{"id": d, "name": rows[d]["name"], "state": rows[d]["state"], "path": rows[d]["path"], "places": rows[d]["places"],
                                                 **{k: v["value"] for k, v in fields[d].items()}} for d in found[:limit]]}

    async def overview(self) -> dict:
        store = self.app.store
        return {
            "enabled": bool(self.cfg.enabled and self._open), "folders": list(self.cfg.folders), "last": self.last,
            "states": {r["state"]: r["n"] for r in await store.fetchall("SELECT state, COUNT(*) AS n FROM documents d WHERE EXISTS (SELECT 1 FROM document_places p WHERE p.doc = d.id) GROUP BY 1")},
            "types": {r["value"]: r["n"] for r in await store.fetchall(
                "SELECT value, COUNT(*) AS n FROM document_fields f WHERE name = 'type' AND ended_at IS NULL AND EXISTS (SELECT 1 FROM document_places p WHERE p.doc = f.doc) GROUP BY 1 ORDER BY 2 DESC")},
            "copies": dict(await store.fetchone("SELECT COUNT(*) AS n, COALESCE(SUM(extra), 0) AS bytes FROM (SELECT (COUNT(*) - 1) * MAX(p.size) AS extra FROM document_places p JOIN documents d ON d.id = p.doc AND p.source = '' AND d.kind NOT IN (" + PICTURES + ") GROUP BY p.hash HAVING COUNT(*) > 1)")),
            "elsewhere": await self.elsewhere.state(), "archive": await self.archive.overview() if self._open else {},
            "to_read_closely": await self.waiting(), "collections": await self.collections(),
            "plans": await self.moves.recent(), "suggestions": await self.links.suggestions(),
        }

    async def waiting(self) -> int:
        return len(await self._deep_rows(1000)) if self._open else 0

    async def to_read_closely(self) -> tuple[int, str]:
        """How many papers wait for the local model, and since when the oldest does."""
        rows = await self._deep_rows(1000) if self.cfg.enabled else []  # the command line asks without opening the texts
        return len(rows), min((r["first_seen"] for r in rows), default="")

    # ------------------------------------------------------------------ read closely, by the model on this computer
    async def _deep_rows(self, limit: int) -> list[Any]:
        marks = ",".join("?" * len(details.DEEP))
        paper = f"d.kind NOT IN ({PICTURES})"  # a picture is read closely only when its heading says what it is
        return await self.app.store.fetchall(
            "SELECT d.id, d.name, d.hash, d.first_seen, d.taken, d.asked_at, (SELECT value FROM document_fields f WHERE f.doc = d.id AND f.name = 'day' AND f.ended_at IS NULL) AS day FROM documents d"
            " WHERE d.state = 'read' AND d.read_hash = d.hash AND d.deep_hash != d.hash AND d.deep_tries < ? AND EXISTS (SELECT 1 FROM document_places p WHERE p.doc = d.id)"
            " AND (d.asked_at IS NOT NULL OR EXISTS (SELECT 1 FROM document_fields f WHERE f.doc = d.id AND f.name = 'type' AND f.ended_at IS NULL"
            f" AND (f.value IN ({marks}) AND (f.origin = 'source' OR {paper}) OR f.origin = 'guess' AND f.value != 'other' AND {paper})))"
            f" ORDER BY d.asked_at IS NULL, d.kind IN ({PICTURES}), day DESC, COALESCE(NULLIF(d.taken, ''), d.first_seen) DESC LIMIT ?", (TRIES, *details.DEEP, limit))

    async def read_next(self, ledger: Any) -> bool:
        """One more letter, bill or contract for the local model. False when none waits."""
        rows = await self._deep_rows(1)
        if not rows:
            return False
        await self.read_closely(rows[0], ledger)
        return True

    async def read_closely(self, r: Any, ledger: Any) -> list[details.Field]:
        store, text = self.app.store, await self.text(r["id"])
        said = date.fromisoformat(r["day"]) if r["day"] else datetime.fromisoformat(r["taken"] or r["first_seen"]).date()
        user, schema, days = details.question(text, r["name"], said)
        try:
            answer = await ledger.document(details.READ, user, schema)
        except NotJudged:
            await store.execute("UPDATE documents SET deep_tries = deep_tries + 1 WHERE id = ?", (r["id"],))
            raise
        found = details.checked(answer, text, days)
        await store.execute("UPDATE documents SET deep_hash = ?, deep_tries = 0, asked_at = NULL WHERE id = ?", (r["hash"], r["id"]))
        await self._keep(r["id"], found, "model", r["hash"])
        await self._ties(r["id"], text)
        await self._duty(r["id"], ledger)
        if r["asked_at"]:
            await self._say_what_it_is(r, (await self.fields([r["id"]]))[r["id"]])
        return found

    async def _duty(self, doc: str, ledger: Any, corrected: bool = False) -> None:
        """What the user still has to do goes to the same ledger as mail and meetings. An old paper opens nothing, and neither does
        one addressed to somebody else: a folder of downloads holds clients' bills as well. One that says something else now,
        or was ``corrected`` by the user, changes its duty or ends it."""
        fields, key = (await self.fields([doc]))[doc], f"document:{doc}"
        first = (await self.app.store.fetchone("SELECT COALESCE(NULLIF(taken, ''), first_seen) AS day FROM documents WHERE id = ?", (doc,)))["day"]
        said = date.fromisoformat(fields["day"]["value"]) if "day" in fields else datetime.fromisoformat(first).date()
        there = await self.app.store.fetchone("SELECT 1 FROM signals WHERE key = ? AND closed_at IS NULL", (key,))
        task, due, sender = fields.get("task"), fields.get("deadline", {}).get("value", ""), fields.get("sender", {}).get("value", "")
        today, to = date.today(), set(details.fold(fields.get("recipient", {}).get("value", "")).split())
        mine = any(len(name.split()) > 1 and set(details.fold(name).split()) <= to for name in (self.app.config.assistant.user_name or "", *self.app.config.meeting_texts.my_names))
        if not task or not mine:
            if there:
                await close(self.app, key, "gone", "the user corrected the paper" if corrected else "the paper doesn't say it any more", ledger.now, by="user" if corrected else "source")
            return
        if not there and (due < today.isoformat() if due else said < today - timedelta(days=RECENT_DAYS)):
            return
        day = datetime(said.year, said.month, said.day, tzinfo=UTC).isoformat()
        await ledger.open(key=key, kind="waiting_on_you", source="document", private=True, project="", text=task["value"], quote=task["quote"] or task["value"], since=day, due=due,
                          person=sender, done_when="user", fields={"document": doc, "for": fields["recipient"]["value"]})
        await self.app.store.execute("UPDATE signals SET person = ? WHERE key = ?", (sender, key))  # a new name alone is no new duty
        await self.links.tie(f"document:{doc}", f"duty:{key}", "asks_for", "model", task["quote"])

    async def _say_what_it_is(self, r: Any, fields: dict[str, dict]) -> None:
        language, v = self.app.config.assistant.language, {k: f["value"] for k, f in fields.items()}
        parts = [say(language, "document_is", type=say(language, f"document_type_{v.get('type', 'other')}"), sender=say(language, "document_from", name=v["sender"]) if "sender" in v else "")]
        for name in ("amount", "deadline", "warranty_until"):
            if name in v:
                parts.append(say(language, f"document_{name}", value=v[name] if name == "amount" else f"{date.fromisoformat(v[name]):%d.%m.%Y}"))
        await self.app.proactivity.tell(key=f"document:{r['id']}", kind="document_read", text=" ".join(parts), value=1.0, why=say(language, "document_why"), source="local", now=datetime.now(UTC))

    async def sent_from_phone(self, path: str) -> None:
        """The user shared a file from the phone: read it before everything else and say what it is."""
        if not self._open or not any(Path(path).resolve().is_relative_to(r) for r in self.roots()):
            return
        await self.look()
        await self.app.store.execute("UPDATE documents SET asked_at = ? WHERE deep_hash != hash AND id = (SELECT doc FROM document_places WHERE path = ?)", (now_iso(), str(Path(path).resolve())))

    # ------------------------------------------------------------------ collections
    async def save_collection(self, name: str, wanted: dict) -> None:
        await self.app.store.execute("INSERT OR REPLACE INTO document_collections(name, wanted, at) VALUES(?,?,?)", (name.strip()[:80], json.dumps(wanted, ensure_ascii=False), now_iso()))

    async def drop_collection(self, name: str) -> bool:
        return (await self.app.store.execute("DELETE FROM document_collections WHERE name = ?", (name,))).rowcount > 0

    async def collections(self) -> list[dict]:
        return [{"name": r["name"], "wanted": json.loads(r["wanted"])} for r in await self.app.store.fetchall("SELECT name, wanted FROM document_collections ORDER BY name")]


def _falling(day: str) -> tuple[int, ...]:
    return tuple(-ord(c) for c in day)


def pieces(text: str) -> list[str]:
    """Runs of whole paragraphs, about ``PIECE`` characters long."""
    out, now = [], ""
    for line in text.splitlines():
        line = " ".join(line.split())
        while len(line) > PIECE:
            out, now, line = [*out, *([now] if now else []), line[:PIECE]], "", line[PIECE:]
        if len(now) + len(line) > PIECE:
            out, now = [*out, now], ""
        now = f"{now}\n{line}".strip()
    return [p for p in [*out, now] if p][:PIECES]

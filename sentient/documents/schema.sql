-- What is known about the user's documents. The files stay where they are; their words lie in a file of their own
-- (private/documents.db), which can be made again at any time. Idempotent.

CREATE TABLE IF NOT EXISTS documents (
    id          TEXT PRIMARY KEY,
    name        TEXT NOT NULL,                  -- its file name now, or the last one
    kind        TEXT NOT NULL,                  -- .pdf, .docx, ...
    hash        TEXT NOT NULL,                  -- of its newest version
    state       TEXT NOT NULL DEFAULT 'new',    -- new | read | picture | unreadable | kept_out
    why         TEXT NOT NULL DEFAULT '',
    first_seen  TEXT NOT NULL,
    read_hash   TEXT NOT NULL DEFAULT '',       -- the version whose words are known
    deep_hash   TEXT NOT NULL DEFAULT '',       -- the version the local model read
    deep_tries  INTEGER NOT NULL DEFAULT 0,
    asked_at    TEXT                            -- the user sent it from the phone: read it first, and say what it is
);
CREATE INDEX IF NOT EXISTS idx_documents_hash ON documents(hash);
CREATE TABLE IF NOT EXISTS document_versions (doc TEXT NOT NULL, hash TEXT NOT NULL, size INTEGER NOT NULL, seen_at TEXT NOT NULL, PRIMARY KEY (doc, hash));
CREATE INDEX IF NOT EXISTS idx_document_versions_hash ON document_versions(hash);
CREATE TABLE IF NOT EXISTS document_places (
    path TEXT PRIMARY KEY, doc TEXT NOT NULL, hash TEXT NOT NULL, size INTEGER NOT NULL, mtime_ns INTEGER NOT NULL, inode INTEGER NOT NULL, seen_at TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT ''               -- "": this computer | phone | drive; the path begins with it then
);
CREATE INDEX IF NOT EXISTS idx_document_places_doc ON document_places(doc);
CREATE TABLE IF NOT EXISTS document_history (
    id INTEGER PRIMARY KEY, doc TEXT NOT NULL, at TEXT NOT NULL,
    what TEXT NOT NULL,                          -- found | moved | copied | changed | gone | back
    detail TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_document_history_doc ON document_history(doc);

-- One row for each thing known about a document. A newer value ends the older one, which stays as history.
CREATE TABLE IF NOT EXISTS document_fields (
    id INTEGER PRIMARY KEY, doc TEXT NOT NULL, name TEXT NOT NULL, value TEXT NOT NULL,
    origin TEXT NOT NULL,                        -- guess | source: a rule read it there | model: the local model, checked against the text | user
    quote TEXT NOT NULL DEFAULT '', at TEXT NOT NULL, ended_at TEXT,
    hash TEXT NOT NULL DEFAULT ''                -- the newest version it was found in; "" for the user's word
);
CREATE INDEX IF NOT EXISTS idx_document_fields_doc ON document_fields(doc, name) WHERE ended_at IS NULL;
CREATE INDEX IF NOT EXISTS idx_document_fields_value ON document_fields(name, value) WHERE ended_at IS NULL;

-- People, organisations, products and other things that documents, mails and duties are about.
CREATE TABLE IF NOT EXISTS things (
    id TEXT PRIMARY KEY, kind TEXT NOT NULL,     -- person | organisation | product | project | place | event
    name TEXT NOT NULL, fold TEXT NOT NULL, origin TEXT NOT NULL, at TEXT NOT NULL, merged_into TEXT,
    form TEXT NOT NULL DEFAULT ''                -- legal form and country, apart from the name: Orion GmbH is not Orion AG
);
CREATE INDEX IF NOT EXISTS idx_things_fold ON things(kind, fold);
-- A tie between two of them: "document:<id>", "thing:<id>", "duty:<key>", "mail:<conversation>", "meeting:<file>", "project:<name>", "commit:<project>@<hash>".
CREATE TABLE IF NOT EXISTS links (
    id INTEGER PRIMARY KEY, a TEXT NOT NULL, b TEXT NOT NULL, relation TEXT NOT NULL,
    origin TEXT NOT NULL,                        -- source | model | user | maybe: a suggestion that counts only once the user says so
    why TEXT NOT NULL DEFAULT '', at TEXT NOT NULL, ended_at TEXT, ended_by TEXT
);
CREATE INDEX IF NOT EXISTS idx_links_a ON links(a) WHERE ended_at IS NULL;
CREATE INDEX IF NOT EXISTS idx_links_b ON links(b) WHERE ended_at IS NULL;
-- What a tie rests on: "field:sender", "number:<which one>", "project:folder", "words", "user". It holds while one of them does.
CREATE TABLE IF NOT EXISTS link_grounds (
    link INTEGER NOT NULL, ground TEXT NOT NULL, origin TEXT NOT NULL, why TEXT NOT NULL DEFAULT '', at TEXT NOT NULL, ended_at TEXT, PRIMARY KEY (link, ground)
);

CREATE TABLE IF NOT EXISTS document_collections (name TEXT PRIMARY KEY, wanted TEXT NOT NULL, at TEXT NOT NULL);

-- Every move and rename: written before it is done, kept after it is undone.
CREATE TABLE IF NOT EXISTS file_plans (id TEXT PRIMARY KEY, title TEXT NOT NULL, at TEXT NOT NULL, state TEXT NOT NULL, done_at TEXT, undone_at TEXT);
CREATE TABLE IF NOT EXISTS file_moves (
    id INTEGER PRIMARY KEY, plan TEXT NOT NULL, doc TEXT NOT NULL, source TEXT NOT NULL, target TEXT NOT NULL, hash TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'planned',       -- planned | doing | done | undoing | undone | failed
    error TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_file_moves_plan ON file_moves(plan);

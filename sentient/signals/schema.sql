-- Owned by sentient.signals. Loaded by Store.open() after the core schema. Idempotent.

-- What local rules noticed. ``private`` rows never go to a model: they may hold mail, page titles or client names.
CREATE TABLE IF NOT EXISTS signals (
    key         TEXT PRIMARY KEY,         -- the same thing keeps its key: a mail thread, a session, a dated line
    kind        TEXT NOT NULL,
    source      TEXT NOT NULL,
    project     TEXT NOT NULL DEFAULT '',
    text        TEXT NOT NULL,
    private     INTEGER NOT NULL,
    value       REAL NOT NULL,            -- how much the rules think it helps to hear this now, 0 to 1
    mark        TEXT NOT NULL,            -- changes when something new happened to it
    due_at      TEXT,
    first_seen  TEXT NOT NULL,
    last_seen   TEXT NOT NULL,
    told_mark   TEXT,                     -- the mark it was told with; NULL: never told
    told_at     TEXT,
    closed_at   TEXT,                     -- gone at its source
    missed      TEXT                      -- why this looks like something that should have been told
);

-- What the local model decided, once for each version of a signal. In the user's language, never the source's own text.
CREATE TABLE IF NOT EXISTS signal_verdicts (
    key         TEXT NOT NULL,
    mark        TEXT NOT NULL,
    needs_user  INTEGER NOT NULL,
    action      TEXT NOT NULL,
    summary     TEXT NOT NULL,
    deadline    TEXT NOT NULL,
    at          TEXT NOT NULL,
    PRIMARY KEY (key, mark)
);

CREATE TABLE IF NOT EXISTS signal_counts (
    day     TEXT NOT NULL,
    name    TEXT NOT NULL,
    n       INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (day, name)
);

CREATE TABLE IF NOT EXISTS resource_samples (
    at              TEXT PRIMARY KEY,
    cpu_seconds     REAL,                 -- used by the engine since it started
    memory_mb       REAL,
    model_cpu_seconds REAL,               -- the local model server, since it started
    model_memory_mb REAL,
    gpu_memory_mb   REAL                  -- what a local model holds on the graphics card
);

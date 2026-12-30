-- Owned by sentient.signals. Loaded by Store.open() after the core schema. Idempotent.

-- What is open: things a source states by itself, and duties a model on this computer found in conversations and notes.
-- ``private`` rows never go to a model elsewhere: they come from mail, the browser or projects that aren't shared.
-- A row is closed only by proof (``closed_as``, ``proof``). One that merely isn't seen any more stays open: see last_seen.
CREATE TABLE IF NOT EXISTS signals (
    key         TEXT PRIMARY KEY,         -- the same thing keeps its key: one side of a conversation, a note's line, a task
    kind        TEXT NOT NULL,
    source      TEXT NOT NULL,
    project     TEXT NOT NULL DEFAULT '',
    text        TEXT NOT NULL,
    private     INTEGER NOT NULL,
    value       REAL NOT NULL,            -- how much it helps to hear this now, 0 to 1
    mark        TEXT NOT NULL,            -- changes when something new happened to it
    due_at      TEXT,
    first_seen  TEXT NOT NULL,            -- when Sentient learned it
    last_seen   TEXT NOT NULL,
    told_mark   TEXT,                     -- the mark it was told with; NULL: never told
    told_at     TEXT,
    closed_at   TEXT,
    missed      TEXT,                     -- why this looks like something that should have been told
    owner       TEXT NOT NULL DEFAULT 'me',   -- me: the user has to act | them: somebody else has to
    person      TEXT NOT NULL DEFAULT '',     -- the other side
    address     TEXT NOT NULL DEFAULT '',
    quote       TEXT NOT NULL DEFAULT '',     -- the sentence it rests on
    since       TEXT,                     -- when it was said: what it holds from
    next_check  TEXT,                     -- when it is worth a word next; NULL: not by itself
    done_when   TEXT NOT NULL DEFAULT '',     -- what proves it: reply | their_reply | report | source
    closed_as   TEXT,                     -- done | dropped | gone (its source no longer asks for it)
    proof       TEXT,
    fields      TEXT NOT NULL DEFAULT '{}',   -- JSON: names and numbers for the notice
    vector      BLOB                      -- its meaning, to compare later events with
);

-- What was read already, once for each version, and what came of it: earlier states stay here as history.
CREATE TABLE IF NOT EXISTS signal_verdicts (
    key         TEXT NOT NULL,            -- a conversation, line:<hash> or event:<ref>
    mark        TEXT NOT NULL,
    said        TEXT NOT NULL,            -- JSON
    at          TEXT NOT NULL,
    PRIMARY KEY (key, mark)
);

-- Later events that are about an open duty, and how far each shows it has come. A step is not the end.
CREATE TABLE IF NOT EXISTS signal_evidence (
    key         TEXT NOT NULL,
    ref         TEXT NOT NULL,            -- where it was found: commit:<id>, mail:<id>, line:<hash>, session:<id>
    source      TEXT NOT NULL,
    at          TEXT NOT NULL,
    stage       TEXT NOT NULL,            -- planned | built | tested | committed | live | told | none
    line        TEXT NOT NULL,
    private     INTEGER NOT NULL,
    PRIMARY KEY (key, ref)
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

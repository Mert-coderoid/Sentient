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
    vector      BLOB,                     -- its meaning, to compare later events with
    postponed_to TEXT,                    -- the user wants to hear of it again then
    matched_at  TEXT                      -- when the events known before it were searched for it; NULL: not yet
);

-- What waits for the local model. It stays until it was read, however long ago it was written; what its source took back
-- goes. A conversation is read from its source again, so only a note's line, which can move on, keeps its text here.
CREATE TABLE IF NOT EXISTS signal_waiting (
    key         TEXT PRIMARY KEY,         -- a conversation or line:<hash>
    source      TEXT NOT NULL,
    mark        TEXT NOT NULL,
    since       TEXT NOT NULL,            -- when it began to wait
    written     TEXT NOT NULL,            -- when it was said
    tries       INTEGER NOT NULL DEFAULT 0,
    tried_at    TEXT,
    item        TEXT                      -- JSON, for a line
);

-- Things that happened, kept for a month so that a duty learned later still finds what was done about it.
CREATE TABLE IF NOT EXISTS signal_events (
    ref         TEXT PRIMARY KEY,
    source      TEXT NOT NULL,
    project     TEXT NOT NULL,
    private     INTEGER NOT NULL,
    at          TEXT NOT NULL,
    text        TEXT NOT NULL,            -- shortened, without secrets
    stage       TEXT NOT NULL,
    address     TEXT NOT NULL,
    mine        INTEGER NOT NULL,
    vector      BLOB,
    first_seen  TEXT NOT NULL,
    checked_at  TEXT                      -- when it was compared with the duties open then; NULL: it waits
);

-- What was read already, once for each version, and what came of it: earlier states stay here as history.
CREATE TABLE IF NOT EXISTS signal_verdicts (
    key         TEXT NOT NULL,            -- a conversation or line:<hash>
    mark        TEXT NOT NULL,
    said        TEXT NOT NULL,            -- JSON
    at          TEXT NOT NULL,
    source      TEXT NOT NULL DEFAULT '',
    waited_s    INTEGER,                  -- how long it had waited
    PRIMARY KEY (key, mark)
);

-- Every pair of a duty and an event that was looked at closely, also those found to be two matters. ``linked`` is what was
-- decided here, ``related`` what the user says about it: the user's word counts, and the two together show how often the
-- decision is right. A step is not the end.
CREATE TABLE IF NOT EXISTS signal_evidence (
    key         TEXT NOT NULL,
    ref         TEXT NOT NULL,            -- where it was found: commit:<id>, mail:<id>, line:<hash>, session:<id>
    source      TEXT NOT NULL,
    at          TEXT NOT NULL,
    stage       TEXT NOT NULL,            -- planned | built | tested | committed | live | told | none
    line        TEXT NOT NULL,
    private     INTEGER NOT NULL,
    linked      INTEGER NOT NULL DEFAULT 1,
    how         TEXT NOT NULL DEFAULT '',     -- number (a shared ticket or commit) | meaning
    score       REAL,                     -- likeness, when found by meaning
    judged_at   TEXT,
    closed      INTEGER NOT NULL DEFAULT 0,   -- 1: it ended the duty
    related     INTEGER,                  -- the user's word: 1 one matter, 0 two; NULL: not asked
    related_at  TEXT,
    PRIMARY KEY (key, ref)
);

-- Every time something was closed, by whom and on what proof. It outlives a reopening, so mistakes can be counted.
CREATE TABLE IF NOT EXISTS signal_closings (
    id          INTEGER PRIMARY KEY,
    key         TEXT NOT NULL,
    at          TEXT NOT NULL,
    how         TEXT NOT NULL,            -- done | dropped | gone
    by          TEXT NOT NULL,            -- user | reply (a later message of the conversation) | link (another event) | session | memory | source
    ref         TEXT,                     -- the event, for a link
    shown_at    TEXT,                     -- when the message or event that proves it was written
    proof       TEXT NOT NULL,
    right       INTEGER,                  -- the user's word: 1 rightly closed, 0 wrongly; NULL: not answered
    right_at    TEXT,
    withdrawn   TEXT                      -- why it was taken back here: the same message leaves the thing open
);

-- What the last look of each day saw of each source: JSON, see ``readers.Cover``.
CREATE TABLE IF NOT EXISTS signal_coverage (
    day     TEXT NOT NULL,
    source  TEXT NOT NULL,
    at      TEXT NOT NULL,
    numbers TEXT NOT NULL,
    PRIMARY KEY (day, source)
);

-- How far each transcript of a coding assistant was read: see ``talks.Place``.
CREATE TABLE IF NOT EXISTS talk_places (
    session     TEXT PRIMARY KEY,
    path        TEXT NOT NULL,
    size        INTEGER NOT NULL,
    stamp       INTEGER NOT NULL,
    offset      INTEGER NOT NULL,
    anchor      TEXT NOT NULL,
    cwd         TEXT NOT NULL,
    before      TEXT NOT NULL,            -- the assistant's last words, shortened and without secrets
    at          TEXT NOT NULL,
    work        TEXT NOT NULL DEFAULT ''  -- the project the work went into, when it isn't the session's folder
);

-- Each message the user typed there, once, and what became of it. Its words aren't kept here.
CREATE TABLE IF NOT EXISTS talk_messages (
    id          TEXT PRIMARY KEY,
    session     TEXT NOT NULL,
    source      TEXT NOT NULL,
    at          TEXT NOT NULL,
    mark        TEXT NOT NULL,
    way         TEXT NOT NULL,
    sifted      TEXT NOT NULL DEFAULT '', -- why no model needs to see it
    judged_at   TEXT,                     -- read by the model on this computer
    picked_at   TEXT,                     -- found worth sorting there
    sent_at     TEXT,                     -- shown to the check-in's model
    kept_at     TEXT                      -- it became a memory or a duty, or one more source of one
);
CREATE INDEX IF NOT EXISTS idx_talk_messages_at ON talk_messages(at);

-- The user's meetings of the next two weeks, as their calendars gave them last, and those of the last month.
CREATE TABLE IF NOT EXISTS signal_meetings (
    id          TEXT PRIMARY KEY,
    start       TEXT NOT NULL,
    end         TEXT NOT NULL,
    all_day     INTEGER NOT NULL,
    title       TEXT NOT NULL,
    private     INTEGER NOT NULL,         -- marked so in the calendar: no model hears its title
    people      TEXT NOT NULL,
    mark        TEXT NOT NULL,
    first_seen  TEXT NOT NULL,
    prepared    TEXT                      -- the mark it was prepared for; 'nothing' and the mark when nothing was known
);
CREATE INDEX IF NOT EXISTS idx_signal_meetings_start ON signal_meetings(start);

-- The words of files that came with mail, each file once. The files themselves aren't kept.
CREATE TABLE IF NOT EXISTS signal_files (
    hash        TEXT PRIMARY KEY,
    kind        TEXT NOT NULL,
    size        INTEGER NOT NULL,
    why         TEXT NOT NULL,            -- why it has no text: kind | big | logo | broken | slow | unreadable
    text        TEXT NOT NULL,            -- shortened, without secrets
    ms          INTEGER NOT NULL,
    at          TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS signal_mail_files (
    mail        TEXT NOT NULL,
    hash        TEXT NOT NULL,            -- '': the mail was looked through
    name        TEXT NOT NULL,
    at          TEXT NOT NULL,
    PRIMARY KEY (mail, hash)
);

-- What the user and the model on this computer said about a private notice. Never read for anything else.
CREATE TABLE IF NOT EXISTS private_talks (
    id              INTEGER PRIMARY KEY,
    notification_id TEXT NOT NULL,
    role            TEXT NOT NULL,        -- user | assistant
    text            TEXT NOT NULL,
    at              TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_private_talks_notice ON private_talks(notification_id);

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

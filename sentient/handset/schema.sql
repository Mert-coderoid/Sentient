-- Owned by sentient.handset, in a file of its own (~/.sentient/private/phone.db), never in the main database: what hands
-- text to a model reads the main one. Idempotent.
CREATE TABLE IF NOT EXISTS phone_chats (
    id          TEXT PRIMARY KEY,
    app         TEXT NOT NULL,
    name        TEXT NOT NULL,
    is_group    INTEGER NOT NULL,
    password_at TEXT,                     -- when somebody last wrote about a password there: a short answer to it isn't kept
    address     TEXT NOT NULL DEFAULT ''  -- of a conversation of the phone's own store: end of the number, or the sender's name. Its ``id`` comes from it
);
CREATE TABLE IF NOT EXISTS phone_messages (
    id          INTEGER PRIMARY KEY,
    chat        TEXT NOT NULL REFERENCES phone_chats(id),
    who         TEXT NOT NULL,
    text        TEXT NOT NULL,            -- sifted and shortened before it gets here
    at          TEXT NOT NULL,            -- when it reached this computer
    late        INTEGER NOT NULL          -- 1: it was showing already when the phone came into reach, so it is older
);
CREATE INDEX IF NOT EXISTS idx_phone_messages ON phone_messages(chat, id);
CREATE TABLE IF NOT EXISTS phone_calls (
    id          INTEGER PRIMARY KEY,
    at          TEXT NOT NULL,
    number      TEXT NOT NULL,            -- digits; '' when only the name is known
    name        TEXT NOT NULL,
    app         TEXT NOT NULL,            -- '' for an ordinary call
    late        INTEGER NOT NULL,
    rang        INTEGER NOT NULL,         -- 1: the phone told of the call itself, 0: known from its notification only
    note        TEXT NOT NULL,            -- its notification, '' while there is none
    seen_at     TEXT,                     -- its notification was cleared on the phone
    settled_at  TEXT,
    settled_as  TEXT                      -- spoken: they called again and it was answered | returned, no_need: the user's word
);
CREATE INDEX IF NOT EXISTS idx_phone_calls ON phone_calls(at);
-- When nothing could come in. ``till`` NULL: still so.
CREATE TABLE IF NOT EXISTS phone_gaps (
    id          INTEGER PRIMARY KEY,
    since       TEXT NOT NULL,
    till        TEXT,
    why         TEXT NOT NULL             -- away: the phone was out of reach | off: Sentient or the computer was off or asleep
);
CREATE TABLE IF NOT EXISTS phone_dropped (
    day         TEXT NOT NULL,
    why         TEXT NOT NULL,            -- see sift.why_not
    n           INTEGER NOT NULL,
    PRIMARY KEY (day, why)
);
-- Every message of the phone's own store that was looked at, kept or not, so that it is looked at once.
CREATE TABLE IF NOT EXISTS phone_sms (
    id          TEXT PRIMARY KEY,
    chat        TEXT NOT NULL,
    at          TEXT NOT NULL,
    password    INTEGER NOT NULL          -- 1: about a password. A short answer to it isn't kept, whichever of the two arrives first
);

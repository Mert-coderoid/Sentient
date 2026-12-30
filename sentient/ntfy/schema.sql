-- Owned by sentient.ntfy. Loaded by Store.open() after the core schema. Idempotent.

-- When a suggestion last went to the phone: one that comes back later goes out again.
CREATE TABLE IF NOT EXISTS ntfy_sent (
    notification_id TEXT PRIMARY KEY,
    sent_at         TEXT NOT NULL
);

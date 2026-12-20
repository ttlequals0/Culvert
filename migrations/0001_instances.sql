-- One row per registered route token. Only hashes are stored.
-- Later migrations add the remaining columns (see docs/how-it-works.md) and the other tables.
CREATE TABLE instances (
    token_hash TEXT PRIMARY KEY CHECK (length(token_hash) = 64),
    secret_hash TEXT NOT NULL CHECK (length(secret_hash) = 64),
    registered_day TEXT NOT NULL,
    last_connected_day TEXT NOT NULL,
    tombstone INTEGER NOT NULL DEFAULT 0 CHECK (tombstone IN (0, 1))
) WITHOUT ROWID;

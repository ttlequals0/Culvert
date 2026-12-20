-- The rest of the `instances` columns (see docs/how-it-works.md), the `usage` table and the `bans` table.
-- Only hashes and counts are stored. Additive: 0001 is not edited.
ALTER TABLE instances ADD COLUMN last_ip_hash TEXT CHECK (last_ip_hash IS NULL OR length(last_ip_hash) = 64);
-- The network the instance registered from. Only the registration writes it, so moving later does not shrink the count.
ALTER TABLE instances ADD COLUMN registered_ip_hash TEXT CHECK (registered_ip_hash IS NULL OR length(registered_ip_hash) = 64);
ALTER TABLE instances ADD COLUMN streams_override INTEGER CHECK (streams_override IS NULL OR streams_override > 0);
ALTER TABLE instances ADD COLUMN daily_requests_override INTEGER CHECK (daily_requests_override IS NULL OR daily_requests_override > 0);
ALTER TABLE instances ADD COLUMN daily_bytes_override INTEGER CHECK (daily_bytes_override IS NULL OR daily_bytes_override > 0);
ALTER TABLE instances ADD COLUMN banned INTEGER NOT NULL DEFAULT 0 CHECK (banned IN (0, 1));
ALTER TABLE instances ADD COLUMN tombstoned_day TEXT;
-- Registrations from one network on one day.
CREATE INDEX instances_registered_network_day ON instances (registered_ip_hash, registered_day);
CREATE INDEX instances_seen_day ON instances (last_connected_day);

CREATE TABLE usage (
    token_hash TEXT NOT NULL CHECK (length(token_hash) = 64),
    day TEXT NOT NULL,
    requests INTEGER NOT NULL DEFAULT 0,
    bytes INTEGER NOT NULL DEFAULT 0,
    active_seconds INTEGER NOT NULL DEFAULT 0,
    peak_streams INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (token_hash, day)
) WITHOUT ROWID;
CREATE INDEX usage_day ON usage (day);

CREATE TABLE bans (
    kind TEXT NOT NULL CHECK (kind IN ('token', 'ip')),
    hash TEXT NOT NULL CHECK (length(hash) = 64),
    reason TEXT NOT NULL,
    banned_day TEXT NOT NULL,
    PRIMARY KEY (kind, hash)
) WITHOUT ROWID;

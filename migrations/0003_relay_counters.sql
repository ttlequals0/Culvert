-- Relay-wide counters with no instance in them: errors by class per day, and the operator
-- notices sent per hour. `window` is a day (YYYY-MM-DD) or an hour (YYYY-MM-DDTHH).
CREATE TABLE relay_counters (
    window TEXT NOT NULL,
    name TEXT NOT NULL,
    value INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (window, name)
) WITHOUT ROWID;

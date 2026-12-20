-- Relay-wide switches an operator sets through the admin API. One row per setting.
-- `kill_switch` is '1' while the runtime kill switch is on. No instance data is stored here.
CREATE TABLE relay_settings (
    name TEXT PRIMARY KEY,
    value TEXT NOT NULL
) WITHOUT ROWID;

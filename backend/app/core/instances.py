"""The D1 `instances` table: the Worker's lookup and the Durable Object's writes."""

from dataclasses import dataclass

from app.core.database import Database, Row

COLUMNS = (
    "token_hash, secret_hash, registered_day, last_connected_day, tombstone, banned, "
    "last_ip_hash, registered_ip_hash, streams_override, daily_requests_override, daily_bytes_override, tombstoned_day"
)
# An expired registration keeps no secret hash: a tombstone refuses every connect without one.
BLANK_HASH = "0" * 64


@dataclass(frozen=True)
class Instance:
    token_hash: str
    secret_hash: str
    registered_day: str
    last_connected_day: str
    tombstone: bool = False
    banned: bool = False
    last_ip_hash: str | None = None
    registered_ip_hash: str | None = None
    streams_override: int | None = None
    daily_requests_override: int | None = None
    daily_bytes_override: int | None = None
    tombstoned_day: str | None = None


def from_row(row: Row) -> Instance:
    return Instance(
        token_hash=row["token_hash"],
        secret_hash=row["secret_hash"],
        registered_day=row["registered_day"],
        last_connected_day=row["last_connected_day"],
        tombstone=bool(row["tombstone"]),
        banned=bool(row["banned"]),
        last_ip_hash=row["last_ip_hash"],
        registered_ip_hash=row["registered_ip_hash"],
        streams_override=row["streams_override"],
        daily_requests_override=row["daily_requests_override"],
        daily_bytes_override=row["daily_bytes_override"],
        tombstoned_day=row["tombstoned_day"],
    )


async def lookup(db: Database, token_hash: str) -> Instance | None:
    """Read one row by primary key. The only database call on the listener path."""
    row = await db.fetch_one(f"SELECT {COLUMNS} FROM instances WHERE token_hash = ?", [token_hash])
    return None if row is None else from_row(row)


KILL_SWITCH_NAME = "kill_switch"
# One row always comes back: the switch, then the instance columns, all NULL when no row matches.
LOOKUP_WITH_SWITCH_SQL = (
    f"SELECT (SELECT value FROM relay_settings WHERE name = '{KILL_SWITCH_NAME}') AS kill_switch, "
    + ", ".join(f"i.{name.strip()} AS {name.strip()}" for name in COLUMNS.split(","))
    + " FROM (SELECT 1) AS one LEFT JOIN instances AS i ON i.token_hash = ?"
)


async def lookup_with_switch(db: Database, token_hash: str) -> tuple[Instance | None, bool]:
    """The instance row and the runtime kill switch in one query, the Worker's only listener read."""
    row = await db.fetch_one(LOOKUP_WITH_SWITCH_SQL, [token_hash])
    if row is None:
        return None, False
    instance = None if row["token_hash"] is None else from_row(row)
    return instance, row["kill_switch"] == "1"


async def kill_switch_on(db: Database) -> bool:
    """The runtime kill switch alone, for a connect."""
    row = await db.fetch_one("SELECT value FROM relay_settings WHERE name = ?", [KILL_SWITCH_NAME])
    return row is not None and row["value"] == "1"


async def set_kill_switch(db: Database, enabled: bool) -> None:
    await db.execute(
        "INSERT INTO relay_settings (name, value) VALUES (?, ?) "
        "ON CONFLICT (name) DO UPDATE SET value = excluded.value",
        [KILL_SWITCH_NAME, "1" if enabled else "0"],
    )


async def register(
    db: Database,
    token_hash: str,
    secret_hash: str,
    day: str,
    ip_hash: str | None = None,
    limit: int | None = None,
) -> bool:
    """Write the row at first registration. True when it was written.

    False means the row already exists (left as it is) or the network is at its `limit` for the day.
    The count and the insert are one statement because SQLite runs a statement atomically, so
    concurrent registrations from one network cannot all pass the check. Without an `ip_hash`
    nothing is counted, so the limit does not apply.
    """
    row = await db.fetch_one(
        "INSERT INTO instances (token_hash, secret_hash, registered_day, last_connected_day, "
        "last_ip_hash, registered_ip_hash) SELECT ?, ?, ?, ?, ?, ? WHERE ? IS NULL OR "
        "(SELECT COUNT(*) FROM instances WHERE registered_ip_hash = ? AND registered_day = ?) < ? "
        "ON CONFLICT (token_hash) DO NOTHING RETURNING token_hash",
        [token_hash, secret_hash, day, day, ip_hash, ip_hash, ip_hash, ip_hash, day, limit],
    )
    return row is not None


async def touch(db: Database, token_hash: str, day: str, ip_hash: str | None = None) -> None:
    """Record the day of the latest connect and, when known, the network it came from."""
    await db.execute(
        "UPDATE instances SET last_connected_day = ?, last_ip_hash = COALESCE(?, last_ip_hash) "
        "WHERE token_hash = ?",
        [day, ip_hash, token_hash],
    )


async def set_secret_hash(db: Database, token_hash: str, secret_hash: str) -> None:
    """Replace the stored secret hash of one instance."""
    await db.execute(
        "UPDATE instances SET secret_hash = ? WHERE token_hash = ?", [secret_hash, token_hash]
    )


async def write_row(db: Database, row: Instance) -> None:
    """Write a whole row, replacing any that exists. Used to put back one that was lost.

    A healed row carries no `registered_ip_hash` (the object keeps only the last network), so it is
    not counted toward the registration limit. An existing row keeps the one it has, and a
    tombstoned row is never changed.
    """
    await db.execute(
        f"INSERT INTO instances ({COLUMNS}) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
        "ON CONFLICT (token_hash) DO UPDATE SET secret_hash = excluded.secret_hash, "
        "registered_day = excluded.registered_day, tombstone = excluded.tombstone, "
        "tombstoned_day = excluded.tombstoned_day WHERE instances.tombstone = 0",
        [
            row.token_hash,
            row.secret_hash,
            row.registered_day,
            row.last_connected_day,
            int(row.tombstone),
            int(row.banned),
            row.last_ip_hash,
            row.registered_ip_hash,
            row.streams_override,
            row.daily_requests_override,
            row.daily_bytes_override,
            row.tombstoned_day,
        ],
    )


async def tombstone(db: Database, token_hash: str, day: str) -> None:
    """Mark the address expired and drop what is no longer needed: the secret hash and the networks."""
    await db.execute(
        "UPDATE instances SET tombstone = 1, tombstoned_day = COALESCE(tombstoned_day, ?), "
        "secret_hash = ?, last_ip_hash = NULL, registered_ip_hash = NULL WHERE token_hash = ?",
        [day, BLANK_HASH, token_hash],
    )


async def delete_tombstone(db: Database, token_hash: str) -> None:
    await db.execute("DELETE FROM instances WHERE token_hash = ? AND tombstone = 1", [token_hash])


async def set_banned(db: Database, token_hash: str, banned: bool) -> None:
    await db.execute(
        "UPDATE instances SET banned = ? WHERE token_hash = ?", [int(banned), token_hash]
    )


async def set_overrides(
    db: Database,
    token_hash: str,
    streams: int | None,
    requests: int | None,
    nbytes: int | None,
) -> None:
    """Replace the three per-instance limit overrides. None clears one."""
    await db.execute(
        "UPDATE instances SET streams_override = ?, daily_requests_override = ?, "
        "daily_bytes_override = ? WHERE token_hash = ?",
        [streams, requests, nbytes, token_hash],
    )

"""The D1 `instances` table: the Worker's lookup and the Durable Object's writes."""

from dataclasses import dataclass

from app.core.database import Database, Row

COLUMNS = (
    "token_hash, secret_hash, registered_day, last_connected_day, tombstone, banned, "
    "last_ip_hash, streams_override, daily_requests_override, daily_bytes_override, tombstoned_day"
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
        streams_override=row["streams_override"],
        daily_requests_override=row["daily_requests_override"],
        daily_bytes_override=row["daily_bytes_override"],
        tombstoned_day=row["tombstoned_day"],
    )


async def lookup(db: Database, token_hash: str) -> Instance | None:
    """Read one row by primary key. The only database call on the listener path."""
    row = await db.fetch_one(f"SELECT {COLUMNS} FROM instances WHERE token_hash = ?", [token_hash])
    return None if row is None else from_row(row)


async def register(
    db: Database, token_hash: str, secret_hash: str, day: str, ip_hash: str | None = None
) -> None:
    """Write the row at first registration. An existing row is left as it is."""
    await db.execute(
        "INSERT INTO instances (token_hash, secret_hash, registered_day, last_connected_day, "
        "last_ip_hash) VALUES (?, ?, ?, ?, ?) ON CONFLICT (token_hash) DO NOTHING",
        [token_hash, secret_hash, day, day, ip_hash],
    )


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
    """Write a whole row, replacing any that exists. Used to put back one that was lost."""
    await db.execute(
        f"INSERT INTO instances ({COLUMNS}) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
        "ON CONFLICT (token_hash) DO UPDATE SET secret_hash = excluded.secret_hash, "
        "registered_day = excluded.registered_day, tombstone = excluded.tombstone, "
        "tombstoned_day = excluded.tombstoned_day",
        [
            row.token_hash,
            row.secret_hash,
            row.registered_day,
            row.last_connected_day,
            int(row.tombstone),
            int(row.banned),
            row.last_ip_hash,
            row.streams_override,
            row.daily_requests_override,
            row.daily_bytes_override,
            row.tombstoned_day,
        ],
    )


async def tombstone(db: Database, token_hash: str, day: str) -> None:
    """Mark the address expired and drop what is no longer needed: the secret hash and the network."""
    await db.execute(
        "UPDATE instances SET tombstone = 1, tombstoned_day = COALESCE(tombstoned_day, ?), "
        "secret_hash = ?, last_ip_hash = NULL WHERE token_hash = ?",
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


async def registrations_from(db: Database, ip_hash: str, day: str) -> int:
    """Instances registered on `day` whose latest connect came from this network."""
    row = await db.fetch_one(
        "SELECT COUNT(*) AS n FROM instances WHERE last_ip_hash = ? AND registered_day = ?",
        [ip_hash, day],
    )
    return 0 if row is None else int(row["n"])

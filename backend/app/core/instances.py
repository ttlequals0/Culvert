"""The D1 `instances` table: the Worker's lookup and the Durable Object's registration writes."""

from dataclasses import dataclass

from app.core.database import Database


@dataclass(frozen=True)
class Instance:
    token_hash: str
    secret_hash: str
    registered_day: str
    last_connected_day: str
    tombstone: bool


async def lookup(db: Database, token_hash: str) -> Instance | None:
    """Read one row by primary key. The only database call on the listener path."""
    row = await db.fetch_one(
        "SELECT token_hash, secret_hash, registered_day, last_connected_day, tombstone "
        "FROM instances WHERE token_hash = ?",
        [token_hash],
    )
    if row is None:
        return None
    return Instance(
        token_hash=row["token_hash"],
        secret_hash=row["secret_hash"],
        registered_day=row["registered_day"],
        last_connected_day=row["last_connected_day"],
        tombstone=bool(row["tombstone"]),
    )


async def register(db: Database, token_hash: str, secret_hash: str, day: str) -> None:
    """Write the row at first registration. An existing row is left as it is."""
    await db.execute(
        "INSERT INTO instances (token_hash, secret_hash, registered_day, last_connected_day) "
        "VALUES (?, ?, ?, ?) ON CONFLICT (token_hash) DO NOTHING",
        [token_hash, secret_hash, day, day],
    )


async def touch(db: Database, token_hash: str, day: str) -> None:
    """Record the day of the latest connect."""
    await db.execute(
        "UPDATE instances SET last_connected_day = ? WHERE token_hash = ?", [day, token_hash]
    )


async def set_secret_hash(db: Database, token_hash: str, secret_hash: str) -> None:
    """Replace the stored secret hash of one instance."""
    await db.execute(
        "UPDATE instances SET secret_hash = ? WHERE token_hash = ?", [secret_hash, token_hash]
    )

"""The D1 `bans` table: a banned token hash or a banned network hash, with a reason and a day."""

from enum import StrEnum

from app.core.database import Database, Row


class BanKind(StrEnum):
    TOKEN = "token"
    IP = "ip"


async def is_banned(db: Database, token_hash: str, ip_hash: str | None) -> bool:
    """True when the token hash, or the network hash when there is one, is on the list."""
    row = await db.fetch_one(
        "SELECT 1 AS hit FROM bans WHERE (kind = 'token' AND hash = ?) "
        "OR (kind = 'ip' AND hash = ?) LIMIT 1",
        [token_hash, ip_hash or ""],
    )
    return row is not None


async def token_banned(db: Database, token_hash: str) -> bool:
    row = await db.fetch_one(
        "SELECT 1 AS hit FROM bans WHERE kind = 'token' AND hash = ?", [token_hash]
    )
    return row is not None


async def add(db: Database, kind: BanKind, value: str, reason: str, day: str) -> None:
    """Ban a hash. A repeat updates the reason and keeps the first day."""
    await db.execute(
        "INSERT INTO bans (kind, hash, reason, banned_day) VALUES (?, ?, ?, ?) "
        "ON CONFLICT (kind, hash) DO UPDATE SET reason = excluded.reason",
        [kind.value, value, reason, day],
    )


async def remove(db: Database, kind: BanKind, value: str) -> bool:
    """Lift a ban. Returns False when there was none."""
    row = await db.fetch_one(
        "DELETE FROM bans WHERE kind = ? AND hash = ? RETURNING hash", [kind.value, value]
    )
    return row is not None


async def listing(db: Database, limit: int = 200) -> list[Row]:
    return await db.fetch_all(
        "SELECT kind, hash, reason, banned_day FROM bans ORDER BY banned_day DESC, hash LIMIT ?",
        [limit],
    )

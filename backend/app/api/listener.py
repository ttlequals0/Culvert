"""The Worker's decision for a listener request before any Durable Object is involved."""

from app.core import failures, instances
from app.core.database import Database
from app.core.identity import sha256_hex


async def resolve(db: Database, token: str) -> str | failures.Answer:
    """Return the token hash to hand off to, or the answer: 404 for no row, 410 for a tombstone."""
    token_hash = sha256_hex(token)
    row = await instances.lookup(db, token_hash)
    if row is None:
        return failures.NOT_FOUND
    if row.tombstone:
        return failures.EXPIRED
    return token_hash

"""The Worker's decision for a listener request before any Durable Object is involved."""

import time

from app.core import failures, instances
from app.core.database import Database
from app.core.identity import sha256_hex
from app.services.limits import limited_answer


async def resolve(db: Database, token: str, now: float | None = None) -> str | failures.Answer:
    """Return the token hash to hand off to, or the answer: 404 for no row, 410 for a tombstone."""
    token_hash = sha256_hex(token)
    row = await instances.lookup(db, token_hash)
    if row is None:
        return failures.NOT_FOUND
    if row.tombstone:
        return failures.EXPIRED
    if row.banned:
        return limited_answer(time.time() if now is None else now)
    return token_hash

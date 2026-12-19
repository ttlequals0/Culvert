"""Writes of an instance's usage to D1, one batch per flush."""

from app.core.counters import Flush
from app.core.database import Database, Statement

USAGE_SQL = (
    "INSERT INTO usage (token_hash, day, requests, bytes, active_seconds, peak_streams) "
    "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT (token_hash, day) DO UPDATE SET "
    "requests = requests + excluded.requests, bytes = bytes + excluded.bytes, "
    "active_seconds = active_seconds + excluded.active_seconds, "
    "peak_streams = MAX(peak_streams, excluded.peak_streams)"
)
COUNTER_SQL = (
    "INSERT INTO relay_counters (window, name, value) VALUES (?, ?, ?) "
    "ON CONFLICT (window, name) DO UPDATE SET value = value + excluded.value"
)


def statements(token_hash: str, flush: Flush) -> list[Statement]:
    out: list[Statement] = []
    for day, usage in flush.days.items():
        if usage.requests or usage.bytes or usage.active_s >= 1:
            row = [token_hash, day, usage.requests, usage.bytes, int(usage.active_s), usage.peak]
            out.append((USAGE_SQL, row))
        for error_class, count in sorted(usage.errors.items()):
            out.append((COUNTER_SQL, [day, f"error:{error_class}", count]))
    return out


async def write(db: Database, token_hash: str, flush: Flush) -> None:
    """Add a flush to the instance's rows for each day it covers, in one transaction."""
    if batch := statements(token_hash, flush):
        await db.batch(batch)

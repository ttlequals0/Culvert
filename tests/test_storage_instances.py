import asyncio
import sqlite3
from typing import Any

import pytest

from app.api.listener import resolve
from app.core import failures, instances
from app.core.database import SqliteDatabase
from app.core.identity import sha256_hex
from app.core.migrations import apply_migrations, split_statements
from app.core.storage import SqlKeyValue
from relay_harness import sql_runner

TOKEN = "c3" * 32
SECRET_HASH = sha256_hex("d4" * 32)


async def database() -> SqliteDatabase:
    db = SqliteDatabase()
    await apply_migrations(db)
    return db


def test_key_value_round_trip_and_overwrite() -> None:
    connection = sqlite3.connect(":memory:")
    connection.row_factory = sqlite3.Row
    store = SqlKeyValue(sql_runner(connection))
    assert store.get("a") is None
    store.put("a", "1")
    store.put("a", "2")
    assert store.get("a") == "2"
    again = SqlKeyValue(sql_runner(connection))  # a second wake reads the same table
    assert again.get("a") == "2"


def test_migration_creates_instances_with_only_hashes() -> None:
    async def run() -> list[str]:
        db = await database()
        rows: Any = db._connection.execute("PRAGMA table_info(instances)").fetchall()
        return [r["name"] for r in rows]

    assert asyncio.run(run()) == [
        "token_hash",
        "secret_hash",
        "registered_day",
        "last_connected_day",
        "tombstone",
        "last_ip_hash",
        "streams_override",
        "daily_requests_override",
        "daily_bytes_override",
        "banned",
        "tombstoned_day",
    ]


def test_register_then_lookup() -> None:
    async def run() -> instances.Instance | None:
        db = await database()
        await instances.register(db, sha256_hex(TOKEN), SECRET_HASH, "2026-12-19")
        return await instances.lookup(db, sha256_hex(TOKEN))

    row = asyncio.run(run())
    assert row == instances.Instance(
        sha256_hex(TOKEN), SECRET_HASH, "2026-12-19", "2026-12-19", False
    )


def test_register_does_not_overwrite_the_first() -> None:
    async def run() -> instances.Instance | None:
        db = await database()
        await instances.register(db, "a" * 64, SECRET_HASH, "2026-12-01")
        await instances.register(db, "a" * 64, "f" * 64, "2026-12-09")
        return await instances.lookup(db, "a" * 64)

    row = asyncio.run(run())
    assert row is not None
    assert (row.secret_hash, row.registered_day) == (SECRET_HASH, "2026-12-01")


def test_touch_moves_the_last_connected_day_only() -> None:
    async def run() -> instances.Instance | None:
        db = await database()
        await instances.register(db, "a" * 64, SECRET_HASH, "2026-12-01")
        await instances.touch(db, "a" * 64, "2026-12-05")
        return await instances.lookup(db, "a" * 64)

    row = asyncio.run(run())
    assert row is not None
    assert (row.registered_day, row.last_connected_day) == ("2026-12-01", "2026-12-05")


def test_resolve_answers_404_410_or_the_token_hash() -> None:
    async def run() -> tuple[object, object, object]:
        db = await database()
        unknown = await resolve(db, TOKEN)
        await instances.register(db, sha256_hex(TOKEN), SECRET_HASH, "2026-12-19")
        known = await resolve(db, TOKEN)
        await db.execute("UPDATE instances SET tombstone = 1")
        gone = await resolve(db, TOKEN)
        return unknown, known, gone

    unknown, known, gone = asyncio.run(run())
    assert unknown == failures.NOT_FOUND
    assert known == sha256_hex(TOKEN)
    assert gone == failures.EXPIRED


def test_resolve_is_one_query_by_primary_key() -> None:
    async def run() -> int:
        db = await database()
        before = db.queries
        await resolve(db, TOKEN)
        return db.queries - before

    assert asyncio.run(run()) == 1


def test_split_statements() -> None:
    assert split_statements("-- c\nSELECT 1;\n\nSELECT\n 2;\n") == ["SELECT 1;", "SELECT\n 2;"]


def test_split_statements_rejects_a_missing_terminator() -> None:
    with pytest.raises(ValueError):
        split_statements("SELECT 1")

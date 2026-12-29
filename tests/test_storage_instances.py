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
        "registered_ip_hash",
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


def test_resolve_answers_unknown_token_410_or_the_token_hash() -> None:
    async def run() -> tuple[object, object, object]:
        db = await database()
        unknown = await resolve(db, TOKEN)
        await instances.register(db, sha256_hex(TOKEN), SECRET_HASH, "2026-12-19")
        known = await resolve(db, TOKEN)
        await db.execute("UPDATE instances SET tombstone = 1")
        gone = await resolve(db, TOKEN)
        return unknown, known, gone

    unknown, known, gone = asyncio.run(run())
    assert unknown == failures.UNKNOWN_TOKEN
    assert known == sha256_hex(TOKEN)
    assert gone == failures.EXPIRED


def test_resolve_is_one_query_by_primary_key() -> None:
    async def run() -> int:
        db = await database()
        before = db.queries
        await resolve(db, TOKEN)
        return db.queries - before

    assert asyncio.run(run()) == 1


def test_resolve_is_one_query_whatever_the_token_or_the_switch() -> None:
    async def run() -> list[int]:
        db = await database()
        await instances.register(db, sha256_hex(TOKEN), SECRET_HASH, "2026-12-19")
        counts = []
        for switched in (False, True):
            await instances.set_kill_switch(db, switched)
            for token in (TOKEN, "e5" * 32):  # a registered token and an unknown one
                before = db.queries
                await resolve(db, token)
                counts.append(db.queries - before)
        return counts

    assert asyncio.run(run()) == [1, 1, 1, 1]


def test_the_switch_comes_back_with_the_row_and_without_one() -> None:
    async def run() -> list[tuple[bool, bool]]:
        db = await database()
        await instances.register(db, sha256_hex(TOKEN), SECRET_HASH, "2026-12-19")
        seen = []
        for switched in (False, True):
            await instances.set_kill_switch(db, switched)
            for token in (TOKEN, "e5" * 32):
                row, flag = await instances.lookup_with_switch(db, sha256_hex(token))
                seen.append((row is not None, flag))
        return seen

    assert asyncio.run(run()) == [(True, False), (False, False), (True, True), (False, True)]


def test_split_statements() -> None:
    assert split_statements("-- c\nSELECT 1;\n\nSELECT\n 2;\n") == ["SELECT 1;", "SELECT\n 2;"]


def test_split_statements_rejects_a_missing_terminator() -> None:
    with pytest.raises(ValueError):
        split_statements("SELECT 1")


NET_A = "a" * 64
NET_B = "b" * 64


async def register_n(
    db: SqliteDatabase, ip: str | None, count: int, limit: int, start: int = 0
) -> list[bool]:
    return [
        await instances.register(db, f"{start + n:064x}", SECRET_HASH, "2026-12-19", ip, limit)
        for n in range(count)
    ]


def test_the_atomic_registration_admits_exactly_the_limit() -> None:
    async def run() -> list[bool]:
        return await register_n(await database(), NET_A, 4, 3)

    assert asyncio.run(run()) == [True, True, True, False]


def test_an_existing_token_is_not_a_new_registration() -> None:
    async def run() -> tuple[bool, bool, str | None]:
        db = await database()
        await register_n(db, NET_A, 2, 2)
        again = await instances.register(db, f"{0:064x}", "f" * 64, "2026-12-19", NET_A, 2)
        other = await instances.register(db, f"{9:064x}", SECRET_HASH, "2026-12-19", NET_A, 2)
        row = await instances.lookup(db, f"{0:064x}")
        return again, other, row and row.secret_hash

    assert asyncio.run(run()) == (False, False, SECRET_HASH)


def test_moving_networks_does_not_free_the_registration_count() -> None:
    async def run() -> tuple[bool, list[bool]]:
        db = await database()
        assert await register_n(db, NET_A, 2, 2) == [True, True]
        for n in range(2):
            await instances.touch(db, f"{n:064x}", "2026-12-19", NET_B)
        row = await instances.lookup(db, f"{0:064x}")
        assert row and (row.last_ip_hash, row.registered_ip_hash) == (NET_B, NET_A)
        refused = await instances.register(db, f"{5:064x}", SECRET_HASH, "2026-12-19", NET_A, 2)
        return refused, await register_n(db, NET_B, 2, 2, start=20)

    assert asyncio.run(run()) == (False, [True, True])


def test_a_tombstone_blanks_the_registration_network() -> None:
    async def run() -> instances.Instance | None:
        db = await database()
        await register_n(db, NET_A, 1, 2)
        await instances.tombstone(db, f"{0:064x}", "2026-12-20")
        return await instances.lookup(db, f"{0:064x}")

    row = asyncio.run(run())
    assert row and (row.last_ip_hash, row.registered_ip_hash) == (None, None)


def test_a_healed_row_has_no_registration_network_and_is_not_counted() -> None:
    async def run() -> tuple[str | None, list[bool]]:
        db = await database()
        healed = instances.Instance(
            f"{7:064x}", SECRET_HASH, "2026-12-19", "2026-12-19", last_ip_hash=NET_A
        )
        await instances.write_row(db, healed)
        row = await instances.lookup(db, f"{7:064x}")
        return row and row.registered_ip_hash, await register_n(db, NET_A, 2, 2, start=20)

    assert asyncio.run(run()) == (None, [True, True])


def test_no_ip_hash_means_no_limit() -> None:
    async def run() -> list[bool]:
        return await register_n(await database(), None, 5, 1)

    assert asyncio.run(run()) == [True] * 5

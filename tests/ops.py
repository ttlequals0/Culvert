"""A test double for one instance's object and the D1 behind it, driven by a fake wall clock."""

import asyncio
import json
import sqlite3
from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

from rig import SECRET, TOKEN, connect_headers

from app.api.listener import resolve
from app.config import DEFAULT_QUOTAS, Secrets, Settings
from app.core.database import Params, Row, SqliteDatabase
from app.core.identity import sha256_hex
from app.core.migrations import apply_migrations
from app.core.relay_object import Opened, RelayCore
from app.core.storage import SqlKeyValue
from relay_harness import sql_runner

NOON = datetime(2026, 12, 19, 12, 0, tzinfo=UTC).timestamp()
DAY = 86400
IP_SECRET = "ip-secret-for-tests-0123456789-abcdef"
TOKEN_HASH = sha256_hex(TOKEN)
PRODUCTION = Settings(environment="production")
KEYED = Secrets(ip_hash_secret=IP_SECRET)


class FailingDatabase:
    """A database whose every call raises, as D1 does in an outage."""

    MESSAGE = "d1 said secret-detail-0123456789"

    def __init__(self) -> None:
        self.calls = 0

    async def fetch_one(self, sql: str, params: Params = ()) -> Row | None:
        self.calls += 1
        raise RuntimeError(self.MESSAGE)

    async def fetch_all(self, sql: str, params: Params = ()) -> list[Row]:
        self.calls += 1
        raise RuntimeError(self.MESSAGE)

    async def execute(self, sql: str, params: Params = ()) -> None:
        self.calls += 1
        raise RuntimeError(self.MESSAGE)

    async def batch(self, statements: Any) -> None:
        self.calls += 1
        raise RuntimeError(self.MESSAGE)


class Ops:
    """One D1, the object storage of one instance and a clock. `core()` is a fresh object."""

    def __init__(self, settings: Settings | None = None, secrets: Secrets | None = None) -> None:
        self.db = SqliteDatabase()
        self.settings = settings or Settings()
        self.secrets = secrets or Secrets()
        self.now = NOON
        self.kv = sqlite3.connect(":memory:")
        self.kv.row_factory = sqlite3.Row
        self.stores: dict[str, sqlite3.Connection] = {}

    def lose_object_storage(self) -> None:
        self.kv = sqlite3.connect(":memory:")
        self.kv.row_factory = sqlite3.Row

    @property
    def today(self) -> str:
        return datetime.fromtimestamp(self.now, UTC).strftime("%Y-%m-%d")

    def core(self) -> RelayCore:
        store = SqlKeyValue(sql_runner(self.kv))
        return RelayCore(store, self.db, self.settings, wall=lambda: self.now, secrets=self.secrets)

    async def connect(self, core: RelayCore, secret: str = SECRET, ip: str = "") -> Any:
        return await core.connect(connect_headers(secret), self.today, ip)

    async def listener(self) -> Any:
        return await resolve(self.db, TOKEN, self.now)

    async def rows(self, sql: str, *params: Any) -> list[dict[str, Any]]:
        return await self.db.fetch_all(sql, list(params))

    def dump(self) -> str:
        """Everything either store holds, as text."""
        out = [tuple(r) for r in self.kv.execute("SELECT * FROM kv")]
        for table in ("instances", "usage", "bans", "relay_counters"):
            out += [tuple(r) for r in self.db._connection.execute(f"SELECT * FROM {table}")]
        return json.dumps(out, default=str)


def with_quotas(settings: Settings, **changes: Any) -> Settings:
    return replace(settings, quotas=replace(DEFAULT_QUOTAS, **changes))


def run[T](ops: Ops, work: Callable[[], Awaitable[T]]) -> T:
    async def go() -> T:
        await apply_migrations(ops.db)
        return await work()

    return asyncio.run(go())


def open_get(core: RelayCore, sockets: bool = True) -> Opened | Any:
    return core.open_stream("GET", "/x", "", {}.get, "203.0.113.7", sockets)

"""Shared fixtures for tests of RelayCore: one storage pair, fresh objects over it."""

import asyncio
import json
import sqlite3
import time
from collections.abc import Awaitable, Callable
from typing import Any

from app.config import Settings
from app.core.database import Database, SqliteDatabase
from app.core.migrations import apply_migrations
from app.core.relay_object import Opened, RelayCore, SendText
from app.core.storage import KeyValue, SqlKeyValue
from relay_harness import sql_runner

TOKEN = "a1" * 32
SECRET = "b2" * 32
OTHER = "c3" * 32


def connect_headers(secret: str = SECRET, protocol: str = "1") -> dict[str, str]:
    return {
        "x-culvert-protocol": protocol,
        "x-culvert-token": TOKEN,
        "x-culvert-secret": secret,
        "user-agent": "MinusPod/0.0.0",
    }


class Rig:
    def __init__(self, settings: Settings | None = None) -> None:
        self.db = SqliteDatabase()
        self.connection = sqlite3.connect(":memory:")
        self.connection.row_factory = sqlite3.Row
        self.settings = settings or Settings()

    def store(self) -> KeyValue:
        return SqlKeyValue(sql_runner(self.connection))

    def core(
        self,
        clock: Callable[[], float] = time.monotonic,
        store: KeyValue | None = None,
        db: Database | None = None,
    ) -> RelayCore:
        """A fresh object over the same storage, as after a wake from hibernation."""
        return RelayCore(store or self.store(), db or self.db, self.settings, clock)


def run[T](rig: Rig, work: Callable[[], Awaitable[T]]) -> T:
    async def go() -> T:
        await apply_migrations(rig.db)
        return await work()

    return asyncio.run(go())


def texts(actions: list[Any]) -> list[dict[str, Any]]:
    return [json.loads(a.text) for a in actions if isinstance(a, SendText)]


def open_get(core: RelayCore, rest: str = "/x", sockets: bool = True) -> Opened:
    opened = core.open_stream("GET", rest, "", {"range": "bytes=0-1"}.get, "203.0.113.7", sockets)
    assert isinstance(opened, Opened)
    return opened


def res(core: RelayCore, sid: int, status: int = 200, **headers: str) -> list[Any]:
    frame = {"type": "res", "id": sid, "status": status, "headers": headers}
    return core.on_text(json.dumps(frame))

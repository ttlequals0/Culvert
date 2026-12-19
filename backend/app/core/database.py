"""The `Database` interface over D1 (Worker binding) and sqlite3 (tests). Plain SQL runs on both."""

import sqlite3
from collections.abc import Sequence
from typing import Any, Protocol

Row = dict[str, Any]
Params = Sequence[Any]


class Database(Protocol):
    """What the relay may ask of a database."""

    async def fetch_one(self, sql: str, params: Params = ()) -> Row | None: ...

    async def execute(self, sql: str, params: Params = ()) -> None: ...


def _to_py(value: Any) -> Any:
    """Convert a JavaScript proxy to its Python equivalent. Plain Python values pass through."""
    convert = getattr(value, "to_py", None)
    return convert() if callable(convert) else value


class D1Database:
    """A D1 binding. Only usable inside the Workers runtime."""

    def __init__(self, binding: Any) -> None:
        self._binding = binding

    def _statement(self, sql: str, params: Params) -> Any:
        statement = self._binding.prepare(sql)
        return statement.bind(*params) if params else statement

    async def fetch_one(self, sql: str, params: Params = ()) -> Row | None:
        found = _to_py(await self._statement(sql, params).first())
        return None if found is None else dict(found)

    async def execute(self, sql: str, params: Params = ()) -> None:
        await self._statement(sql, params).run()


class SqliteDatabase:
    """A sqlite3 connection behind the same interface. For tests and local tools."""

    def __init__(self, path: str = ":memory:") -> None:
        self._connection = sqlite3.connect(path)
        self._connection.row_factory = sqlite3.Row
        self.queries = 0

    async def fetch_one(self, sql: str, params: Params = ()) -> Row | None:
        self.queries += 1
        row = self._connection.execute(sql, tuple(params)).fetchone()
        return None if row is None else dict(row)

    async def execute(self, sql: str, params: Params = ()) -> None:
        self.queries += 1
        self._connection.execute(sql, tuple(params))
        self._connection.commit()

    def close(self) -> None:
        self._connection.close()

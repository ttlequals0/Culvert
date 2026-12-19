"""Key-value storage for one Durable Object, on the SQL its SQLite storage offers."""

from collections.abc import Callable, Sequence
from typing import Any, Protocol

Runner = Callable[[str, Sequence[Any]], list[dict[str, Any]]]


class KeyValue(Protocol):
    def get(self, key: str) -> str | None: ...

    def put(self, key: str, value: str) -> None: ...

    def delete_all(self) -> None: ...


class SqlKeyValue:
    """A key-value table. `run` executes one statement and returns its rows."""

    def __init__(self, run: Runner) -> None:
        self._run = run
        run("CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT NOT NULL)", [])

    def get(self, key: str) -> str | None:
        rows = self._run("SELECT value FROM kv WHERE key = ?", [key])
        return None if not rows else str(rows[0]["value"])

    def put(self, key: str, value: str) -> None:
        self._run(
            "INSERT INTO kv (key, value) VALUES (?, ?) "
            "ON CONFLICT (key) DO UPDATE SET value = excluded.value",
            [key, value],
        )

    def delete_all(self) -> None:
        self._run("DELETE FROM kv", [])

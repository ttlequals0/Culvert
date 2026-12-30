"""The listener requests waiting on the instance, keyed by socket epoch and stream id. Plain Python."""

import asyncio
import secrets
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any


@dataclass(eq=False)
class Pending:
    """One listener request: its head future, body writer, stall watcher and abort listener release."""

    epoch: int
    id: int
    head: asyncio.Future[Any]
    writer: Any = None
    release: Callable[[], None] | None = None
    watch: asyncio.Task[Any] | None = None
    watch_id: str | None = None
    ended: asyncio.Future[str] | None = None

    @property
    def key(self) -> tuple[int, int]:
        return (self.epoch, self.id)


class PendingTable:
    """Stream ids restart on every socket, so only (epoch, id) names a request."""

    def __init__(self) -> None:
        self._items: dict[tuple[int, int], Pending] = {}
        self._watched: dict[str, Pending] = {}

    def add(self, epoch: int, stream_id: int, head: asyncio.Future[Any]) -> Pending:
        item = Pending(epoch, stream_id, head)
        self._items[item.key] = item
        return item

    def get(self, epoch: int, stream_id: int) -> Pending | None:
        return self._items.get((epoch, stream_id))

    def is_live(self, item: Pending) -> bool:
        """True while `item` itself, not a later request with the same id, is the entry."""
        return self._items.get(item.key) is item

    def resolve_head(self, item: Pending, outcome: Any) -> bool:
        """Answer the waiting listener once. Returns False for a stale or already answered item."""
        if not self.is_live(item) or item.head.done():
            return False
        item.head.set_result(outcome)
        return True

    def watch(self, item: Pending) -> str:
        """Register `item` as a watched stream. Returns its opaque identity."""
        item.watch_id = secrets.token_hex(8)
        item.ended = item.head.get_loop().create_future()
        self._watched[item.watch_id] = item
        return item.watch_id

    def waiter(self, watch_id: str) -> asyncio.Future[str] | None:
        """The future that resolves with the ending of a live watched stream, else None."""
        item = self._watched.get(watch_id)
        return item.ended if item is not None else None

    def drop(self, item: Pending, outcome: str = "") -> Any:
        """Remove `item` if it is still the entry, answer its ended waiter with `outcome`, stop its watcher, run its release and return its writer."""
        if not self.is_live(item):
            return None
        del self._items[item.key]
        if item.watch_id is not None:
            del self._watched[item.watch_id]
            if item.ended is not None and not item.ended.done():
                item.ended.set_result(outcome)
        release, item.release = item.release, None
        if release is not None:
            release()
        watch, item.watch = item.watch, None
        if watch is not None and watch is not asyncio.current_task():
            watch.cancel()
        writer, item.writer = item.writer, None
        return writer

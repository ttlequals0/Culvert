"""One instance's usage counters: today's totals for its limits and what the next flush will write.

Counters live in memory while the object runs and are saved once per finished stream, so a
listener request costs one storage write. An object evicted mid-stream loses that stream's counts:
limits are best effort.
"""

import json
from dataclasses import dataclass, field
from typing import Any

from app.core.storage import KeyValue
from app.utils.clock import day_of

KEY_COUNTERS = "counters"


@dataclass
class DayUsage:
    """What one UTC day has added since the last flush."""

    requests: int = 0
    bytes: int = 0
    active_s: float = 0.0
    peak: int = 0
    errors: dict[str, int] = field(default_factory=dict)

    def empty(self) -> bool:
        return not (self.requests or self.bytes or self.active_s >= 1 or self.errors)


@dataclass
class Flush:
    """A snapshot to write to D1. `commit` removes it from the counters once D1 took it."""

    days: dict[str, DayUsage]


class Counters:
    def __init__(self, store: KeyValue) -> None:
        self._store = store
        self._loaded = False
        self.day = ""
        self.requests = 0
        self.bytes = 0
        self.pending: dict[str, DayUsage] = {}
        self._active_since: float | None = None
        self._open = 0

    def _load(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        raw = self._store.get(KEY_COUNTERS)
        if raw is None:
            return
        data: dict[str, Any] = json.loads(raw)
        self.day = data["day"]
        self.requests = data["requests"]
        self.bytes = data["bytes"]
        self.pending = {day: DayUsage(**usage) for day, usage in data["pending"].items()}

    def save(self) -> None:
        self._load()
        data = {
            "day": self.day,
            "requests": self.requests,
            "bytes": self.bytes,
            "pending": {day: usage.__dict__ for day, usage in self.pending.items()},
        }
        self._store.put(KEY_COUNTERS, json.dumps(data, separators=(",", ":")))

    def _today(self, now: float) -> DayUsage:
        """Roll the totals over at the day boundary and return today's pending counts."""
        self._load()
        today = day_of(now)
        if today != self.day:
            self.day, self.requests, self.bytes = today, 0, 0
        return self.pending.setdefault(today, DayUsage())

    def totals(self, now: float) -> tuple[int, int]:
        """Requests and bytes counted today."""
        self._today(now)
        return self.requests, self.bytes

    def request(self, now: float) -> None:
        usage = self._today(now)
        self.requests += 1
        usage.requests += 1

    def add_bytes(self, nbytes: int, now: float) -> None:
        usage = self._today(now)
        self.bytes += nbytes
        usage.bytes += nbytes

    def count_error(self, error_class: str, now: float) -> None:
        usage = self._today(now)
        usage.errors[error_class] = usage.errors.get(error_class, 0) + 1

    def streams_changed(self, open_streams: int, now: float) -> None:
        """Track peak concurrency and the time with at least one stream open."""
        usage = self._today(now)
        self._open = open_streams
        usage.peak = max(usage.peak, open_streams)
        if open_streams > 0 and self._active_since is None:
            self._active_since = now
        elif open_streams == 0 and self._active_since is not None:
            usage.active_s += max(0.0, now - self._active_since)
            self._active_since = None

    def over(self, daily_requests: int, daily_bytes: int, now: float) -> bool:
        requests, nbytes = self.totals(now)
        return requests >= daily_requests or nbytes >= daily_bytes

    def has_pending(self) -> bool:
        self._load()
        return any(not usage.empty() for usage in self.pending.values())

    def take(self, now: float) -> Flush | None:
        """Close the open stretch of active time and copy out what is waiting, or None."""
        usage = self._today(now)
        if self._active_since is not None:
            usage.active_s += max(0.0, now - self._active_since)
            self._active_since = now
        days = {
            day: DayUsage(u.requests, u.bytes, float(int(u.active_s)), u.peak, dict(u.errors))
            for day, u in self.pending.items()
            if not u.empty()
        }
        return Flush(days) if days else None

    def commit(self, flush: Flush) -> None:
        """Remove what a flush wrote. Counts added while it ran stay for the next one."""
        for day, sent in flush.days.items():
            usage = self.pending.get(day)
            if usage is None:
                continue
            usage.requests -= sent.requests
            usage.bytes -= sent.bytes
            usage.active_s -= sent.active_s
            usage.peak = self._open
            for name, count in sent.errors.items():
                usage.errors[name] = usage.errors.get(name, 0) - count
                if usage.errors[name] <= 0:
                    del usage.errors[name]
        self.pending = {
            day: u for day, u in self.pending.items() if not u.empty() or day == self.day
        }
        self.save()

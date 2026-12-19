"""One alarm slot, three jobs: the usage flush, the daily D1 check and idle expiry.

Each job keeps a due time. The object's single alarm is set to the earliest one and, when it fires,
every job that is due runs. Times are epoch seconds. Plain Python, so a fake clock drives it.
"""

import json
from dataclasses import dataclass
from enum import StrEnum

from app.core.storage import KeyValue

KEY_SCHEDULE = "schedule"


class Job(StrEnum):
    FLUSH = "flush"
    CHECK = "check"
    EXPIRE = "expire"
    PURGE = "purge"


# Order within one alarm: write usage, heal the row, then expire, so an expiry flushes first.
ORDER = (Job.FLUSH, Job.CHECK, Job.EXPIRE, Job.PURGE)


@dataclass
class Schedule:
    due: dict[Job, float]

    @classmethod
    def load(cls, store: KeyValue) -> Schedule:
        raw = store.get(KEY_SCHEDULE)
        data = json.loads(raw) if raw else {}
        return cls({Job(name): float(at) for name, at in data.items()})

    def save(self, store: KeyValue) -> None:
        store.put(KEY_SCHEDULE, json.dumps({job.value: at for job, at in self.due.items()}))

    def set(self, job: Job, at: float) -> None:
        self.due[job] = at

    def set_if_absent(self, job: Job, at: float) -> None:
        self.due.setdefault(job, at)

    def clear(self, job: Job) -> None:
        self.due.pop(job, None)

    def next_alarm(self) -> float | None:
        """When the alarm must fire next, or None when nothing is due."""
        return min(self.due.values(), default=None)

    def due_jobs(self, now: float) -> list[Job]:
        """The jobs due at `now`, in the order they run."""
        return [job for job in ORDER if job in self.due and self.due[job] <= now]

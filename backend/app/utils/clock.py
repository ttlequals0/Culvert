"""UTC day arithmetic on epoch seconds. Standard library only."""

from datetime import UTC, datetime

DAY_S = 86400


def day_of(epoch_s: float) -> str:
    """The UTC date of an epoch time, as YYYY-MM-DD."""
    return datetime.fromtimestamp(epoch_s, UTC).strftime("%Y-%m-%d")


def hour_of(epoch_s: float) -> str:
    """The UTC hour of an epoch time, as YYYY-MM-DDTHH."""
    return datetime.fromtimestamp(epoch_s, UTC).strftime("%Y-%m-%dT%H")


def seconds_to_next_day(epoch_s: float) -> int:
    """Whole seconds until the next UTC midnight, at least 1."""
    return max(1, DAY_S - int(epoch_s) % DAY_S)


def iso(epoch_s: float) -> str:
    return datetime.fromtimestamp(epoch_s, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def days_ago(day: str, days: int) -> str:
    """The date `days` before the given YYYY-MM-DD date."""
    base = datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=UTC)
    return datetime.fromtimestamp(base.timestamp() - days * DAY_S, UTC).strftime("%Y-%m-%d")

"""The only way the relay writes a log line. The fields are fixed, so none can carry a request detail."""

import json
from datetime import UTC, datetime


def hour_stamp(now: datetime) -> str:
    return (
        now.astimezone(UTC).replace(minute=0, second=0, microsecond=0).strftime("%Y-%m-%dT%H:00Z")
    )


def format_event(
    now: datetime, route_class: str, status: int, nbytes: int, error_class: str = ""
) -> str:
    fields = {
        "ts": hour_stamp(now),
        "route": route_class,
        "status": status,
        "bytes": nbytes,
        "error": error_class,
    }
    return json.dumps(fields, separators=(",", ":"))


def log_event(route_class: str, status: int, nbytes: int = 0, error_class: str = "") -> None:
    print(format_event(datetime.now(UTC), route_class, status, nbytes, error_class))

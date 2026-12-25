"""The hourly trigger: drop old usage rows, then tell the operator how close the caps are.

Totals come from what the Durable Objects flushed to D1, so a figure can lag by up to a flush
interval and the request count leaves out requests the Worker answered alone (404, 410, 429).
"""

from dataclasses import dataclass
from math import ceil

from app.config import Caps, Secrets, Settings
from app.core.database import Database
from app.services import notifications
from app.services.notifications import Sender
from app.utils.clock import day_of, days_ago, hour_of

# The cron expression in wrangler.toml that runs `run_hourly`.
HOURLY_CRON = "7 * * * *"
# Durable Object duration is billed at a flat 128 MB.
GB_PER_OBJECT = 0.125
# Incoming WebSocket frames bill 20 to 1 against Durable Object requests.
FRAMES_PER_REQUEST = 20

USAGE_TOTALS_SQL = (
    "SELECT COALESCE(SUM(requests), 0) AS requests, COALESCE(SUM(bytes), 0) AS bytes, "
    "COALESCE(SUM(active_seconds), 0) AS active_seconds, COUNT(*) AS instances "
    "FROM usage WHERE day = ?"
)
OVER_LIMIT_SQL = (
    "SELECT COUNT(*) AS n FROM usage u JOIN instances i ON i.token_hash = u.token_hash "
    "WHERE u.day = ? AND (u.requests >= COALESCE(i.daily_requests_override, ?) "
    "OR u.bytes >= COALESCE(i.daily_bytes_override, ?))"
)
REGISTERED_SQL = "SELECT COUNT(*) AS n FROM instances WHERE registered_day = ?"
CONNECTED_SQL = "SELECT COUNT(*) AS n FROM instances WHERE last_connected_day = ? AND tombstone = 0"
TOTAL_AND_CONNECTED_SQL = (
    "SELECT COUNT(*) AS total, COALESCE(SUM(last_connected_day = ?), 0) AS connected "
    "FROM instances WHERE tombstone = 0"
)


@dataclass(frozen=True)
class Totals:
    """Estimated use of each daily cap so far today, from the usage rows."""

    do_requests: int
    do_gb_s: float
    d1_writes: int
    worker_requests: int
    instances: int
    bytes: int


async def todays_totals(db: Database, settings: Settings, day: str) -> Totals:
    row = await db.fetch_one(USAGE_TOTALS_SQL, [day]) or {}
    requests, nbytes = int(row.get("requests", 0)), int(row.get("bytes", 0))
    seconds, instances = int(row.get("active_seconds", 0)), int(row.get("instances", 0))
    frames = nbytes // (settings.limits.chunk_bytes * FRAMES_PER_REQUEST)
    flushes = max(instances, ceil(seconds / settings.timing.flush_interval_s)) if instances else 0
    connected = await db.fetch_one(CONNECTED_SQL, [day])
    return Totals(
        do_requests=requests + frames,
        do_gb_s=seconds * GB_PER_OBJECT,
        d1_writes=flushes + (int(connected["n"]) if connected else 0),
        worker_requests=requests,
        instances=instances,
        bytes=nbytes,
    )


def cap_figures(totals: Totals, caps: Caps) -> list[tuple[str, float, int]]:
    return [
        ("durable_object_requests", totals.do_requests, caps.do_requests),
        ("durable_object_duration", totals.do_gb_s, caps.do_gb_s),
        ("d1_writes", totals.d1_writes, caps.d1_writes),
        ("worker_requests", totals.worker_requests, caps.worker_requests),
    ]


async def purge(db: Database, settings: Settings, now: float) -> None:
    """Drop usage rows and relay counters older than the retention period."""
    cutoff = days_ago(day_of(now), settings.retention.usage_retention_days)
    await db.execute("DELETE FROM usage WHERE day < ?", [cutoff])
    await db.execute("DELETE FROM relay_counters WHERE substr(window, 1, 10) < ?", [cutoff])


async def notify(
    db: Database, settings: Settings, secrets: Secrets, sender: Sender, now: float
) -> None:
    """Send an event for each cap, spike or limit that crossed a line since the last run."""
    if not notifications.enabled(secrets):
        return
    day, hour = day_of(now), hour_of(now)
    totals = await todays_totals(db, settings, day)
    caps = settings.caps

    async def send(event: str, fields: dict[str, object]) -> None:
        await notifications.send_limited(db, sender, secrets, event, fields, hour, now)

    for name, used, cap in cap_figures(totals, caps):
        percent = int(used * 100 / cap) if cap else 0
        level = "reached" if used >= cap else "warning" if percent >= caps.warn_percent else ""
        if level and await notifications.once(db, day, f"notice:{name}:{level}"):
            event = (
                notifications.EVENT_CAP_REACHED
                if level == "reached"
                else notifications.EVENT_CAP_WARNING
            )
            await send(
                event, {"cap": name, "used": round(used, 1), "limit": cap, "percent": percent}
            )
    registered = await db.fetch_one(REGISTERED_SQL, [day])
    count = int(registered["n"]) if registered else 0
    if count >= caps.registration_spike_per_day and await notifications.once(
        db, day, "notice:registration_spike"
    ):
        await send(
            notifications.EVENT_REGISTRATION_SPIKE,
            {"registrations_today": count, "threshold": caps.registration_spike_per_day},
        )
    quotas = settings.quotas
    over = await db.fetch_one(OVER_LIMIT_SQL, [day, quotas.daily_requests, quotas.daily_bytes])
    over_count = int(over["n"]) if over else 0
    if over_count and await notifications.raised(
        db, day, "notice:instances_over_limit", over_count
    ):
        await send(notifications.EVENT_INSTANCES_OVER_LIMIT, {"instances": over_count})


async def run_hourly(
    db: Database, settings: Settings, secrets: Secrets, sender: Sender, now: float
) -> None:
    """The hourly job. Each part is independent, so one failing does not stop the other."""
    try:
        await purge(db, settings, now)
    finally:
        await notify(db, settings, secrets, sender, now)

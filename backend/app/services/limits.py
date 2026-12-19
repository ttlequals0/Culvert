"""Per-instance limits: the Worker defaults, an instance's overrides and the registration limit."""

from dataclasses import dataclass

from app.config import Settings
from app.core import failures, instances
from app.core.database import Database
from app.utils.clock import seconds_to_next_day


@dataclass(frozen=True)
class Overrides:
    """Per-instance values that replace the defaults. None keeps the default."""

    streams: int | None = None
    requests: int | None = None
    bytes: int | None = None


@dataclass(frozen=True)
class Effective:
    max_streams: int
    daily_requests: int
    daily_bytes: int


def effective(settings: Settings, overrides: Overrides) -> Effective:
    """The limits in force for one instance."""
    return Effective(
        max_streams=overrides.streams or settings.limits.max_streams,
        daily_requests=overrides.requests or settings.quotas.daily_requests,
        daily_bytes=overrides.bytes or settings.quotas.daily_bytes,
    )


def limited_answer(now: float) -> failures.Answer:
    """429 `limited` with Retry-After set to the seconds left in the UTC day."""
    return failures.limited_until(seconds_to_next_day(now))


async def registration_allowed(db: Database, settings: Settings, ip_hash: str, day: str) -> bool:
    """False once a network has registered its share of instances today."""
    limit = settings.quotas.registrations_per_ip_day
    return await instances.registrations_from(db, ip_hash, day) < limit

"""Defaults agreed in docs/design.md. A deployment overrides them with Worker vars."""

from collections.abc import Callable
from dataclasses import dataclass, replace

PROTOCOL_VERSION = 1

# Identity: lengths in lowercase hex characters.
ROUTE_TOKEN_HEX_LEN = 64
INSTANCE_SECRET_HEX_LEN = 64
SLUG_HASH_HEX_LEN = 16

KIB = 1024
MIB = 1024 * KIB


@dataclass(frozen=True)
class Limits:
    """Per-instance limits the relay reports in its `ready` frame."""

    max_streams: int = 8
    chunk_bytes: int = 256 * KIB
    window_bytes: int = 4 * MIB
    ack_every_bytes: int = 1 * MIB
    response_head_timeout_s: int = 30
    stall_timeout_s: int = 60

    def __post_init__(self) -> None:
        if self.chunk_bytes > self.window_bytes:
            raise ValueError("CHUNK_BYTES must not exceed WINDOW_BYTES")
        if self.ack_every_bytes > self.window_bytes:
            raise ValueError("ACK_EVERY_BYTES must not exceed WINDOW_BYTES")


@dataclass(frozen=True)
class Retention:
    """Cleanup periods in days. None keeps the record until it is removed by hand."""

    idle_expiry_days: int = 90
    usage_retention_days: int = 30
    tombstone_retention_days: int | None = None


DEFAULT_LIMITS = Limits()
DEFAULT_RETENTION = Retention()


@dataclass(frozen=True)
class Settings:
    """What a deployment sets with Worker vars."""

    environment: str = "development"
    limits: Limits = DEFAULT_LIMITS
    retention: Retention = DEFAULT_RETENTION


# Worker var name, mapped to the field it sets.
LIMIT_VARS = {
    "MAX_STREAMS": "max_streams",
    "CHUNK_BYTES": "chunk_bytes",
    "WINDOW_BYTES": "window_bytes",
    "ACK_EVERY_BYTES": "ack_every_bytes",
    "RESPONSE_HEAD_TIMEOUT_S": "response_head_timeout_s",
    "STALL_TIMEOUT_S": "stall_timeout_s",
}
RETENTION_VARS = {
    "IDLE_EXPIRY_DAYS": "idle_expiry_days",
    "USAGE_RETENTION_DAYS": "usage_retention_days",
    "TOMBSTONE_RETENTION_DAYS": "tombstone_retention_days",
}


def _int_var(value: object) -> int | None:
    """A var as a positive int, or None when unset or not a positive whole number."""
    if value is None or isinstance(value, bool):
        return None
    try:
        number = int(str(value).strip())
    except ValueError:
        return None
    return number if number > 0 else None


def settings_from_vars(get: Callable[[str], object]) -> Settings:
    """Build settings from a var lookup. Unset or invalid vars keep the default."""
    limits = {
        field: number
        for name, field in LIMIT_VARS.items()
        if (number := _int_var(get(name))) is not None
    }
    retention = {
        field: number
        for name, field in RETENTION_VARS.items()
        if (number := _int_var(get(name))) is not None
    }
    environment = get("ENVIRONMENT")
    return Settings(
        environment=environment if isinstance(environment, str) and environment else "development",
        limits=replace(DEFAULT_LIMITS, **limits),
        retention=replace(DEFAULT_RETENTION, **retention),
    )

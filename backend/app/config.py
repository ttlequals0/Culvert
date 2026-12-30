"""Defaults documented in docs/environment-variables.md. A deployment overrides them with Worker vars."""

from collections.abc import Callable
from dataclasses import dataclass, field, replace

PROTOCOL_VERSION = 1

# Identity: lengths in lowercase hex characters.
ROUTE_TOKEN_HEX_LEN = 64
INSTANCE_SECRET_HEX_LEN = 64
SLUG_HASH_HEX_LEN = 16

KIB = 1024
MIB = 1024 * KIB

# A response with a body above this size, or of unknown size, is watched by the Worker (see app.api.listener).
WATCH_MIN_BYTES = 1 * MIB


@dataclass(frozen=True)
class Limits:
    """Per-instance limits the relay reports in its `ready` frame."""

    max_streams: int = 8
    chunk_bytes: int = 256 * KIB
    window_bytes: int = 4 * MIB
    ack_every_bytes: int = 1 * MIB
    response_head_timeout_s: int = 30
    stall_timeout_s: int = 60
    min_drain_bytes: int = 65536
    stream_max_seconds: int = 21600
    text_frame_bytes: int = 64 * KIB
    wasted_frames_per_hour: int = 200
    rotations_per_socket: int = 5
    heartbeat_interval_s: int = 20
    heartbeat_stale_after_s: int = 60

    def __post_init__(self) -> None:
        if self.chunk_bytes > self.window_bytes:
            raise ValueError("CHUNK_BYTES must not exceed WINDOW_BYTES")
        if self.ack_every_bytes > self.window_bytes:
            raise ValueError("ACK_EVERY_BYTES must not exceed WINDOW_BYTES")
        if self.heartbeat_stale_after_s <= self.heartbeat_interval_s:
            raise ValueError("HEARTBEAT_STALE_AFTER_S must exceed HEARTBEAT_INTERVAL_S")


@dataclass(frozen=True)
class Retention:
    """Cleanup periods in days. None keeps the record until it is removed by hand."""

    idle_expiry_days: int = 90
    usage_retention_days: int = 30
    tombstone_retention_days: int | None = None
    # Overrides the idle period in seconds. For local runs that need to see an expiry.
    idle_expiry_seconds: int | None = None

    @property
    def idle_expiry_s(self) -> int:
        return self.idle_expiry_seconds or self.idle_expiry_days * 86400


@dataclass(frozen=True)
class Quotas:
    """Per-instance daily thresholds and the registration limit. Provisional until the load test."""

    daily_requests: int = 10000
    daily_bytes: int = 5 * 1024 * MIB
    registrations_per_ip_day: int = 5
    kill_switch: bool = False
    # Retry-After for a refusal by the kill switch: short, so clients return soon after it is cleared.
    kill_switch_retry_s: int = 900


@dataclass(frozen=True)
class Timing:
    """How often an instance's alarm does each job, in seconds."""

    flush_interval_s: int = 3600
    check_interval_s: int = 86400
    retry_s: int = 600


@dataclass(frozen=True)
class Caps:
    """Daily free-plan caps the operator notices watch. A paid plan sets its own."""

    do_requests: int = 100_000
    do_gb_s: int = 13_000
    d1_writes: int = 100_000
    worker_requests: int = 100_000
    warn_percent: int = 80
    registration_spike_per_day: int = 50


DEFAULT_LIMITS = Limits()
DEFAULT_RETENTION = Retention()
DEFAULT_QUOTAS = Quotas()
DEFAULT_TIMING = Timing()
DEFAULT_CAPS = Caps()


@dataclass(frozen=True)
class Settings:
    """What a deployment sets with Worker vars."""

    environment: str = "development"
    limits: Limits = DEFAULT_LIMITS
    retention: Retention = DEFAULT_RETENTION
    quotas: Quotas = DEFAULT_QUOTAS
    timing: Timing = DEFAULT_TIMING
    caps: Caps = DEFAULT_CAPS
    # Lets a local run of the production settings use plain http. Never set in a deployment.
    allow_http: bool = False

    @property
    def development(self) -> bool:
        return self.environment == "development"

    @property
    def production(self) -> bool:
        return self.environment == "production"


@dataclass(frozen=True)
class Secrets:
    """Worker secrets. Never part of Settings, so a settings value cannot leak one."""

    ip_hash_secret: str | None = field(default=None, repr=False)
    admin_token: str | None = field(default=None, repr=False)
    webhook_url: str | None = field(default=None, repr=False)
    webhook_secret: str | None = field(default=None, repr=False)


NO_SECRETS = Secrets()


# Worker var name, mapped to the field it sets.
LIMIT_VARS = {
    "MAX_STREAMS": "max_streams",
    "CHUNK_BYTES": "chunk_bytes",
    "WINDOW_BYTES": "window_bytes",
    "ACK_EVERY_BYTES": "ack_every_bytes",
    "RESPONSE_HEAD_TIMEOUT_S": "response_head_timeout_s",
    "STALL_TIMEOUT_S": "stall_timeout_s",
    "MIN_DRAIN_BYTES": "min_drain_bytes",
    "STREAM_MAX_SECONDS": "stream_max_seconds",
    "TEXT_FRAME_BYTES": "text_frame_bytes",
    "WASTED_FRAMES_PER_HOUR": "wasted_frames_per_hour",
    "ROTATIONS_PER_SOCKET": "rotations_per_socket",
    "HEARTBEAT_INTERVAL_S": "heartbeat_interval_s",
    "HEARTBEAT_STALE_AFTER_S": "heartbeat_stale_after_s",
}
RETENTION_VARS = {
    "IDLE_EXPIRY_DAYS": "idle_expiry_days",
    "USAGE_RETENTION_DAYS": "usage_retention_days",
    "TOMBSTONE_RETENTION_DAYS": "tombstone_retention_days",
    "IDLE_EXPIRY_SECONDS": "idle_expiry_seconds",
}
QUOTA_VARS = {
    "DAILY_REQUESTS": "daily_requests",
    "DAILY_BYTES": "daily_bytes",
    "REGISTRATIONS_PER_IP_DAY": "registrations_per_ip_day",
    "KILL_SWITCH_RETRY_S": "kill_switch_retry_s",
}
TIMING_VARS = {
    "FLUSH_INTERVAL_S": "flush_interval_s",
    "CHECK_INTERVAL_S": "check_interval_s",
    "ALARM_RETRY_S": "retry_s",
}
CAP_VARS = {
    "CAP_DO_REQUESTS": "do_requests",
    "CAP_DO_GB_S": "do_gb_s",
    "CAP_D1_WRITES": "d1_writes",
    "CAP_WORKER_REQUESTS": "worker_requests",
    "CAP_WARN_PERCENT": "warn_percent",
    "REGISTRATION_SPIKE_PER_DAY": "registration_spike_per_day",
}
SECRET_VARS = {
    "IP_HASH_SECRET": "ip_hash_secret",
    "ADMIN_TOKEN": "admin_token",
    "WEBHOOK_URL": "webhook_url",
    "WEBHOOK_SECRET": "webhook_secret",
}
TRUE_WORDS = frozenset({"1", "true", "yes", "on"})


def _int_var(value: object) -> int | None:
    """A var as a positive int, or None when unset or not a positive whole number."""
    if value is None or isinstance(value, bool):
        return None
    try:
        number = int(str(value).strip())
    except ValueError:
        return None
    return number if number > 0 else None


def _picked(get: Callable[[str], object], names: dict[str, str]) -> dict[str, int]:
    return {
        field_name: number
        for name, field_name in names.items()
        if (number := _int_var(get(name))) is not None
    }


def _flag_var(value: object) -> bool:
    """A var as a switch: true for true, 1, yes or on. Unset and anything else is false."""
    return value is True or (isinstance(value, str) and value.strip().lower() in TRUE_WORDS)


def settings_from_vars(get: Callable[[str], object]) -> Settings:
    """Build settings from a var lookup. Unset or invalid vars keep the default."""
    environment = get("ENVIRONMENT")
    return Settings(
        environment=environment if isinstance(environment, str) and environment else "development",
        limits=replace(DEFAULT_LIMITS, **_picked(get, LIMIT_VARS)),
        retention=replace(DEFAULT_RETENTION, **_picked(get, RETENTION_VARS)),
        quotas=replace(
            DEFAULT_QUOTAS, **_picked(get, QUOTA_VARS), kill_switch=_flag_var(get("KILL_SWITCH"))
        ),
        timing=replace(DEFAULT_TIMING, **_picked(get, TIMING_VARS)),
        caps=replace(DEFAULT_CAPS, **_picked(get, CAP_VARS)),
        allow_http=_flag_var(get("ALLOW_HTTP")),
    )


def secrets_from_vars(get: Callable[[str], object]) -> Secrets:
    """Read the Worker secrets. An unset or empty one is None."""
    found = {
        field_name: value
        for name, field_name in SECRET_VARS.items()
        if isinstance(value := get(name), str) and value
    }
    return Secrets(**found)

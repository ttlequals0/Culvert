"""Defaults agreed in docs/design.md. A deployment overrides them with Worker vars."""

from dataclasses import dataclass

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


@dataclass(frozen=True)
class Retention:
    """Cleanup periods in days. None keeps the record until it is removed by hand."""

    idle_expiry_days: int = 90
    usage_retention_days: int = 30
    tombstone_retention_days: int | None = None


DEFAULT_LIMITS = Limits()
DEFAULT_RETENTION = Retention()

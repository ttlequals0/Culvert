"""Payload for GET /v1/contract."""

from typing import Any

from app.config import PROTOCOL_VERSION, Settings
from app.contract import CONTRACT_VERSION
from app.version import __version__


def contract_payload(settings: Settings) -> dict[str, Any]:
    limits = settings.limits
    return {
        "contract": CONTRACT_VERSION,
        "protocol": PROTOCOL_VERSION,
        "version": __version__,
        "limits": {
            "maxStreams": limits.max_streams,
            "windowBytes": limits.window_bytes,
            "chunkBytes": limits.chunk_bytes,
        },
        "idleExpiryDays": settings.retention.idle_expiry_days,
    }

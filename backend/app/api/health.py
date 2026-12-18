"""Liveness payload for GET /v1/health. The route is wired up with the Worker entry point."""

from app.config import PROTOCOL_VERSION
from app.version import __version__


def health_payload(environment: str) -> dict[str, str | int]:
    return {
        "status": "ok",
        "environment": environment,
        "version": __version__,
        "protocol": PROTOCOL_VERSION,
    }

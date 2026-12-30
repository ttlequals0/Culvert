"""Pins the defaults in docs/environment-variables.md, so a change to one is deliberate."""

import tomllib
from pathlib import Path

from app import config
from app.version import __version__

ROOT = Path(__file__).resolve().parent.parent


def test_version_matches_pyproject() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    assert project["version"] == __version__


def test_identity_lengths() -> None:
    assert config.ROUTE_TOKEN_HEX_LEN == 64
    assert config.INSTANCE_SECRET_HEX_LEN == 64
    assert config.SLUG_HASH_HEX_LEN == 16


def test_default_limits() -> None:
    limits = config.DEFAULT_LIMITS
    assert limits.max_streams == 8
    assert limits.chunk_bytes == 256 * 1024
    assert limits.window_bytes == 4 * 1024 * 1024
    # The window must hold several chunks, or one frame could stall a stream.
    assert limits.window_bytes >= 4 * limits.chunk_bytes
    assert limits.ack_every_bytes <= limits.window_bytes


def test_default_retention() -> None:
    retention = config.DEFAULT_RETENTION
    assert retention.idle_expiry_days == 90
    assert retention.usage_retention_days == 30
    assert retention.tombstone_retention_days is None


def test_watch_threshold() -> None:
    assert config.WATCH_MIN_BYTES == 1048576

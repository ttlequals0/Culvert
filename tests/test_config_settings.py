import tomllib
from pathlib import Path

import pytest

from app.api.contract import contract_payload
from app.config import (
    DEFAULT_CAPS,
    DEFAULT_LIMITS,
    DEFAULT_QUOTAS,
    DEFAULT_RETENTION,
    DEFAULT_TIMING,
    Secrets,
    Settings,
    secrets_from_vars,
    settings_from_vars,
)
from app.contract import CONTRACT_VERSION
from app.version import __version__

ROOT = Path(__file__).resolve().parent.parent


def test_no_vars_gives_the_defaults() -> None:
    assert settings_from_vars(lambda name: None) == Settings()


def test_vars_override_limits_and_retention() -> None:
    values = {
        "MAX_STREAMS": 4,
        "CHUNK_BYTES": "1024",
        "WINDOW_BYTES": " 8192 ",
        "ACK_EVERY_BYTES": "2048",
        "RESPONSE_HEAD_TIMEOUT_S": 3,
        "STALL_TIMEOUT_S": "9",
        "MIN_DRAIN_BYTES": "512",
        "STREAM_MAX_SECONDS": "7200",
        "IDLE_EXPIRY_DAYS": "30",
        "USAGE_RETENTION_DAYS": "7",
        "TOMBSTONE_RETENTION_DAYS": "365",
        "ENVIRONMENT": "production",
    }
    settings = settings_from_vars(values.get)
    assert settings.environment == "production"
    assert settings.limits.max_streams == 4
    assert settings.limits.chunk_bytes == 1024
    assert settings.limits.window_bytes == 8192
    assert settings.limits.ack_every_bytes == 2048
    assert settings.limits.response_head_timeout_s == 3
    assert settings.limits.stall_timeout_s == 9
    assert settings.limits.min_drain_bytes == 512
    assert settings.limits.stream_max_seconds == 7200
    assert settings.retention.idle_expiry_days == 30
    assert settings.retention.usage_retention_days == 7
    assert settings.retention.tombstone_retention_days == 365


def test_invalid_vars_keep_the_defaults() -> None:
    values = {"MAX_STREAMS": "many", "CHUNK_BYTES": 0, "WINDOW_BYTES": -5, "IDLE_EXPIRY_DAYS": True}
    settings = settings_from_vars(values.get)
    assert settings.limits == DEFAULT_LIMITS
    assert settings.retention == DEFAULT_RETENTION


def test_contract_payload_reports_versions_and_limits() -> None:
    assert contract_payload(Settings()) == {
        "contract": CONTRACT_VERSION,
        "protocol": 1,
        "version": __version__,
        "limits": {"maxStreams": 8, "windowBytes": 4194304, "chunkBytes": 262144},
        "idleExpiryDays": 90,
    }


def test_vars_that_make_the_ack_interval_or_chunk_exceed_the_window_fail_at_load() -> None:
    with pytest.raises(ValueError, match="ACK_EVERY_BYTES"):
        settings_from_vars({"WINDOW_BYTES": 524288}.get)
    with pytest.raises(ValueError, match="CHUNK_BYTES"):
        settings_from_vars({"WINDOW_BYTES": 100000, "ACK_EVERY_BYTES": 1}.get)


def test_wrangler_vars_equal_the_defaults() -> None:
    vars_ = tomllib.loads((ROOT / "wrangler.toml").read_text())["vars"]
    from_toml = settings_from_vars(vars_.get)
    assert from_toml.limits == DEFAULT_LIMITS
    assert from_toml.retention == DEFAULT_RETENTION
    assert from_toml.quotas == DEFAULT_QUOTAS
    assert from_toml.timing == DEFAULT_TIMING
    assert from_toml.caps == DEFAULT_CAPS


def test_quota_timing_and_cap_vars_override_the_defaults() -> None:
    values = {
        "DAILY_REQUESTS": "10",
        "DAILY_BYTES": 2048,
        "REGISTRATIONS_PER_IP_DAY": "1",
        "KILL_SWITCH": "TRUE",
        "KILL_SWITCH_RETRY_S": "42",
        "FLUSH_INTERVAL_S": "5",
        "CHECK_INTERVAL_S": 7,
        "CAP_D1_WRITES": "50",
        "CAP_WARN_PERCENT": "90",
        "IDLE_EXPIRY_SECONDS": "12",
    }
    settings = settings_from_vars(values.get)
    assert (settings.quotas.daily_requests, settings.quotas.daily_bytes) == (10, 2048)
    assert settings.quotas.registrations_per_ip_day == 1 and settings.quotas.kill_switch
    assert settings.quotas.kill_switch_retry_s == 42
    assert (settings.timing.flush_interval_s, settings.timing.check_interval_s) == (5, 7)
    assert (settings.caps.d1_writes, settings.caps.warn_percent) == (50, 90)
    assert settings.retention.idle_expiry_s == 12
    assert DEFAULT_RETENTION.idle_expiry_s == 90 * 86400


@pytest.mark.parametrize("value", [None, "", "false", "0", "no", "maybe", False])
def test_the_kill_switch_is_off_unless_set_to_a_true_word(value: object) -> None:
    assert not settings_from_vars({"KILL_SWITCH": value}.get).quotas.kill_switch


def test_secrets_are_read_from_vars_and_never_shown() -> None:
    secrets = secrets_from_vars({"ADMIN_TOKEN": "a-token", "WEBHOOK_URL": ""}.get)
    assert secrets.admin_token == "a-token" and secrets.webhook_url is None
    assert "a-token" not in repr(secrets)
    assert secrets_from_vars(lambda name: None) == Secrets()

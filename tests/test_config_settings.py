from app.api.contract import contract_payload
from app.config import DEFAULT_LIMITS, DEFAULT_RETENTION, Settings, settings_from_vars
from app.contract import CONTRACT_VERSION
from app.version import __version__


def test_no_vars_gives_the_defaults() -> None:
    assert settings_from_vars(lambda name: None) == Settings()


def test_vars_override_limits_and_retention() -> None:
    values = {
        "MAX_STREAMS": 4,
        "CHUNK_BYTES": "1024",
        "WINDOW_BYTES": " 8192 ",
        "ACK_EVERY_BYTES": "2048",
        "RESPONSE_HEAD_TIMEOUT_S": 3,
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

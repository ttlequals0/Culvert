from app.api.health import health_payload
from app.config import PROTOCOL_VERSION
from app.version import __version__


def test_health_payload_reports_version_and_protocol() -> None:
    payload = health_payload("test")
    assert payload == {
        "status": "ok",
        "environment": "test",
        "version": __version__,
        "protocol": PROTOCOL_VERSION,
    }

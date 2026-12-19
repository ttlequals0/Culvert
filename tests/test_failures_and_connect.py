import pytest

from app.core import failures
from app.core.connect import ConnectRequest, parse_connect

TOKEN = "a1" * 32
SECRET = "b2" * 32


def headers(**override: str) -> dict[str, str]:
    base = {
        "x-culvert-protocol": "1",
        "x-culvert-token": TOKEN,
        "x-culvert-secret": SECRET,
        "user-agent": "MinusPod/0.0.0",
    }
    base.update({k.replace("_", "-"): v for k, v in override.items()})
    return base


def test_failure_answers() -> None:
    assert failures.OFFLINE.status == 503
    assert failures.OFFLINE.headers == {"x-culvert": "offline", "retry-after": "300"}
    assert failures.TIMEOUT.headers == {"x-culvert": "timeout"}
    assert failures.ORIGIN_ERROR.status == 502
    assert failures.EXPIRED.status == 410
    assert failures.NOT_FOUND.headers == {}
    assert failures.METHOD_NOT_ALLOWED.status == 405
    assert failures.error_class(failures.TIMEOUT) == "timeout"
    assert failures.error_class(failures.NOT_FOUND) == ""


def test_valid_connect_headers() -> None:
    assert parse_connect(headers()) == ConnectRequest(TOKEN, SECRET)


@pytest.mark.parametrize(
    "name", ["x-culvert-protocol", "x-culvert-token", "x-culvert-secret", "user-agent"]
)
def test_a_missing_header_is_400(name: str) -> None:
    sent = headers()
    del sent[name]
    assert parse_connect(sent) == failures.BAD_REQUEST


@pytest.mark.parametrize(
    "override",
    [
        {"x_culvert_token": "a" * 63},
        {"x_culvert_token": "A" * 64},
        {"x_culvert_secret": "zz" * 32},
        {"x_culvert_protocol": "one"},
        {"x_culvert_protocol": "1.0"},
        {"x_culvert_protocol": "-1"},
    ],
)
def test_malformed_values_are_400(override: dict[str, str]) -> None:
    assert parse_connect(headers(**override)) == failures.BAD_REQUEST


@pytest.mark.parametrize("protocol", ["0", "2", "99", "02"])
def test_another_protocol_number_is_426(protocol: str) -> None:
    assert parse_connect(headers(x_culvert_protocol=protocol)) == failures.UNSUPPORTED_PROTOCOL


def test_every_listener_answer_carries_the_security_headers() -> None:
    answers = [v for v in vars(failures).values() if isinstance(v, failures.Answer)]
    assert len(answers) >= 9
    for answer in answers:
        got = failures.listener_headers(answer.headers)
        assert got["x-content-type-options"] == "nosniff", answer
        assert got["content-security-policy"] == "default-src 'none'; sandbox", answer
        assert {k: v for k, v in got.items() if k in answer.headers} == answer.headers


def test_security_headers_replace_what_the_origin_sent() -> None:
    got = failures.listener_headers(
        {"content-type": "audio/mpeg", "content-security-policy": "script-src *"}
    )
    assert got["content-security-policy"] == "default-src 'none'; sandbox"
    assert got["content-type"] == "audio/mpeg"

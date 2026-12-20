import json

import pytest

from app.config import DEFAULT_LIMITS
from app.contract import CONTRACT_VERSION, ErrorCode
from app.core import frames
from app.core.identity import hashes_equal, is_hex64, sha256_hex


def test_sha256_hex_is_the_hex_digest() -> None:
    assert sha256_hex("abc") == "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"


def test_is_hex64() -> None:
    assert is_hex64("a" * 64)
    assert not is_hex64("A" * 64)
    assert not is_hex64("a" * 63)
    assert not is_hex64("a" * 64 + "\n")


def test_hashes_equal() -> None:
    assert hashes_equal("ab" * 32, "ab" * 32)
    assert not hashes_equal("ab" * 32, "ac" * 32)
    assert not hashes_equal("ab" * 32, "ab" * 31)
    assert not hashes_equal(chr(233) * 64, "ab" * 32)


def test_ready_frame_reports_limits_and_contract() -> None:
    frame = json.loads(frames.ready(DEFAULT_LIMITS, 90))
    assert frame == {
        "type": "ready",
        "protocol": 1,
        "contract": CONTRACT_VERSION,
        "maxStreams": 8,
        "windowBytes": 4194304,
        "chunkBytes": 262144,
        "idleExpiryDays": 90,
        "heartbeat": {"intervalSeconds": 20},
    }


def test_frames_encode_compactly_and_validate() -> None:
    for text in (
        frames.req(1, "GET", "/a", "", {}, "203.0.113.7"),
        frames.ack(1, 5),
        frames.cancel(2),
        frames.rotated(),
        frames.err(ErrorCode.TIMEOUT, 1),
        frames.err(ErrorCode.BAD_FRAME),
    ):
        assert " " not in text
        assert frames.decode_text(text)["type"]


def test_err_frame_omits_id_when_none() -> None:
    assert "id" not in json.loads(frames.err(ErrorCode.BAD_FRAME))


@pytest.mark.parametrize(
    "text",
    ["", "nope", "[]", "1", '{"type":"res"}', '{"type":"res","id":0,"status":200,"headers":{}}'],
)
def test_malformed_text_frames_are_rejected(text: str) -> None:
    with pytest.raises(frames.FrameError):
        frames.decode_text(text)


def test_unknown_frame_types_pass_through() -> None:
    assert frames.decode_text('{"type":"future","x":1}') == {"type": "future", "x": 1}


def test_binary_header_and_checks() -> None:
    data = frames.encode_binary(7, b"abc")
    assert frames.binary_header(data) == 7
    frames.check_binary(7, len(data), 262144)
    with pytest.raises(frames.FrameError):
        frames.check_binary(7, 4, 262144)  # no payload
    with pytest.raises(frames.FrameError):
        frames.check_binary(7, 4 + 262145, 262144)  # over chunk size
    frames.check_binary(7, 4 + 262144, 262144)
    with pytest.raises(frames.FrameError):
        frames.check_binary(0, 10, 262144)


def test_response_head_keeps_only_the_returned_allowlist() -> None:
    head = frames.response_head(
        206,
        {
            "content-type": "audio/mpeg",
            "content-range": "bytes 0-3/9",
            "set-cookie": "x=1",
            "x-powered-by": "x",
            "etag": 5,
        },
    )
    assert head.status == 206
    assert head.headers == {"content-type": "audio/mpeg", "content-range": "bytes 0-3/9"}


def test_forwarded_headers_use_the_request_allowlist() -> None:
    sent = {"range": "bytes=0-1", "cookie": "a=b", "user-agent": "App/1", "accept": ""}
    got = frames.forwarded_headers(sent.get, frozenset(["range", "user-agent", "accept"]))
    assert got == {"range": "bytes=0-1", "user-agent": "App/1"}

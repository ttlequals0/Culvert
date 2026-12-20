"""Encode, decode and validate frames. Binary payloads are never read here, only their size."""

import json
import struct
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from app.config import DEFAULT_LIMITS, PROTOCOL_VERSION, Limits
from app.contract import (
    CONTRACT_VERSION,
    MAX_STREAM_ID,
    RETURNED_HEADERS,
    ErrorCode,
    FrameType,
    validate_frame,
)

ID_BYTES = 4
_ID = struct.Struct(">I")


class FrameError(ValueError):
    """A frame that does not match the specification."""


def encode(frame: dict[str, Any]) -> str:
    return json.dumps(frame, separators=(",", ":"))


def decode_text(text: str, max_bytes: int = DEFAULT_LIMITS.text_frame_bytes) -> dict[str, Any]:
    """Parse a text frame and check its shape. Unknown types, error codes and secret shapes pass."""
    # Length in characters is a lower bound of the byte length, so the cheap test goes first.
    if len(text) > max_bytes or len(text.encode("utf-8")) > max_bytes:
        raise FrameError("text frame too large")
    try:
        frame = json.loads(text)
    except ValueError as exc:
        raise FrameError("not JSON") from exc
    if not isinstance(frame, dict):
        raise FrameError("not an object")
    if not isinstance(frame.get("type"), str):
        raise FrameError("no type")
    try:
        FrameType(frame["type"])
    except ValueError:
        return frame  # peers ignore frame types they do not know
    problems = validate_frame(frame, lenient=True)
    if problems:
        raise FrameError(problems[0])
    return frame


def binary_header(first_bytes: bytes) -> int:
    """The stream id from the first four bytes of a binary frame."""
    return int(_ID.unpack(first_bytes[:ID_BYTES])[0])


def encode_binary(stream_id: int, payload: bytes) -> bytes:
    """Build a binary frame. For tests and tools: the relay itself never builds one."""
    return _ID.pack(stream_id) + payload


def check_binary(stream_id: int, size: int, chunk_bytes: int) -> None:
    """Raise FrameError when a binary frame of `size` total bytes is not valid."""
    payload = size - ID_BYTES
    if size < ID_BYTES + 1 or payload > chunk_bytes:
        raise FrameError("binary frame size")
    if not 1 <= stream_id <= MAX_STREAM_ID:
        raise FrameError("binary frame id")


def ready(limits: Limits, idle_expiry_days: int) -> str:
    return encode(
        {
            "type": FrameType.READY.value,
            "protocol": PROTOCOL_VERSION,
            "contract": CONTRACT_VERSION,
            "maxStreams": limits.max_streams,
            "windowBytes": limits.window_bytes,
            "chunkBytes": limits.chunk_bytes,
            "idleExpiryDays": idle_expiry_days,
            "heartbeat": {"intervalSeconds": limits.heartbeat_interval_s},
        }
    )


def req(
    stream_id: int,
    method: str,
    path: str,
    query: str,
    headers: dict[str, str],
    client_ip: str,
) -> str:
    return encode(
        {
            "type": FrameType.REQ.value,
            "id": stream_id,
            "method": method,
            "path": path,
            "query": query,
            "headers": headers,
            "clientIp": client_ip,
        }
    )


def ack(stream_id: int, nbytes: int) -> str:
    return encode({"type": FrameType.ACK.value, "id": stream_id, "bytes": nbytes})


def cancel(stream_id: int) -> str:
    return encode({"type": FrameType.CANCEL.value, "id": stream_id})


def rotated() -> str:
    return encode({"type": FrameType.ROTATED.value})


def err(code: ErrorCode, stream_id: int | None = None) -> str:
    frame: dict[str, Any] = {"type": FrameType.ERR.value, "code": code.value}
    if stream_id is not None:
        frame["id"] = stream_id
    return encode(frame)


@dataclass(frozen=True)
class Head:
    """A response head as it goes to the listener: status and the allowlisted headers."""

    status: int
    headers: dict[str, str]


def response_head(status: int, headers: dict[str, Any]) -> Head:
    """Cut the origin's headers to the returned allowlist. Status passes through as sent."""
    kept = {
        name: value
        for name, value in headers.items()
        if name in RETURNED_HEADERS and isinstance(value, str)
    }
    return Head(status, kept)


def forwarded_headers(get: Callable[[str], object], names: frozenset[str]) -> dict[str, str]:
    """The listener's headers cut to the forwarded allowlist. `get` looks one name up."""
    found: dict[str, str] = {}
    for name in sorted(names):
        value = get(name)
        if isinstance(value, str) and value:
            found[name] = value
    return found

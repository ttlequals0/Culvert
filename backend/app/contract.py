"""Contract version, frame vocabulary and transcript format checks. Standard library only."""

import re
from enum import IntEnum, StrEnum
from typing import Any

CONTRACT_VERSION = "0.4.0"
# The operator routes have their own number. No MinusPod release calls them.
ADMIN_CONTRACT_VERSION = "0.1.0"

HEX64 = re.compile(r"[0-9a-f]{64}")


class FrameType(StrEnum):
    READY = "ready"
    REQ = "req"
    RES = "res"
    END = "end"
    ACK = "ack"
    CANCEL = "cancel"
    ROTATE = "rotate"
    ROTATED = "rotated"
    ERR = "err"


class ErrorCode(StrEnum):
    BAD_FRAME = "bad_frame"
    UNKNOWN_ID = "unknown_id"
    TOO_MANY_STREAMS = "too_many_streams"
    WINDOW_EXCEEDED = "window_exceeded"
    TIMEOUT = "timeout"
    ORIGIN_ERROR = "origin_error"
    ROTATE_FAILED = "rotate_failed"
    INTERNAL = "internal"


class CloseCode(IntEnum):
    NORMAL = 1000
    RESTARTING = 1001
    REPLACED = 4001
    LIMITED = 4002
    PROTOCOL_ERROR = 4003
    EXPIRED = 4004
    UNRESPONSIVE = 4005


class XCulvert(StrEnum):
    SECRET_REJECTED = "secret_rejected"
    EXPIRED = "expired"
    PROTOCOL = "protocol"
    LIMITED = "limited"
    OFFLINE = "offline"
    TIMEOUT = "timeout"
    ORIGIN_ERROR = "origin_error"
    UNKNOWN_TOKEN = "unknown_token"


# Upgrade outcomes of GET /v1/connect, by status.
UPGRADE_STATUSES = (101, 400, 401, 410, 426, 429, 503)

CONNECT_HEADERS = ("x-culvert-protocol", "x-culvert-token", "x-culvert-secret", "user-agent")

FORWARDED_HEADERS = frozenset(
    {
        "range",
        "if-range",
        "if-none-match",
        "if-modified-since",
        "user-agent",
        "accept",
        "accept-encoding",
    }
)

RETURNED_HEADERS = frozenset(
    {
        "content-type",
        "content-length",
        "content-range",
        "accept-ranges",
        "content-encoding",
        "etag",
        "last-modified",
        "cache-control",
        "retry-after",
        "location",
        "content-disposition",
        "referrer-policy",
    }
)

METHODS = ("GET", "HEAD")

MAX_STREAM_ID = 4294967295

# Keepalive text frames: not JSON, answered by the runtime without waking the object.
PING_TEXT = "ping"
PONG_TEXT = "pong"

# Required fields per frame type, with the JSON type each must have.
FRAME_FIELDS: dict[FrameType, dict[str, type]] = {
    FrameType.READY: {
        "protocol": int,
        "contract": str,
        "maxStreams": int,
        "windowBytes": int,
        "chunkBytes": int,
        "idleExpiryDays": int,
    },
    FrameType.REQ: {
        "id": int,
        "method": str,
        "path": str,
        "query": str,
        "headers": dict,
        "clientIp": str,
    },
    FrameType.RES: {"id": int, "status": int, "headers": dict},
    FrameType.END: {"id": int},
    FrameType.ACK: {"id": int, "bytes": int},
    FrameType.CANCEL: {"id": int},
    FrameType.ROTATE: {"secret": str},
    FrameType.ROTATED: {},
    FrameType.ERR: {"code": str},
}

# Step kinds with their required keys. Every kind also allows `actor`.
STEP_FIELDS: dict[str, dict[str, type]] = {
    "connect": {"headers": dict},
    "upgrade": {"status": int, "headers": dict},
    "text": {"frame": dict},
    "binary": {"id": int, "payload_b64": str},
    "http_request": {
        "method": str,
        "path": str,
        "query": str,
        "headers": dict,
        "ip": str,
    },
    "http_response": {"status": int, "headers": dict, "body_b64": str},
    "close": {"code": int},
    "listener_disconnect": {},
    "ping": {},
    "pong": {},
    "wait": {"seconds": int},
}

# Allowed actors per step kind, and the keys a step may carry beyond the required ones.
STEP_ACTORS: dict[str, tuple[str, ...]] = {
    "connect": ("app",),
    "upgrade": ("relay",),
    "text": ("app", "relay"),
    "binary": ("app",),
    "http_request": ("listener",),
    "http_response": ("relay",),
    "close": ("app", "relay"),
    "listener_disconnect": ("listener",),
    "ping": ("app",),
    "pong": ("relay",),
    "wait": ("app", "relay", "listener"),
}
STEP_OPTIONAL: dict[str, tuple[str, ...]] = {
    "connect": ("conn",),
    "upgrade": ("conn",),
    "text": ("conn",),
    "binary": ("conn",),
    "http_request": ("stream",),
    "http_response": ("stream",),
    "close": ("conn",),
    "listener_disconnect": ("stream",),
    "ping": ("conn",),
    "pong": ("conn",),
    "wait": (),
}

TRANSCRIPT_KEYS: dict[str, type] = {
    "name": str,
    "contract": str,
    "description": str,
    "steps": list,
}


def _is(value: Any, expected: type) -> bool:
    if expected is int:
        return isinstance(value, int) and not isinstance(value, bool)
    return isinstance(value, expected)


def _check_fields(obj: dict[str, Any], fields: dict[str, type], where: str) -> list[str]:
    errors = []
    for key, expected in fields.items():
        if key not in obj:
            errors.append(f"{where}: missing '{key}'")
        elif not _is(obj[key], expected):
            errors.append(f"{where}: '{key}' must be {expected.__name__}")
    return errors


def validate_frame(frame: dict[str, Any], where: str = "frame", lenient: bool = False) -> list[str]:
    """Return the problems with a text frame. `lenient` leaves out what a live relay answers itself."""
    try:
        ftype = FrameType(str(frame.get("type")))
    except ValueError:
        return [f"{where}: unknown frame type {frame.get('type')!r}"]
    errors = _check_fields(frame, FRAME_FIELDS[ftype], where)
    if errors:
        return errors
    if "id" in frame and not (_is(frame["id"], int) and 1 <= frame["id"] <= MAX_STREAM_ID):
        errors.append(f"{where}: 'id' must be an int in 1..{MAX_STREAM_ID}")
    if ftype is FrameType.REQ:
        if frame["method"] not in METHODS:
            errors.append(f"{where}: method must be GET or HEAD")
        if not frame["path"].startswith("/"):
            errors.append(f"{where}: path must start with '/'")
        if frame["query"].startswith("?"):
            errors.append(f"{where}: query must not start with '?'")
    if ftype is FrameType.READY and "heartbeat" in frame:
        beat = frame["heartbeat"]
        seconds = beat.get("intervalSeconds") if isinstance(beat, dict) else None
        if not (isinstance(seconds, int) and not isinstance(seconds, bool) and seconds >= 1):
            errors.append(f"{where}: heartbeat must be an object with a positive intervalSeconds")
    if ftype is FrameType.ROTATE and not lenient and not HEX64.fullmatch(frame["secret"]):
        errors.append(f"{where}: secret must be 64 lowercase hex")
    if ftype is FrameType.ACK and frame["bytes"] < 0:
        errors.append(f"{where}: bytes must not be negative")
    if ftype is FrameType.ERR and not lenient:
        if frame["code"] not in {c.value for c in ErrorCode}:
            errors.append(f"{where}: unknown error code {frame['code']!r}")
    return errors


def validate_transcript(doc: dict[str, Any]) -> list[str]:
    """Return the problems with a fixture transcript, empty when its format is valid."""
    errors = _check_fields(doc, TRANSCRIPT_KEYS, "transcript")
    steps = doc.get("steps")
    if not isinstance(steps, list):
        return errors
    for i, step in enumerate(steps):
        where = f"step {i}"
        if not isinstance(step, dict):
            errors.append(f"{where}: must be an object")
            continue
        kind = step.get("kind")
        if kind not in STEP_FIELDS:
            errors.append(f"{where}: unknown kind {kind!r}")
            continue
        if step.get("actor") not in STEP_ACTORS[kind]:
            errors.append(f"{where}: actor {step.get('actor')!r} not allowed for {kind}")
        errors += _check_fields(step, STEP_FIELDS[kind], where)
        allowed = {"actor", "kind", *STEP_FIELDS[kind], *STEP_OPTIONAL[kind]}
        for key in step:
            if key not in allowed:
                errors.append(f"{where}: unexpected key '{key}'")
        if "conn" in step and not isinstance(step["conn"], str):
            errors.append(f"{where}: 'conn' must be str")
        if "stream" in step and not _is(step["stream"], int):
            errors.append(f"{where}: 'stream' must be int")
        seconds = step.get("seconds")
        if kind == "wait" and isinstance(seconds, int) and seconds < 1:
            errors.append(f"{where}: 'seconds' must be positive")
        if kind == "listener_disconnect" and "stream" not in step:
            errors.append(f"{where}: missing 'stream'")
        if kind == "text" and isinstance(step.get("frame"), dict):
            errors += validate_frame(step["frame"], where)
        headers = step.get("headers")
        if isinstance(headers, dict):
            for name, value in headers.items():
                if name != name.lower() or not isinstance(value, str):
                    errors.append(f"{where}: header '{name}' must be lowercase with a string value")
    return errors

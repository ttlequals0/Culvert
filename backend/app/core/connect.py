"""Validation of the connect headers, shared by the Worker and the Durable Object."""

from collections.abc import Mapping
from dataclasses import dataclass

from app.config import PROTOCOL_VERSION
from app.contract import CONNECT_HEADERS
from app.core import failures
from app.core.identity import is_hex64

MAX_PROTOCOL_DIGITS = 4


@dataclass(frozen=True)
class ConnectRequest:
    token: str
    secret: str


def parse_connect(headers: Mapping[str, str]) -> ConnectRequest | failures.Answer:
    """Check the four connect headers. Returns the identity values, or the answer to send."""
    values = {name: headers.get(name, "") for name in CONNECT_HEADERS}
    if not all(values.values()):
        return failures.BAD_REQUEST
    token = values["x-culvert-token"]
    secret = values["x-culvert-secret"]
    protocol = values["x-culvert-protocol"]
    numeric = protocol.isascii() and protocol.isdigit() and len(protocol) <= MAX_PROTOCOL_DIGITS
    if not (is_hex64(token) and is_hex64(secret) and numeric):
        return failures.BAD_REQUEST
    if int(protocol) != PROTOCOL_VERSION:
        return failures.UNSUPPORTED_PROTOCOL
    return ConnectRequest(token, secret)

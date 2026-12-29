"""The relay's own answers to a listener or an instance, with their `X-Culvert` values."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from urllib.parse import urlsplit, urlunsplit

from app.contract import XCulvert

OFFLINE_RETRY_AFTER_S = "300"
# A full instance frees a slot within seconds, so a short wait lets the podcast app retry soon.
LIMITED_RETRY_AFTER_S = "5"
# One shared origin serves every instance, so no instance may run script or markup there.
SECURITY_HEADERS = {
    "x-content-type-options": "nosniff",
    "content-security-policy": "default-src 'none'; sandbox",
}


@dataclass(frozen=True)
class Answer:
    """A status with the headers the relay itself adds. The body is always empty."""

    status: int
    headers: dict[str, str] = field(default_factory=dict)


def with_marker(status: int, marker: XCulvert, **extra: str) -> Answer:
    headers = {"x-culvert": marker.value}
    headers.update({name.replace("_", "-"): value for name, value in extra.items()})
    return Answer(status, headers)


NOT_FOUND = Answer(404)
# Only for a token with no registration: a bare 404 would look like the instance answering 404.
UNKNOWN_TOKEN = with_marker(404, XCulvert.UNKNOWN_TOKEN)
METHOD_NOT_ALLOWED = Answer(405)
BAD_REQUEST = Answer(400)
INTERNAL_ERROR = Answer(500)
EXPIRED = with_marker(410, XCulvert.EXPIRED)
OFFLINE = with_marker(503, XCulvert.OFFLINE, retry_after=OFFLINE_RETRY_AFTER_S)
TIMEOUT = with_marker(504, XCulvert.TIMEOUT)
LIMITED = with_marker(429, XCulvert.LIMITED, retry_after=LIMITED_RETRY_AFTER_S)
ORIGIN_ERROR = with_marker(502, XCulvert.ORIGIN_ERROR)
SECRET_REJECTED = with_marker(401, XCulvert.SECRET_REJECTED)
UNSUPPORTED_PROTOCOL = with_marker(426, XCulvert.PROTOCOL)


# The relay cannot register instances: a platform failure from the app's side, so it backs off.
UNAVAILABLE = Answer(503, {"retry-after": OFFLINE_RETRY_AFTER_S})
# A database error is usually brief, so the wait is short. No marker: the relay is not the cause.
DATABASE_RETRY_AFTER_S = "30"
DATABASE_UNAVAILABLE = Answer(503, {"retry-after": DATABASE_RETRY_AFTER_S})


def https_required(url: str) -> Answer:
    """308 to the same URL over https."""
    return Answer(308, {"location": urlunsplit(urlsplit(url)._replace(scheme="https"))})


def limited_until(retry_after_s: int) -> Answer:
    """429 for a banned or over-limit instance. The wait runs to the next daily reset."""
    return with_marker(429, XCulvert.LIMITED, retry_after=str(retry_after_s))


def answer_headers(answer: Answer) -> dict[str, str]:
    """The headers to send with the relay's own answer: no cache may keep it."""
    return {**answer.headers, "cache-control": "no-store"}


def listener_headers(headers: Mapping[str, str]) -> dict[str, str]:
    """The headers of a listener response with the relay's security headers set over them."""
    return {**headers, **SECURITY_HEADERS}


def error_class(answer: Answer) -> str:
    """The `X-Culvert` value of an answer, or an empty string when it has none."""
    return answer.headers.get("x-culvert", "")

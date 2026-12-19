"""The relay's own answers to a listener or an instance, with their `X-Culvert` values."""

from dataclasses import dataclass, field

from app.contract import XCulvert

OFFLINE_RETRY_AFTER_S = "300"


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
METHOD_NOT_ALLOWED = Answer(405)
BAD_REQUEST = Answer(400)
EXPIRED = with_marker(410, XCulvert.EXPIRED)
OFFLINE = with_marker(503, XCulvert.OFFLINE, retry_after=OFFLINE_RETRY_AFTER_S)
TIMEOUT = with_marker(504, XCulvert.TIMEOUT)
ORIGIN_ERROR = with_marker(502, XCulvert.ORIGIN_ERROR)
SECRET_REJECTED = with_marker(401, XCulvert.SECRET_REJECTED)
UNSUPPORTED_PROTOCOL = with_marker(426, XCulvert.PROTOCOL)


def error_class(answer: Answer) -> str:
    """The `X-Culvert` value of an answer, or an empty string when it has none."""
    return answer.headers.get("x-culvert", "")

"""Path and method classification for every request. No I/O, so a bad path never costs a lookup."""

from dataclasses import dataclass
from enum import StrEnum

from app.contract import METHODS
from app.core.identity import is_hex64

TOKEN_LEN = 64
LISTENER_PREFIX = "/r/"
ADMIN_PREFIX = "/admin/v1/"
# Reaches an object only from the Worker's own code, never from a listener or an instance.
CONTROL_PATH = "/control/refresh"


class RouteKind(StrEnum):
    LISTENER = "listener"
    CONNECT = "connect"
    CONTRACT = "contract"
    HEALTH = "health"
    ADD = "add"
    ADMIN = "admin"
    CONTROL = "control"
    NOT_FOUND = "not_found"
    METHOD_NOT_ALLOWED = "method_not_allowed"


@dataclass(frozen=True)
class Route:
    kind: RouteKind
    token: str = ""
    rest: str = ""


NOT_FOUND = Route(RouteKind.NOT_FOUND)


def classify(method: str, path: str) -> Route:
    """Return the route for a request. A listener route carries the token and the opaque rest."""
    if path.startswith(LISTENER_PREFIX):
        token = path[len(LISTENER_PREFIX) : len(LISTENER_PREFIX) + TOKEN_LEN]
        rest = path[len(LISTENER_PREFIX) + TOKEN_LEN :]
        if not is_hex64(token) or len(rest) < 2 or not rest.startswith("/"):
            return NOT_FOUND
        if method not in METHODS:
            return Route(RouteKind.METHOD_NOT_ALLOWED)
        return Route(RouteKind.LISTENER, token=token, rest=rest)
    if path.startswith(ADMIN_PREFIX):
        return Route(RouteKind.ADMIN)
    if path == CONTROL_PATH and method == "POST":
        return Route(RouteKind.CONTROL)
    if path == "/v1/connect" and method == "GET":
        return Route(RouteKind.CONNECT)
    if path == "/v1/contract" and method in METHODS:
        return Route(RouteKind.CONTRACT)
    if path == "/v1/health" and method in METHODS:
        return Route(RouteKind.HEALTH)
    if path == "/add" and method in METHODS:
        return Route(RouteKind.ADD)
    return NOT_FOUND

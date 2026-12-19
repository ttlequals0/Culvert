import asyncio

import pytest

from app.api.router import NOT_FOUND, Route, RouteKind, classify
from relay_harness import Harness

TOKEN = "ab" * 32


def test_listener_path_carries_token_and_opaque_rest() -> None:
    route = classify("GET", f"/r/{TOKEN}/episodes/0123456789abcdef/a1b2c3d4e5f6.mp3")
    assert route == Route(RouteKind.LISTENER, TOKEN, "/episodes/0123456789abcdef/a1b2c3d4e5f6.mp3")


def test_head_is_a_listener_route() -> None:
    assert classify("HEAD", f"/r/{TOKEN}/x").kind is RouteKind.LISTENER


@pytest.mark.parametrize(
    "path",
    [
        "/r/",
        f"/r/{TOKEN}",
        f"/r/{TOKEN}/",
        f"/r/{TOKEN[:-1]}/x",
        f"/r/{TOKEN}0/x",
        f"/r/{TOKEN.upper()}/x",
        f"/r/{'g' * 64}/x",
        f"/r/{TOKEN}x/y",
        f"/R/{TOKEN}/x",
        f"//r/{TOKEN}/x",
        "/",
        "/admin/v1/limits",
        "/v1/connect/",
        "/v1",
    ],
)
def test_malformed_paths_are_not_found(path: str) -> None:
    assert classify("GET", path) == NOT_FOUND


@pytest.mark.parametrize("method", ["POST", "PUT", "DELETE", "PATCH", "OPTIONS"])
def test_other_methods_on_a_listener_path_are_405(method: str) -> None:
    assert classify(method, f"/r/{TOKEN}/x").kind is RouteKind.METHOD_NOT_ALLOWED


def test_a_malformed_path_is_404_whatever_the_method() -> None:
    assert classify("POST", f"/r/{TOKEN[:-1]}/x") == NOT_FOUND


def test_fixed_routes() -> None:
    assert classify("GET", "/v1/connect").kind is RouteKind.CONNECT
    assert classify("GET", "/v1/contract").kind is RouteKind.CONTRACT
    assert classify("GET", "/v1/health").kind is RouteKind.HEALTH
    assert classify("HEAD", "/v1/health").kind is RouteKind.HEALTH
    assert classify("POST", "/v1/connect") == NOT_FOUND


@pytest.mark.parametrize(
    "path", ["/", "/r/zz/x", f"/r/{TOKEN}", f"/r/{TOKEN[:-1]}/x", "/v1/nope", "/admin/v1/x"]
)
def test_malformed_requests_cost_no_database_call(path: str) -> None:
    async def run() -> tuple[int, int]:
        harness = Harness()
        await harness.setup()
        before = harness.db.queries
        await harness.request("GET", path, "", {}, "203.0.113.7")
        return harness.db.queries - before, len(harness.cores)

    queries, objects = asyncio.run(run())
    assert (queries, objects) == (0, 0)


def test_a_wrong_method_costs_no_database_call() -> None:
    async def run() -> tuple[int, int]:
        harness = Harness()
        await harness.setup()
        before = harness.db.queries
        await harness.request("POST", f"/r/{TOKEN}/x", "", {}, "203.0.113.7")
        return harness.db.queries - before, len(harness.cores)

    assert asyncio.run(run()) == (0, 0)

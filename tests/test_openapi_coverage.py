import json
from pathlib import Path

from app.api.admin.routes import router as admin_router
from app.api.router import RouteKind, classify

CONTRACT = Path(__file__).resolve().parent.parent / "contract"
TOKEN = "ab" * 32
# One sample path per way the Worker serves a request. Internal and failure kinds have no document.
SERVED = {
    RouteKind.LISTENER: f"/r/{TOKEN}/{{path}}",
    RouteKind.CONNECT: "/v1/connect",
    RouteKind.CONTRACT: "/v1/contract",
    RouteKind.HEALTH: "/v1/health",
    RouteKind.ADD: "/add",
}
UNDOCUMENTED = {
    RouteKind.ADMIN: "documented in admin-openapi.json",
    RouteKind.CONTROL: "reached only from the Worker's own code, and answered 404 to the outside",
    RouteKind.NOT_FOUND: "not a route",
    RouteKind.METHOD_NOT_ALLOWED: "not a route",
}


def load(name: str) -> dict:
    return json.loads((CONTRACT / name).read_text())


def test_every_route_kind_is_documented_or_excused() -> None:
    assert set(RouteKind) == set(SERVED) | set(UNDOCUMENTED)


def test_every_served_public_route_is_in_openapi() -> None:
    paths = load("openapi.json")["paths"]
    for kind, sample in SERVED.items():
        path = sample.replace("{path}", "x")
        documented = sample.replace(TOKEN, "{token}")
        assert documented in paths, kind
        for method in paths[documented]:
            assert classify(method.upper(), path).kind is kind, (method, path)
    for path, item in paths.items():
        for method in item:
            probe = path.replace("{token}", TOKEN).replace("{path}", "x")
            assert classify(method.upper(), probe).kind in SERVED, (method, path)


def test_every_public_route_documents_the_answers_every_route_can_give() -> None:
    for path, item in load("openapi.json")["paths"].items():
        for method, operation in item.items():
            assert {"308", "500"} <= set(operation["responses"]), (method, path)


def test_every_listener_and_public_method_is_documented() -> None:
    paths = load("openapi.json")["paths"]
    assert set(paths["/r/{token}/{path}"]) == {"get", "head"}
    assert set(paths["/v1/connect"]) == {"get"}
    for path in ("/add", "/v1/contract", "/v1/health"):
        assert set(paths[path]) == {"get", "head"}


def test_every_admin_route_is_in_the_admin_document() -> None:
    documented = {
        (method.upper(), path)
        for path, item in load("admin-openapi.json")["paths"].items()
        for method in item
    }
    served = {
        (method, f"/admin/v1{route.path}")
        for route in admin_router.routes
        for method in getattr(route, "methods", None) or ()
    }
    assert served and served == documented
    for path, item in load("admin-openapi.json")["paths"].items():
        for method, operation in item.items():
            assert {"308", "401", "404", "405", "500"} <= set(operation["responses"]), (
                method,
                path,
            )

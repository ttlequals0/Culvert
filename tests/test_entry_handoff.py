"""The Worker entry run against stand-ins for the Workers runtime: what it hands the Durable Object."""

import asyncio
import importlib.util
import sys
import types
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from app.api.listener import OBJECT_LISTEN_PATH, OBJECT_LISTEN_URL, TARGET_HEADER
from app.api.router import Route, RouteKind
from app.config import Settings
from app.contract import FORWARDED_HEADERS
from app.core import failures, frames
from app.core.pending import PendingTable
from app.core.relay_object import Abort, End, Fail

ENTRY = Path(__file__).resolve().parent.parent / "backend" / "entry.py"
TOKEN = "a1" * 32
PATH = f"/r/{TOKEN}/example-podcast/episode-a1b2c3d4e5f6.mp3"
QUERY = "key=feedkey&t=1"


class FakeHeaders:
    def __init__(self, source: Any = None) -> None:
        self.store: dict[str, str] = dict(getattr(source, "store", source or {}))

    def get(self, name: str) -> str | None:
        return self.store.get(name.lower())

    def set(self, name: str, value: str) -> None:
        self.store[name.lower()] = value

    def delete(self, name: str) -> None:
        self.store.pop(name.lower(), None)


class FakeJsRequest:
    def __init__(self, url: str, init: dict[str, Any]) -> None:
        self.url, self.init = url, init
        self.headers = init["headers"]

    @classmethod
    def new(cls, url: str, init: dict[str, Any]) -> FakeJsRequest:
        return cls(url, init)


class FakeError:
    def __init__(self, message: str) -> None:
        self.message = message

    @classmethod
    def new(cls, message: str) -> FakeError:
        return cls(message)


class FakeResponse:
    def __init__(self, body: Any = None, status: int = 200, headers: Any = None) -> None:
        self.status = status


class Base:
    def __init__(self, *args: Any) -> None:
        pass


def runtime_modules() -> dict[str, types.ModuleType]:
    js = types.ModuleType("js")
    js.Object = types.SimpleNamespace(fromEntries=None)  # type: ignore[attr-defined]
    for name in (
        "AbortSignal DataView FixedLengthStream TransformStream Uint8Array WebSocketPair "
        "WebSocketRequestResponsePair clearTimeout setTimeout Response"
    ).split():
        setattr(js, name, object())
    js.Headers = FakeHeaders  # type: ignore[attr-defined]
    js.Headers.new = FakeHeaders  # type: ignore[attr-defined]
    js.Request = FakeJsRequest  # type: ignore[attr-defined]
    js.Error = FakeError  # type: ignore[attr-defined]
    ffi = types.ModuleType("pyodide.ffi")
    ffi.create_proxy = lambda fn: fn  # type: ignore[attr-defined]
    ffi.to_js = lambda value, **_: value  # type: ignore[attr-defined]
    workers = types.ModuleType("workers")
    workers.DurableObject = Base  # type: ignore[attr-defined]
    workers.WorkerEntrypoint = Base  # type: ignore[attr-defined]
    workers.Response = FakeResponse  # type: ignore[attr-defined]
    workers.asgi = object()  # type: ignore[attr-defined]
    workers.fetch = object()  # type: ignore[attr-defined]
    return {
        "js": js,
        "pyodide": types.ModuleType("pyodide"),
        "pyodide.ffi": ffi,
        "workers": workers,
    }


@pytest.fixture
def entry(monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    for name, module in runtime_modules().items():
        monkeypatch.setitem(sys.modules, name, module)
    spec = importlib.util.spec_from_file_location("entry_under_test", ENTRY)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    yield module


class Source:
    """A Worker-side request: the wrapper with a JS request behind it."""

    def __init__(self, headers: dict[str, str], url: str, cf: Any = None) -> None:
        self.js_object = types.SimpleNamespace(
            headers=FakeHeaders(headers), url=url, method="GET", signal="signal"
        )
        self.cf = cf


class Stub:
    def __init__(self) -> None:
        self.received: list[Any] = []

    async def fetch(self, request: Any) -> str:
        self.received.append(request)
        return "answered"


def listen(entry: Any, monkeypatch: pytest.MonkeyPatch, source: Source) -> Stub:
    stub = Stub()

    async def handoff(*_args: Any) -> tuple[str, str]:
        return "ab" * 32, ""

    monkeypatch.setattr(entry, "handoff_for", handoff)
    monkeypatch.setattr(entry, "D1Database", lambda _db: None)
    namespace = types.SimpleNamespace(idFromName=lambda name: name, get=lambda _id: stub)
    worker = entry.Default()
    worker.env = types.SimpleNamespace(RELAY=namespace, DB=None)
    route = Route(RouteKind.LISTENER, token=TOKEN, rest=PATH[len(f"/r/{TOKEN}") :])
    answer = asyncio.run(worker.listen(source, route, Settings()))
    assert answer == "answered"
    return stub


def test_the_object_gets_the_fixed_url_and_never_the_public_path_or_query(
    entry: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = Source({"range": "bytes=0-"}, f"https://example.com{PATH}?{QUERY}")
    sent = listen(entry, monkeypatch, source).received[0]
    assert sent.url == OBJECT_LISTEN_URL
    for part in (PATH, QUERY, TOKEN, "example-podcast", "a1b2c3d4e5f6"):
        assert part not in sent.url
    assert sent.headers.get(TARGET_HEADER) == f"{PATH}?{QUERY}"
    assert sent.init["method"] == "GET" and sent.init["signal"] == "signal"
    assert sent.headers.get("range") == "bytes=0-"


def test_the_target_header_is_overwritten_when_a_listener_sends_one(
    entry: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = Source({TARGET_HEADER: "/r/spoofed/x"}, f"https://example.com{PATH}")
    sent = listen(entry, monkeypatch, source).received[0]
    assert sent.headers.get(TARGET_HEADER) == PATH


def test_the_clients_own_accept_encoding_replaces_the_edge_rewritten_one(
    entry: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    cf = types.SimpleNamespace(clientAcceptEncoding="br")
    source = Source({"accept-encoding": "gzip"}, f"https://example.com{PATH}", cf)
    assert listen(entry, monkeypatch, source).received[0].headers.get("accept-encoding") == "br"
    bare = Source(
        {"accept-encoding": "gzip"}, f"https://example.com{PATH}", types.SimpleNamespace()
    )
    assert listen(entry, monkeypatch, bare).received[0].headers.get("accept-encoding") is None


def test_the_target_header_never_reaches_the_instance() -> None:
    assert TARGET_HEADER not in FORWARDED_HEADERS
    sent = {TARGET_HEADER: PATH, "range": "bytes=0-"}
    forwarded = frames.forwarded_headers(sent.get, FORWARDED_HEADERS)
    assert forwarded == {"range": "bytes=0-"}


class ObjectRequest:
    def __init__(self, url: str, headers: dict[str, str], method: str = "GET") -> None:
        self.url, self.headers, self.method = url, FakeHeaders(headers), method


def handle(entry: Any, request: ObjectRequest) -> Any:
    seen: list[tuple[str, str]] = []
    relay = entry.Relay.__new__(entry.Relay)

    async def listen_(_request: Any, route: Route, query: str) -> str:
        seen.append((route.rest, query))
        return "listened"

    async def accept(_request: Any) -> str:
        return "accepted"

    relay.listen, relay.accept = listen_, accept  # type: ignore[method-assign]
    answer = asyncio.run(relay.handle(request))
    return answer, seen


def test_the_object_reads_path_and_query_from_the_header(entry: Any) -> None:
    request = ObjectRequest(OBJECT_LISTEN_URL, {TARGET_HEADER: f"{PATH}?{QUERY}"})
    answer, seen = handle(entry, request)
    assert answer == "listened" and seen == [(PATH[len(f"/r/{TOKEN}") :], QUERY)]


@pytest.mark.parametrize("target", ["", "/v1/connect", "/r/short/x", "/admin/v1/instances"])
def test_the_listen_url_with_a_bad_target_is_a_404(entry: Any, target: str) -> None:
    answer, seen = handle(entry, ObjectRequest(OBJECT_LISTEN_URL, {TARGET_HEADER: target}))
    assert answer.status == 404 and not seen


def test_the_header_means_nothing_on_the_connect_url(entry: Any) -> None:
    request = ObjectRequest("https://relay.internal/v1/connect", {TARGET_HEADER: PATH})
    answer, seen = handle(entry, request)
    assert answer == "accepted" and not seen
    assert urlsplit_path(OBJECT_LISTEN_URL) == OBJECT_LISTEN_PATH


def urlsplit_path(url: str) -> str:
    return "/" + url.split("/", 3)[3]


# An abort carries the error class as its only reason.


class Writer:
    def __init__(self) -> None:
        self.calls: list[tuple[str, Any]] = []

    async def abort(self, reason: Any = None) -> None:
        self.calls.append(("abort", reason))

    async def close(self) -> None:
        self.calls.append(("close", None))


def relay_with_stream(entry: Any) -> tuple[Any, Any, Writer]:
    relay = entry.Relay.__new__(entry.Relay)
    relay.pending = PendingTable()
    item = relay.pending.add(1, 7, asyncio.new_event_loop().create_future())
    item.writer = Writer()
    return relay, item, item.writer


@pytest.mark.parametrize("error", ["socket_closed", "stalled", "idle", "lifetime", "rotate_failed"])
def test_an_abort_action_gives_the_writer_its_error_class_as_the_reason(
    entry: Any, error: str
) -> None:
    relay, _item, writer = relay_with_stream(entry)
    asyncio.run(relay.run([Abort(7, 200, 10, error)], 1))
    assert [(kind, getattr(reason, "message", None)) for kind, reason in writer.calls] == [
        ("abort", error)
    ]


def test_a_failed_head_aborts_with_the_answers_error_class(entry: Any) -> None:
    relay, _item, writer = relay_with_stream(entry)
    asyncio.run(relay.run([Fail(7, failures.ORIGIN_ERROR)], 1))
    assert writer.calls[0][1].message == failures.error_class(failures.ORIGIN_ERROR)


def test_a_listener_that_left_aborts_with_listener_gone(entry: Any) -> None:
    relay, item, writer = relay_with_stream(entry)
    relay.core = types.SimpleNamespace(on_listener_gone=lambda *_: [])

    async def arm() -> None:
        return None

    relay.arm = arm  # type: ignore[method-assign]
    asyncio.run(relay.gone(item))
    assert writer.calls[0][1].message == "listener_gone"


def test_a_clean_end_closes_the_writer_without_a_reason(entry: Any) -> None:
    relay, _item, writer = relay_with_stream(entry)
    asyncio.run(relay.run([End(7, 200, 10)], 1))
    assert writer.calls == [("close", None)]


def test_a_writer_that_already_left_is_not_an_error(entry: Any) -> None:
    relay, item, writer = relay_with_stream(entry)

    async def refuse(_reason: Any = None) -> None:
        raise RuntimeError("closed")

    writer.abort = refuse  # type: ignore[method-assign]
    asyncio.run(relay.finish(item, "socket_closed"))

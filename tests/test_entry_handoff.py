"""The Worker entry run against stand-ins for the Workers runtime: what it hands the Durable Object."""

import asyncio
import importlib.util
import sys
import types
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from app.api.listener import (
    ENCODING_HEADER,
    OBJECT_ENDED_URL,
    OBJECT_LISTEN_URL,
    STREAM_HEADER,
    TARGET_HEADER,
    declared_length,
    is_watched,
    mark_watched,
)
from app.api.router import Route, RouteKind, classify
from app.config import WATCH_MIN_BYTES, Settings
from app.contract import FORWARDED_HEADERS
from app.core import failures, frames
from app.core.pending import PendingTable
from app.core.relay_object import Abort, End, Fail, Head

ENTRY = Path(__file__).resolve().parent.parent / "backend" / "entry.py"
TOKEN = "a1" * 32
PATH = f"/r/{TOKEN}/example-podcast/episode-a1b2c3d4e5f6.mp3"
QUERY = "key=feedkey&t=1"


class FakeHeaders:
    def __init__(self, source: Any = None) -> None:
        self.store: dict[str, str] = dict(getattr(source, "store", source))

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


class FakeProxy:
    def __init__(self, target: Any) -> None:
        self.target = target

    def __call__(self, *args: Any) -> Any:
        return self.target(*args)

    def destroy(self) -> None:
        return None


class FakeController:
    def __init__(self) -> None:
        self.signal = "pipe-signal"
        self.reasons: list[Any] = []

    @classmethod
    def new(cls) -> FakeController:
        return cls()

    def abort(self, reason: Any) -> None:
        self.reasons.append(reason)


class FakeStream:
    def __init__(self, length: int | None = None) -> None:
        self.length = length
        self.writable, self.readable = "writable", self

    @classmethod
    def new(cls, length: int | None = None) -> FakeStream:
        return cls(length)


class FakeIdentityStream(FakeStream):
    pass


class FakeJsResponse:
    def __init__(self, body: Any, init: dict[str, Any]) -> None:
        self.body, self.init = body, init

    @classmethod
    def new(cls, body: Any, init: dict[str, Any]) -> FakeJsResponse:
        return cls(body, init)


class FakeResponse:
    def __init__(self, body: Any = None, status: int = 200, headers: Any = None) -> None:
        self.body, self.status = body, status


class Base:
    def __init__(self, *args: Any) -> None:
        pass


def runtime_modules() -> dict[str, types.ModuleType]:
    js = types.ModuleType("js")
    js.Object = types.SimpleNamespace(fromEntries=None)  # type: ignore[attr-defined]
    for name in (
        "AbortSignal DataView Uint8Array WebSocketPair "
        "WebSocketRequestResponsePair clearTimeout setTimeout"
    ).split():
        setattr(js, name, object())
    js.AbortController = FakeController  # type: ignore[attr-defined]
    js.FixedLengthStream = FakeStream  # type: ignore[attr-defined]
    js.TransformStream = FakeStream  # type: ignore[attr-defined]
    js.IdentityTransformStream = FakeIdentityStream  # type: ignore[attr-defined]
    js.Response = FakeJsResponse  # type: ignore[attr-defined]
    js.Headers = types.SimpleNamespace(new=FakeHeaders)  # type: ignore[attr-defined]
    js.Request = FakeJsRequest  # type: ignore[attr-defined]
    js.Error = FakeError  # type: ignore[attr-defined]
    ffi = types.ModuleType("pyodide.ffi")
    ffi.create_proxy = FakeProxy  # type: ignore[attr-defined]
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


class ObjectResponse:
    """The object's answer: the wrapper with a JS response behind it."""

    def __init__(self, headers: dict[str, str] | None = None, body: Any = None) -> None:
        self.js_object = types.SimpleNamespace(
            headers=FakeHeaders(headers or {}), body=body, status=200
        )


class Stub:
    def __init__(self) -> None:
        self.received: list[Any] = []

    async def fetch(self, request: Any) -> Any:
        self.received.append(request)
        return ObjectResponse()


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
    assert isinstance(answer, ObjectResponse)
    return stub


def test_the_object_gets_the_fixed_url_and_never_the_public_path_or_query(
    entry: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = Source({"range": "bytes=0-"}, f"https://example.com{PATH}?{QUERY}")
    sent = listen(entry, monkeypatch, source).received[0]
    assert sent.url == OBJECT_LISTEN_URL
    assert sent.headers.get(TARGET_HEADER) == f"{PATH}?{QUERY}"
    assert sent.init["method"] == "GET" and sent.init["signal"] == "signal"
    assert sent.init["redirect"] == "manual"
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


# A watched stream: the Worker holds the listener's connection so the object's request can end first.


class Body:
    def __init__(self) -> None:
        self.piped: list[tuple[Any, Any]] = []

    def pipeTo(self, writable: Any, opts: Any) -> Body:
        self.piped.append((writable, opts))
        return self

    def catch(self, _handler: Any) -> None:
        return None


class EndedStub:
    """The object's answer to the `ended` request, or the exception that ends the wait."""

    def __init__(self, text: str = "", error: Exception | None = None) -> None:
        self.text, self.error = text, error
        self.received: list[Any] = []

    async def fetch(self, request: Any) -> Any:
        self.received.append(request)
        if self.error is not None:
            raise self.error

        async def text() -> str:
            return self.text

        return types.SimpleNamespace(text=text)


@pytest.mark.parametrize(
    ("has_body", "length", "watched"),
    [
        (False, "", False),
        (False, str(WATCH_MIN_BYTES * 2), False),
        (True, str(WATCH_MIN_BYTES - 1), False),
        (True, str(WATCH_MIN_BYTES), False),
        (True, str(WATCH_MIN_BYTES + 1), True),
        (True, "", True),
        (True, "abc", True),
        (True, "-5", True),
    ],
)
def test_a_body_is_watched_only_when_unsized_or_above_the_threshold(
    has_body: bool, length: str, watched: bool
) -> None:
    assert is_watched(has_body, length) is watched


def held(entry: Any, headers: dict[str, str]) -> tuple[Any, Body, EndedStub, Any]:
    body, stub = Body(), EndedStub()
    resp = ObjectResponse({STREAM_HEADER: "abcd", **headers}, body)

    async def build() -> Any:
        worker = entry.Default()
        worker.ctx = types.SimpleNamespace(waitUntil=lambda _task: None)
        return worker.hold(stub, resp.js_object, "abcd", "listener-signal")

    return asyncio.run(build()), body, stub, resp


def test_a_watched_response_is_rebuilt_without_the_internal_header(entry: Any) -> None:
    out, body, _stub, resp = held(entry, {"content-length": "2097152", "etag": '"a1"'})
    built = out.body
    assert built.init["headers"].get(STREAM_HEADER) is None
    assert built.init["headers"].get("etag") == '"a1"' and built.init["status"] == 200
    assert resp.js_object.headers.get(STREAM_HEADER) == "abcd"  # the original is untouched
    assert body.piped[0][0] == "writable" and isinstance(built.body, FakeStream)


def test_a_numeric_length_keeps_content_length_and_an_unknown_one_does_not(entry: Any) -> None:
    sized, *_ = held(entry, {"content-length": "2097152"})
    assert sized.body.body.length == 2097152
    unsized, *_ = held(entry, {})
    assert unsized.body.body.length is None
    # a plain TransformStream here left some listeners waiting seconds for the end of an aborted body
    assert type(unsized.body.body) is FakeIdentityStream and type(sized.body.body) is FakeStream


def test_an_encoded_body_is_passed_through_as_sent(entry: Any) -> None:
    encoded, *_ = held(entry, {"content-length": "120", ENCODING_HEADER: "gzip"})
    assert encoded.body.init["encodeBody"] == "manual"
    assert encoded.body.init["headers"].get("content-encoding") == "gzip"
    assert encoded.body.init["headers"].get(ENCODING_HEADER) is None
    plain, *_ = held(entry, {"content-length": "2097152"})
    assert "encodeBody" not in plain.body.init


def end_wait(entry: Any, stub: EndedStub) -> FakeController:
    controller = FakeController()
    asyncio.run(entry.Default().abort_on_failed_end(stub, "abcd", "listener-signal", controller))
    return controller


@pytest.mark.parametrize("error", ["stalled", "idle", "lifetime", "socket_closed", "listener_gone"])
def test_a_failed_ending_aborts_the_pipe_with_the_error_class(entry: Any, error: str) -> None:
    stub = EndedStub(error)
    controller = end_wait(entry, stub)
    assert [r.message for r in controller.reasons] == [error]
    sent = stub.received[0]
    assert sent.url == OBJECT_ENDED_URL and sent.headers[STREAM_HEADER] == "abcd"
    assert sent.init["method"] == "POST" and sent.init["signal"] == "listener-signal"


def test_a_normal_ending_leaves_the_pipe_alone(entry: Any) -> None:
    assert end_wait(entry, EndedStub("")).reasons == []


def test_a_wait_that_fails_because_the_listener_left_aborts_nothing(entry: Any) -> None:
    assert end_wait(entry, EndedStub(error=RuntimeError("aborted"))).reasons == []


def ended(relay: Any, identity: str) -> Any:
    request = ObjectRequest(OBJECT_ENDED_URL, {STREAM_HEADER: identity}, "POST")
    return asyncio.run(relay.handle(request))


def test_the_object_answers_an_unknown_identity_at_once(entry: Any) -> None:
    relay = entry.Relay.__new__(entry.Relay)
    relay.pending = PendingTable()
    assert ended(relay, "").body == "" and ended(relay, "nope").body == ""


def test_the_object_answers_when_the_watched_stream_ends(entry: Any) -> None:
    async def scenario() -> tuple[str, str]:
        relay = entry.Relay.__new__(entry.Relay)
        relay.pending = PendingTable()
        item = relay.pending.add(1, 7, asyncio.get_running_loop().create_future())
        item.writer = Writer()
        identity = relay.pending.watch(item)
        request = ObjectRequest(OBJECT_ENDED_URL, {STREAM_HEADER: identity}, "POST")
        waiting = asyncio.ensure_future(relay.handle(request))
        await asyncio.sleep(0)
        assert not waiting.done()
        await relay.finish(item, "stalled")
        assert relay.pending.waiter(identity) is None and item.ended is not None
        assert item.ended.done()  # no waiter is left behind
        late = await relay.handle(request)  # asked again after the end
        return (await waiting).body, late.body

    assert asyncio.run(scenario()) == ("stalled", "")


def test_the_ended_url_is_not_a_listener_route(entry: Any) -> None:
    answer, seen = handle(entry, ObjectRequest(OBJECT_LISTEN_URL, {TARGET_HEADER: "/ended"}))
    assert answer.status == 404 and not seen
    assert classify("GET", "/ended").kind is RouteKind.NOT_FOUND
    assert OBJECT_ENDED_URL != OBJECT_LISTEN_URL


def test_the_head_action_marks_a_watched_response_and_counts_the_second_request(
    entry: Any,
) -> None:
    async def scenario() -> list[tuple[bool, str | None]]:
        relay = entry.Relay.__new__(entry.Relay)
        relay.pending = PendingTable()
        counted: list[int] = []
        relay.core = types.SimpleNamespace(count_watch_request=lambda: counted.append(1))
        relay.open_body = lambda *_: "body"  # type: ignore[method-assign]
        seen = []
        for size in ("100", str(WATCH_MIN_BYTES + 1), ""):
            item = relay.pending.add(1, len(seen) + 1, asyncio.get_running_loop().create_future())
            headers = {"content-length": size} if size else {}
            await relay.run([Head(item.id, 200, headers, True)], 1)
            _status, sent, _body = item.head.result()
            seen.append((STREAM_HEADER in sent, item.watch_id))
        assert len(counted) == 2
        return seen

    seen = asyncio.run(scenario())
    assert [flag for flag, _ in seen] == [False, True, True]


def test_a_watched_response_hides_its_content_encoding_from_the_runtime() -> None:
    sent = mark_watched({"content-encoding": "gzip", "etag": '"a1"'}, "abcd")
    assert sent == {"etag": '"a1"', STREAM_HEADER: "abcd", ENCODING_HEADER: "gzip"}
    assert mark_watched({"etag": '"a1"'}, "abcd") == {"etag": '"a1"', STREAM_HEADER: "abcd"}


@pytest.mark.parametrize(
    ("value", "length"), [("0", 0), ("2097152", 2097152), ("", None), ("abc", None), ("-5", None)]
)
def test_declared_length_accepts_only_plain_digits(value: str, length: int | None) -> None:
    assert declared_length(value) == length


def watched_relay(entry: Any) -> Any:
    relay = entry.Relay.__new__(entry.Relay)
    relay.pending = PendingTable()
    return relay


def ended_after(entry: Any, error: str | None) -> tuple[str, str]:
    """What a stream-ended request hears when it arrives after the stream already ended."""

    async def scenario() -> tuple[str, str]:
        relay = watched_relay(entry)
        item = relay.pending.add(1, 7, asyncio.get_running_loop().create_future())
        item.writer = Writer()
        identity = relay.pending.watch(item)
        await relay.finish(item, error)
        request = ObjectRequest(OBJECT_ENDED_URL, {STREAM_HEADER: identity}, "POST")
        first = await relay.handle(request)
        return first.body, (await relay.handle(request)).body

    return asyncio.run(scenario())


@pytest.mark.parametrize("error", ["origin_error", "socket_closed", "stalled"])
def test_a_late_ended_request_hears_the_real_failed_ending_once(entry: Any, error: str) -> None:
    assert ended_after(entry, error) == (error, "")


def test_a_late_ended_request_for_a_normal_ending_hears_nothing(entry: Any) -> None:
    assert ended_after(entry, None) == ("", "")


def test_a_wait_task_is_kept_alive_and_registered_with_the_runtime(entry: Any) -> None:
    waits: list[Any] = []

    async def scenario() -> int:
        worker = entry.Default()
        worker.ctx = types.SimpleNamespace(waitUntil=waits.append)
        worker.hold(EndedStub(), ObjectResponse({STREAM_HEADER: "a"}, Body()).js_object, "a", "s")
        return len(entry._WAITS)

    assert asyncio.run(scenario()) == 1 and len(waits) == 1

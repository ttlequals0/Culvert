"""Cloudflare Worker entry point and the only file that imports the Workers runtime.

The Worker answers every request that needs no instance. The Durable Object holds the instance's
socket and carries out the actions the logic in app.core.relay_object returns.
"""

import asyncio
import json
import math
import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit

from js import (  # type: ignore[import-not-found]
    AbortController,
    AbortSignal,
    DataView,
    FixedLengthStream,
    Headers,
    IdentityTransformStream,
    Object,
    TransformStream,
    Uint8Array,
    WebSocketPair,
    WebSocketRequestResponsePair,
    clearTimeout,
    setTimeout,
)
from js import Error as JsError
from js import Request as JsRequest
from js import Response as JsResponse
from pyodide.ffi import create_proxy, to_js  # type: ignore[import-not-found]
from workers import (  # type: ignore[import-not-found]
    DurableObject,
    Response,
    WorkerEntrypoint,
    asgi,
    fetch,
)

from app.api.add_page import ADD_HEADERS, ADD_HTML
from app.api.admin.app import app as admin_app
from app.api.contract import contract_payload
from app.api.health import health_payload
from app.api.listener import (
    ENCODING_HEADER,
    OBJECT_ENDED_URL,
    OBJECT_LISTEN_URL,
    STREAM_HEADER,
    TARGET_HEADER,
    client_accept_encoding,
    connect_refusal,
    declared_length,
    forwarding_getter,
    handoff_for,
    insecure_redirect,
    is_watched,
    mark_watched,
    split_target,
    target_of,
)
from app.api.router import Route, RouteKind, classify
from app.config import Secrets, Settings, secrets_from_vars, settings_from_vars
from app.contract import CONNECT_HEADERS, PING_TEXT, PONG_TEXT
from app.core import failures
from app.core.connect import parse_connect
from app.core.database import D1Database
from app.core.identity import sha256_hex
from app.core.pending import Pending, PendingTable
from app.core.relay_object import (
    Abort,
    Action,
    CloseAll,
    CloseCurrent,
    ClosePrevious,
    End,
    Fail,
    Head,
    Opened,
    RelayCore,
    SendText,
    Write,
)
from app.core.storage import SqlKeyValue
from app.services.admin import AdminContext
from app.services.limits import kill_switch_answer
from app.services.maintenance import run_hourly
from app.utils.log import log_event
from app.utils.security import admin_token_ok, secret_usable

JSON_HEADERS = {"content-type": "application/json"}
CONTROL_URL = "https://relay.internal/control/refresh"
WEBHOOK_TIMEOUT_MS = 10_000
# setTimeout fires at once for a delay past a signed 32-bit number of milliseconds.
MAX_TIMER_MS = 2**31 - 1
LISTEN_PATH = urlsplit(OBJECT_LISTEN_URL).path
ENDED_PATH = urlsplit(OBJECT_ENDED_URL).path


def start_timer(seconds: float, callback: Callable[[], None]) -> Callable[[], None]:
    """Start a JS timer. Returns a function that clears it, safe to call repeatedly."""
    # Not asyncio: a cancelled Pyodide timer stays pending and blocks hibernation.
    proxy = create_proxy(callback)
    handle = setTimeout(proxy, min(math.ceil(seconds * 1000), MAX_TIMER_MS))
    cleared = False

    def clear() -> None:
        nonlocal cleared
        if not cleared:
            cleared = True  # proxy.destroy() may run only once
            clearTimeout(handle)
            proxy.destroy()

    return clear


def timer_future(seconds: float) -> tuple[asyncio.Future[None], Callable[[], None]]:
    """Return a future that resolves after the delay, and the function that clears its timer."""
    fired: asyncio.Future[None] = asyncio.get_running_loop().create_future()
    return fired, start_timer(seconds, lambda: fired.done() or fired.set_result(None))


async def sleep(seconds: float) -> None:
    """Sleep on a JS timer that is cleared when the task is cancelled."""
    fired, clear = timer_future(seconds)
    try:
        await fired
    finally:
        clear()


async def head_arrived(head: asyncio.Future[Any], timeout: float) -> bool:
    """Wait for the response head up to the timeout. The timer is cleared on every path."""
    fired, clear = timer_future(timeout)
    try:
        await asyncio.wait([head, fired], return_when=asyncio.FIRST_COMPLETED)
    finally:
        clear()
    return head.done()


_IGNORE: Any = None
# Holds the waits on stream endings, so a task is not collected before it settles.
_WAITS: set[asyncio.Future[Any]] = set()


def ignore_rejection() -> Any:
    """One shared JS callback that swallows a rejection, so no proxy is made per response."""
    global _IGNORE
    if _IGNORE is None:
        _IGNORE = create_proxy(lambda _error: None)
    return _IGNORE


def load_settings(env: Any) -> Settings:
    return settings_from_vars(lambda name: getattr(env, name, None))


def load_secrets(env: Any) -> Secrets:
    return secrets_from_vars(lambda name: getattr(env, name, None))


def py(value: Any) -> Any:
    """A JavaScript proxy as its Python equivalent. Plain Python values pass through."""
    convert = getattr(value, "to_py", None)
    return convert() if callable(convert) else value


def refusal(answer: failures.Answer) -> Any:
    """A failure on the connect path, which no listener sees."""
    return Response("", status=answer.status, headers=failures.answer_headers(answer))


def reply(answer: failures.Answer) -> Any:
    headers = failures.listener_headers(failures.answer_headers(answer))
    return Response("", status=answer.status, headers=headers)


def relayed(readable: Any, status: int, headers: dict[str, str]) -> Any:
    """The app's response. An encoded body is passed as-is, or the runtime would encode it again."""
    if "content-encoding" not in headers:
        return Response(readable, status=status, headers=headers)
    init = {"status": status, "headers": headers, "encodeBody": "manual"}
    return Response(JsResponse.new(readable, to_js(init, dict_converter=Object.fromEntries)))


def json_reply(payload: Any) -> Any:
    return Response(json.dumps(payload), headers=JSON_HEADERS)


def object_for(env: Any, token_hash: str) -> Any:
    namespace = env.RELAY
    return namespace.get(namespace.idFromName(token_hash))


def object_listen_request(request: Any) -> Any:
    """The listener's request re-addressed to the fixed internal URL, its real target in a header."""
    source = request.js_object
    headers = Headers.new(source.headers)
    headers.set(TARGET_HEADER, target_of(str(source.url)))  # overwrites a listener's own value
    # The edge rewrites accept-encoding and keeps the client's value in `cf`, which a new request lacks.
    accept = client_accept_encoding(getattr(request, "cf", None), headers.get("accept-encoding"))
    if accept is None:
        headers.delete("accept-encoding")
    else:
        headers.set("accept-encoding", accept)
    init = {
        "method": source.method,
        "headers": headers,
        "signal": source.signal,
        "redirect": "manual",
    }
    return JsRequest.new(OBJECT_LISTEN_URL, to_js(init, dict_converter=Object.fromEntries))


async def refresh_object(env: Any, token_hash: str) -> bool:
    """Tell an instance's object that a ban or a limit changed. True when it answered."""
    try:
        init = to_js({"method": "POST"}, dict_converter=Object.fromEntries)
        response = await object_for(env, token_hash).fetch(JsRequest.new(CONTROL_URL, init))
    except Exception as exc:
        log_event("admin", 500, 0, f"signal_{type(exc).__name__}")
        raise
    return int(response.status) == 204


class WebhookSender:
    async def post(self, url: str, body: bytes, headers: dict[str, str]) -> int:
        response = await fetch(
            url,
            method="POST",
            headers=headers,
            body=body.decode("utf-8"),
            redirect="manual",
            signal=AbortSignal.timeout(WEBHOOK_TIMEOUT_MS),
        )
        return int(response.status)


def attachment(ws: Any) -> dict[str, int]:
    """The epoch and next stream id kept on a socket across hibernation."""
    stored = ws.deserializeAttachment()
    return {} if stored is None else dict(py(stored))


def attach(ws: Any, epoch: int, next_id: int) -> None:
    ws.serializeAttachment(
        to_js({"epoch": epoch, "next_id": next_id}, dict_converter=Object.fromEntries)
    )


class Default(WorkerEntrypoint):  # type: ignore[misc]
    async def fetch(self, request: Any) -> Any:
        """No exception leaves the Worker: it is logged by class name and answered 500."""
        try:
            return await self.handle(request)
        except Exception as exc:
            log_event("worker", 500, 0, type(exc).__name__)
            return reply(failures.INTERNAL_ERROR)

    async def handle(self, request: Any) -> Any:
        settings = load_settings(self.env)
        if (insecure := insecure_redirect(request.url, settings)) is not None:
            log_event("worker", insecure.status, 0, "insecure")
            return reply(insecure)
        route = classify(request.method, urlsplit(request.url).path)
        match route.kind:
            case RouteKind.ADMIN:
                return await self.admin(request, settings)
            case RouteKind.HEALTH:
                return json_reply(health_payload(settings.environment))
            case RouteKind.CONTRACT:
                return json_reply(contract_payload(settings))
            case RouteKind.ADD:
                log_event("add", 200, 0)
                return Response(ADD_HTML, headers=ADD_HEADERS)
            case RouteKind.CONNECT if not settings.quotas.kill_switch:
                return await self.connect(request, settings)
            case RouteKind.LISTENER if not settings.quotas.kill_switch:
                return await self.listen(request, route, settings)
            case RouteKind.CONNECT | RouteKind.LISTENER:
                answer = kill_switch_answer(settings)
                log_event("worker", answer.status, 0, failures.error_class(answer))
                return reply(answer) if route.kind is RouteKind.LISTENER else refusal(answer)
            case RouteKind.METHOD_NOT_ALLOWED:
                answer = failures.METHOD_NOT_ALLOWED
            case _:
                answer = failures.NOT_FOUND
        log_event("worker", answer.status, 0, failures.error_class(answer))
        return reply(answer)

    async def connect(self, request: Any, settings: Settings) -> Any:
        headers = {name: request.headers.get(name) or "" for name in CONNECT_HEADERS}
        parsed = parse_connect(headers)
        upgrade = (request.headers.get("upgrade") or "").lower()
        if isinstance(parsed, failures.Answer) or upgrade != "websocket":
            answer = parsed if isinstance(parsed, failures.Answer) else failures.BAD_REQUEST
            log_event("connect", answer.status, 0, failures.error_class(answer))
            return refusal(answer)
        switched = await connect_refusal(D1Database(self.env.DB), settings)
        if switched is not None:
            log_event("connect", switched.status, 0, failures.error_class(switched))
            return refusal(switched)
        return await object_for(self.env, sha256_hex(parsed.token)).fetch(request)

    async def listen(self, request: Any, route: Route, settings: Settings) -> Any:
        handoff, error = await handoff_for(
            D1Database(self.env.DB), route.token, time.time(), settings
        )
        if isinstance(handoff, failures.Answer):
            log_event("listener", handoff.status, 0, error)
            return reply(handoff)
        stub = object_for(self.env, handoff)
        resp = await stub.fetch(object_listen_request(request))
        js = resp.js_object
        stream_id = js.headers.get(STREAM_HEADER)
        if not stream_id:
            return resp
        return self.hold(stub, js, stream_id, request.js_object.signal)

    def hold(self, stub: Any, resp: Any, stream_id: str, signal: Any) -> Any:
        """Pipe a watched body to the listener from the Worker, so the object's request can end first."""
        size = declared_length(resp.headers.get("content-length") or "")
        # Not TransformStream: a pipe abort over it can leave the listener's end waiting for seconds.
        second = FixedLengthStream.new(size) if size is not None else IdentityTransformStream.new()
        controller = AbortController.new()
        opts = to_js({"signal": controller.signal}, dict_converter=Object.fromEntries)
        resp.body.pipeTo(second.writable, opts).catch(ignore_rejection())
        task = asyncio.ensure_future(self.abort_on_failed_end(stub, stream_id, signal, controller))
        _WAITS.add(task)
        proxy = create_proxy(task)

        def settled(_task: Any) -> None:
            _WAITS.discard(task)
            proxy.destroy()

        task.add_done_callback(settled)
        self.ctx.waitUntil(proxy)
        headers = Headers.new(resp.headers)
        headers.delete(STREAM_HEADER)
        init: dict[str, Any] = {"status": int(resp.status), "headers": headers}
        if encoding := headers.get(ENCODING_HEADER):
            headers.delete(ENCODING_HEADER)
            headers.set("content-encoding", encoding)
            init["encodeBody"] = "manual"  # the bytes are already encoded
        return Response(
            JsResponse.new(second.readable, to_js(init, dict_converter=Object.fromEntries))
        )

    async def abort_on_failed_end(
        self, stub: Any, stream_id: str, signal: Any, controller: Any
    ) -> None:
        """Wait for the object to say how the stream ended, and cut the body when it failed."""
        init = {"method": "POST", "headers": {STREAM_HEADER: stream_id}, "signal": signal}
        try:
            answer = await stub.fetch(
                JsRequest.new(OBJECT_ENDED_URL, to_js(init, dict_converter=Object.fromEntries))
            )
            reason = str(await answer.text())
            if reason:
                controller.abort(JsError.new(reason))
        except Exception:
            return  # the listener left, so there is no body left to cut

    async def admin(self, request: Any, settings: Settings) -> Any:
        """Answer an admin request. The token is checked before the admin app is called."""
        secrets = load_secrets(self.env)
        if not secret_usable(secrets.admin_token):
            log_event("admin", 404, 0, "disabled")
            return reply(failures.NOT_FOUND)
        if not admin_token_ok(request.headers.get("authorization"), secrets.admin_token):
            log_event("admin", 401, 0, "unauthorized")
            return Response(
                json.dumps({"error": "unauthorized"}),
                status=401,
                headers={**JSON_HEADERS, "www-authenticate": "Bearer", "cache-control": "no-store"},
            )
        env = self.env
        context = AdminContext(
            db=D1Database(env.DB),
            settings=settings,
            secrets=secrets,
            signal=lambda token_hash: refresh_object(env, token_hash),
            now=time.time(),
        )
        response = await asgi.fetch(admin_app, request, context)
        log_event("admin", int(response.status), 0)
        return response

    async def scheduled(self, controller: Any, env: Any, ctx: Any) -> None:
        """The hourly trigger. All three parameters are required by the runtime."""
        try:
            await run_hourly(
                D1Database(self.env.DB),
                load_settings(self.env),
                load_secrets(self.env),
                WebhookSender(),
                time.time(),
            )
        except Exception as exc:
            log_event("scheduled", 500, 0, type(exc).__name__)


class Relay(DurableObject):  # type: ignore[misc]
    def __init__(self, ctx: Any, env: Any) -> None:
        super().__init__(ctx, env)
        sql = ctx.storage.sql

        def run(statement: str, params: Any) -> list[dict[str, Any]]:
            return [dict(py(row)) for row in py(sql.exec(statement, *params).toArray())]

        self.core = RelayCore(
            SqlKeyValue(run), D1Database(env.DB), load_settings(env), secrets=load_secrets(env)
        )
        self.pending = PendingTable()
        # Answered by the runtime without waking the object. Set on every wake, as the docs require.
        ctx.setWebSocketAutoResponse(WebSocketRequestResponsePair.new(PING_TEXT, PONG_TEXT))

    def last_ping_at(self, ws: Any) -> float | None:
        """When the runtime last answered a ping on this socket, as epoch seconds, or None."""
        stamp = self.ctx.getWebSocketAutoResponseTimestamp(ws)
        return float(stamp.getTime()) / 1000 if stamp else None  # JS null is falsy

    async def arm(self) -> None:
        """Set the object's one alarm to the earliest due job when that changed."""
        due = self.core.alarm_to_set()
        if due is not None:
            await self.ctx.storage.setAlarm(int(due * 1000))
            self.core.alarm_armed(due)

    async def alarm(self, *_info: Any) -> None:
        """The usage flush, the daily D1 check and idle expiry, whichever are due."""
        try:
            actions = await self.core.on_alarm(len(list(self.ctx.getWebSockets())) > 0)
            await self.run(actions, self.core.epoch)
            log_event("alarm", 200)
        except Exception as exc:
            log_event("alarm", 500, 0, type(exc).__name__)
        try:
            await self.arm()
        except Exception as exc:
            log_event("alarm", 500, 0, type(exc).__name__)

    async def fetch(self, request: Any) -> Any:
        """No exception leaves the object: it is logged by class name and answered 500."""
        try:
            return await self.handle(request)
        except Exception as exc:
            log_event("object", 500, 0, type(exc).__name__)
            return reply(failures.INTERNAL_ERROR)

    async def handle(self, request: Any) -> Any:
        url_path = urlsplit(request.url).path
        if url_path == ENDED_PATH:
            return await self.ended(request)
        if url_path == LISTEN_PATH:
            path, query = split_target(request.headers.get(TARGET_HEADER) or "")
            route = classify(request.method, path)
            if route.kind is not RouteKind.LISTENER:
                return reply(failures.NOT_FOUND)
            return await self.listen(request, route, query)
        route = classify(request.method, url_path)
        if route.kind is RouteKind.CONNECT:
            return await self.accept(request)
        if route.kind is RouteKind.CONTROL:
            actions = await self.core.refresh(len(list(self.ctx.getWebSockets())) > 0)
            await self.run(actions, self.core.epoch)
            await self.arm()
            return Response(None, status=204)
        return reply(failures.NOT_FOUND)

    async def ended(self, request: Any) -> Any:
        """Answer when a watched stream ends: empty for a normal end, else the error class."""
        identity = request.headers.get(STREAM_HEADER) or ""
        waiter = self.pending.waiter(identity)
        if waiter is not None:
            return Response(await waiter)
        return Response(self.pending.take_outcome(identity))  # a stream that already ended

    def current_socket(self) -> Any:
        for ws in self.ctx.getWebSockets():
            if self.core.is_current(attachment(ws).get("epoch", -1)):
                return ws
        return None

    async def accept(self, request: Any) -> Any:
        headers = {name: request.headers.get(name) or "" for name in CONNECT_HEADERS}
        today = datetime.now(UTC).strftime("%Y-%m-%d")
        client_ip = request.headers.get("cf-connecting-ip") or ""
        result = await self.core.connect(headers, today, client_ip)
        if result.refused is not None:
            error = failures.error_class(result.refused) or result.error
            log_event("connect", result.refused.status, 0, error)
            return refusal(result.refused)
        previous = list(self.ctx.getWebSockets())
        client, server = WebSocketPair.new().object_values()
        self.ctx.acceptWebSocket(server)
        try:
            attach(server, result.epoch, 1)
            server.send(result.ready)
            await self.run(result.actions, result.previous_epoch, previous=previous)
            await self.arm()
            log_event("connect", 101)
            return Response(None, status=101, web_socket=client)
        except Exception:
            try:
                server.close(1011, "internal error")
            except Exception as exc:
                log_event("connect", 500, 0, type(exc).__name__)
            raise

    async def listen(self, request: Any, route: Route, query: str) -> Any:
        sock = self.current_socket()
        if sock is not None and self.core.heartbeat_stale(self.last_ping_at(sock)):
            await self.run(self.core.on_stale(), int(attachment(sock)["epoch"]))
            sock = None
        if sock is not None:
            self.core.restore(int(attachment(sock).get("next_id", 1)))
        client_ip = request.headers.get("cf-connecting-ip") or ""
        # The Worker already resolved the client's value from cf into this header.
        accept = request.headers.get("accept-encoding") or None
        opened = self.core.open_stream(
            request.method,
            route.rest,
            query,
            forwarding_getter(request.headers.get, accept),
            client_ip,
            sock is not None,
        )
        if isinstance(opened, failures.Answer):
            log_event("listener", opened.status, 0, failures.error_class(opened))
            await self.arm()
            return reply(opened)
        assert isinstance(opened, Opened)
        epoch = int(attachment(sock)["epoch"])
        item: Pending | None = None
        try:
            attach(sock, epoch, self.core.next_id)
            head: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
            item = self.pending.add(epoch, opened.id, head)
            item.release = self.on_disconnect(request, item)
            await self.run(opened.actions, epoch)
            await self.arm()
            timeout = self.core.settings.limits.response_head_timeout_s
            if not await head_arrived(head, timeout):
                await self.run(self.core.on_head_timeout(epoch, opened.id), epoch)
            outcome = await head
            if isinstance(outcome, failures.Answer):
                return reply(outcome)
            status, headers, readable = outcome
            if self.pending.is_live(item):
                item.watch = asyncio.ensure_future(self.watch(item))
            return relayed(readable, status, failures.listener_headers(headers))
        except Exception:
            await self.release_failed(epoch, opened.id, item)
            raise

    async def release_failed(self, epoch: int, stream_id: int, item: Pending | None) -> None:
        """Release a stream whose listen failed. A failure here is logged, never raised."""
        try:
            if item is not None:
                await self.gone(item)
            else:
                await self.run(self.core.on_listener_gone(epoch, stream_id), epoch)
        except Exception as exc:
            log_event("listener", 500, 0, type(exc).__name__)

    async def watch(self, item: Pending) -> None:
        """End the stream when its listener stalls, its app goes idle or it outlives the lifetime cap."""
        while (delay := self.core.stall_delay(item.epoch, item.id)) is not None:
            if delay > 0:
                await sleep(delay)
            elif actions := self.core.on_stalled(item.epoch, item.id):
                await self.run(actions, item.epoch)
                return

    def on_disconnect(self, request: Any, item: Pending) -> Callable[[], None]:
        """Run `gone` when the listener drops. Returns what removes the listener again."""
        signal = request.js_object.signal
        callback = create_proxy(lambda _event: asyncio.ensure_future(self.gone(item)))
        signal.addEventListener("abort", callback)

        def release() -> None:
            signal.removeEventListener("abort", callback)
            callback.destroy()

        return release

    async def gone(self, item: Pending) -> None:
        """The listener left, or a write to it failed: end its stream and tell the app."""
        if not self.pending.is_live(item):
            return
        self.pending.resolve_head(item, failures.ORIGIN_ERROR)
        await self.finish(item, "listener_gone")
        await self.run(self.core.on_listener_gone(item.epoch, item.id), item.epoch)
        await self.arm()

    async def run(
        self,
        actions: list[Action],
        epoch: int,
        origin: Any = None,
        previous: list[Any] | None = None,
        buffer: Any = None,
    ) -> None:
        """Carry out actions on the streams of `epoch`. `buffer` is the binary frame's payload."""
        for action in actions:
            item = None
            if isinstance(action, Head | Fail | Write | End | Abort):
                item = self.pending.get(epoch, action.id)
            match action:
                case SendText(text):
                    sock = self.current_socket()
                    if sock is not None:
                        sock.send(text)
                case ClosePrevious(code, reason):
                    for ws in previous or []:
                        ws.close(int(code), reason)
                case CloseAll(code, reason):
                    for ws in self.ctx.getWebSockets():
                        ws.close(int(code), reason)
                case CloseCurrent(code, reason):
                    origin.close(int(code), reason)
                case Head(_, status, headers, body) if item is not None:
                    stream = self.open_body(item, headers, body)
                    if is_watched(body, headers.get("content-length", "")):
                        headers = mark_watched(headers, self.pending.watch(item))
                        self.core.count_watch_request()
                    outcome = (status, headers, stream)
                    self.pending.resolve_head(item, outcome)
                case Fail(_, answer) if item is not None:
                    self.pending.resolve_head(item, answer)
                    await self.finish(item, failures.error_class(answer) or "other")
                    log_event("listener", answer.status, 0, failures.error_class(answer))
                case Write(_, size) if item is not None:
                    await self.write(item, size, buffer)
                case End(_, status, nbytes) if item is not None:
                    await self.finish(item, None)
                    log_event("listener", status, nbytes)
                case Abort(_, status, nbytes, error) if item is not None:
                    await self.finish(item, error)
                    log_event("listener", status, nbytes, error)

    def open_body(self, item: Pending, headers: dict[str, str], body: bool) -> Any:
        """Create the body stream for a response. A known length goes out as Content-Length."""
        if not body:
            return None
        length = headers.get("content-length", "")
        known = length.isascii() and length.isdigit()
        stream = FixedLengthStream.new(int(length)) if known else TransformStream.new()
        writer = stream.writable.getWriter()
        item.writer = writer
        return stream.readable

    async def finish(self, item: Pending, error: str | None) -> None:
        """Close the body stream, or abort it with the error class as the only reason."""
        writer = self.pending.drop(item, error or "")
        if writer is None:
            return
        try:
            await (writer.close() if error is None else writer.abort(JsError.new(error)))
        except Exception:
            pass  # the listener already left

    async def write(self, item: Pending, size: int, buffer: Any) -> None:
        writer = item.writer
        if writer is None:
            return
        try:
            await writer.write(buffer)
        except Exception:
            await self.gone(item)
            return
        await self.run(self.core.on_drained(item.epoch, item.id, size), item.epoch)

    async def webSocketMessage(self, ws: Any, message: Any) -> None:
        epoch = int(attachment(ws).get("epoch", -1))
        try:
            if isinstance(message, str):
                actions = await self.core.complete(self.core.on_text(message, epoch), epoch)
                await self.run(actions, epoch, origin=ws)
                await self.arm()
                return
            size = int(message.byteLength)
            stream_id = DataView.new(message).getUint32(0, False) if size >= 4 else 0
            actions = self.core.on_binary(stream_id, size, epoch)
            payload = (
                Uint8Array.new(message, 4) if any(isinstance(a, Write) for a in actions) else None
            )
            await self.run(actions, epoch, origin=ws, buffer=payload)
            await self.arm()
        except Exception as exc:
            log_event("socket", 500, 0, type(exc).__name__)

    async def webSocketClose(self, ws: Any, code: int, reason: str, was_clean: bool) -> None:
        try:
            epoch = attachment(ws).get("epoch", -1)
            await self.run(self.core.on_socket_closed(epoch), epoch)
            await self.arm()
        except Exception as exc:
            log_event("socket", 500, 0, type(exc).__name__)

    async def webSocketError(self, ws: Any, error: Any) -> None:
        await self.webSocketClose(ws, 1006, "", False)

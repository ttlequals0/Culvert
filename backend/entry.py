"""Cloudflare Worker entry point and the only file that imports the Workers runtime.

The Worker answers every request that needs no instance. The Durable Object holds the instance's
socket and carries out the actions the logic in app.core.relay_object returns.
"""

import asyncio
import json
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit

from js import (  # type: ignore[import-not-found]
    DataView,
    FixedLengthStream,
    Object,
    TransformStream,
    Uint8Array,
    WebSocketPair,
    WebSocketRequestResponsePair,
)
from pyodide.ffi import create_proxy, to_js  # type: ignore[import-not-found]
from workers import DurableObject, Response, WorkerEntrypoint  # type: ignore[import-not-found]

from app.api.contract import contract_payload
from app.api.health import health_payload
from app.api.listener import resolve
from app.api.router import Route, RouteKind, classify
from app.config import Settings, settings_from_vars
from app.contract import CONNECT_HEADERS
from app.core import failures
from app.core.connect import parse_connect
from app.core.database import D1Database
from app.core.identity import sha256_hex
from app.core.relay_object import (
    Abort,
    Action,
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
from app.utils.log import log_event

JSON_HEADERS = {"content-type": "application/json"}


def load_settings(env: Any) -> Settings:
    return settings_from_vars(lambda name: getattr(env, name, None))


def py(value: Any) -> Any:
    """A JavaScript proxy as its Python equivalent. Plain Python values pass through."""
    convert = getattr(value, "to_py", None)
    return convert() if callable(convert) else value


def reply(answer: failures.Answer) -> Any:
    return Response("", status=answer.status, headers=answer.headers)


def json_reply(payload: Any) -> Any:
    return Response(json.dumps(payload), headers=JSON_HEADERS)


def object_for(env: Any, token_hash: str) -> Any:
    namespace = env.RELAY
    return namespace.get(namespace.idFromName(token_hash))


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
        route = classify(request.method, urlsplit(request.url).path)
        settings = load_settings(self.env)
        match route.kind:
            case RouteKind.HEALTH:
                return json_reply(health_payload(settings.environment))
            case RouteKind.CONTRACT:
                return json_reply(contract_payload(settings))
            case RouteKind.CONNECT:
                return await self.connect(request)
            case RouteKind.LISTENER:
                return await self.listen(request, route)
            case RouteKind.METHOD_NOT_ALLOWED:
                answer = failures.METHOD_NOT_ALLOWED
            case _:
                answer = failures.NOT_FOUND
        log_event("worker", answer.status, 0, failures.error_class(answer))
        return reply(answer)

    async def connect(self, request: Any) -> Any:
        headers = {name: request.headers.get(name) or "" for name in CONNECT_HEADERS}
        parsed = parse_connect(headers)
        upgrade = (request.headers.get("upgrade") or "").lower()
        if isinstance(parsed, failures.Answer) or upgrade != "websocket":
            answer = parsed if isinstance(parsed, failures.Answer) else failures.BAD_REQUEST
            log_event("connect", answer.status, 0, failures.error_class(answer))
            return reply(answer)
        return await object_for(self.env, sha256_hex(parsed.token)).fetch(request)

    async def listen(self, request: Any, route: Route) -> Any:
        handoff = await resolve(D1Database(self.env.DB), route.token)
        if isinstance(handoff, failures.Answer):
            log_event("listener", handoff.status, 0, failures.error_class(handoff))
            return reply(handoff)
        return await object_for(self.env, handoff).fetch(request)


class Relay(DurableObject):  # type: ignore[misc]
    def __init__(self, ctx: Any, env: Any) -> None:
        super().__init__(ctx, env)
        self.ctx.setWebSocketAutoResponse(WebSocketRequestResponsePair.new("ping", "pong"))
        sql = ctx.storage.sql

        def run(statement: str, params: Any) -> list[dict[str, Any]]:
            return [dict(py(row)) for row in py(sql.exec(statement, *params).toArray())]

        self.core = RelayCore(SqlKeyValue(run), D1Database(env.DB), load_settings(env))
        self.writers: dict[int, Any] = {}
        self.heads: dict[int, asyncio.Future[Any]] = {}

    async def fetch(self, request: Any) -> Any:
        route = classify(request.method, urlsplit(request.url).path)
        if route.kind is RouteKind.CONNECT:
            return await self.accept(request)
        if route.kind is RouteKind.LISTENER:
            return await self.listen(request, route)
        return reply(failures.NOT_FOUND)

    def current_socket(self) -> Any:
        for ws in self.ctx.getWebSockets():
            if self.core.is_current(attachment(ws).get("epoch", -1)):
                return ws
        return None

    async def accept(self, request: Any) -> Any:
        headers = {name: request.headers.get(name) or "" for name in CONNECT_HEADERS}
        today = datetime.now(UTC).strftime("%Y-%m-%d")
        result = await self.core.connect(headers, today)
        if result.refused is not None:
            log_event("connect", result.refused.status, 0, failures.error_class(result.refused))
            return reply(result.refused)
        previous = list(self.ctx.getWebSockets())
        client, server = WebSocketPair.new().object_values()
        self.ctx.acceptWebSocket(server)
        attach(server, result.epoch, 1)
        server.send(result.ready)
        await self.run(result.actions, previous=previous)
        log_event("connect", 101)
        return Response(None, status=101, web_socket=client)

    async def listen(self, request: Any, route: Route) -> Any:
        sock = self.current_socket()
        if sock is not None:
            self.core.restore(int(attachment(sock).get("next_id", 1)))
        client_ip = request.headers.get("cf-connecting-ip") or ""
        opened = self.core.open_stream(
            request.method,
            route.rest,
            urlsplit(request.url).query,
            request.headers.get,
            client_ip,
            sock is not None,
        )
        if isinstance(opened, failures.Answer):
            log_event("listener", opened.status, 0, failures.error_class(opened))
            return reply(opened)
        assert isinstance(opened, Opened)
        attach(sock, int(attachment(sock)["epoch"]), self.core.next_id)
        head: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        self.heads[opened.id] = head
        self.on_disconnect(request, opened.id)
        await self.run(opened.actions)
        timeout = self.core.settings.limits.response_head_timeout_s
        done, _ = await asyncio.wait([head], timeout=timeout)
        if not done:
            await self.run(self.core.on_head_timeout(opened.id))
        outcome = await head
        self.heads.pop(opened.id, None)
        if isinstance(outcome, failures.Answer):
            return reply(outcome)
        status, headers, readable = outcome
        return Response(readable, status=status, headers=headers)

    def on_disconnect(self, request: Any, stream_id: int) -> None:
        """Run `gone` when the listener's connection drops. The signal needs enable_request_signal."""
        callback = create_proxy(lambda _event: asyncio.ensure_future(self.gone(stream_id)))
        request.js_object.signal.addEventListener("abort", callback)

    async def gone(self, stream_id: int) -> None:
        """The listener left, or a write to it failed: end the stream and tell the app."""
        self.resolve_head(stream_id, failures.ORIGIN_ERROR)
        await self.finish(stream_id, abort=True)
        await self.run(self.core.on_listener_gone(stream_id))

    async def run(
        self,
        actions: list[Action],
        origin: Any = None,
        previous: list[Any] | None = None,
        buffer: Any = None,
    ) -> None:
        """Carry out actions. `buffer` is the JavaScript view of the binary frame's payload."""
        for action in actions:
            match action:
                case SendText(text):
                    sock = self.current_socket()
                    if sock is not None:
                        sock.send(text)
                case ClosePrevious(code, reason):
                    for ws in previous or []:
                        ws.close(int(code), reason)
                case CloseCurrent(code, reason):
                    origin.close(code, reason)
                case Head(stream_id, status, headers, body):
                    self.resolve_head(
                        stream_id, (status, headers, self.open_body(stream_id, headers, body))
                    )
                case Fail(stream_id, answer):
                    self.resolve_head(stream_id, answer)
                    await self.finish(stream_id, abort=True)
                    log_event("listener", answer.status, 0, failures.error_class(answer))
                case Write(stream_id, size):
                    await self.write(stream_id, size, buffer)
                case End(stream_id, status, nbytes):
                    await self.finish(stream_id, abort=False)
                    log_event("listener", status, nbytes)
                case Abort(stream_id, status, nbytes, error):
                    await self.finish(stream_id, abort=True)
                    log_event("listener", status, nbytes, error)

    def open_body(self, stream_id: int, headers: dict[str, str], body: bool) -> Any:
        """Create the body stream for a response. A known length goes out as Content-Length."""
        if not body:
            return None
        length = headers.get("content-length", "")
        known = length.isascii() and length.isdigit()
        stream = FixedLengthStream.new(int(length)) if known else TransformStream.new()
        writer = stream.writable.getWriter()
        self.writers[stream_id] = writer
        return stream.readable

    def resolve_head(self, stream_id: int, outcome: Any) -> None:
        waiting = self.heads.get(stream_id)
        if waiting is not None and not waiting.done():
            waiting.set_result(outcome)

    async def finish(self, stream_id: int, abort: bool) -> None:
        writer = self.writers.pop(stream_id, None)
        if writer is None:
            return
        try:
            await (writer.abort() if abort else writer.close())
        except Exception:
            pass  # the listener already left

    async def write(self, stream_id: int, size: int, buffer: Any) -> None:
        writer = self.writers.get(stream_id)
        if writer is None:
            return
        try:
            await writer.write(buffer)
        except Exception:
            await self.gone(stream_id)
            return
        await self.run(self.core.on_drained(stream_id, size))

    async def webSocketMessage(self, ws: Any, message: Any) -> None:
        if not self.core.is_current(attachment(ws).get("epoch", -1)):
            return
        try:
            if isinstance(message, str):
                await self.run(self.core.on_text(message), origin=ws)
                return
            size = int(message.byteLength)
            stream_id = DataView.new(message).getUint32(0, False) if size >= 4 else 0
            payload = Uint8Array.new(message, 4)
            await self.run(self.core.on_binary(stream_id, size), origin=ws, buffer=payload)
        except Exception as exc:
            log_event("socket", 500, 0, type(exc).__name__)

    async def webSocketClose(self, ws: Any, code: int, reason: str, was_clean: bool) -> None:
        epoch = attachment(ws).get("epoch", -1)
        await self.run(self.core.on_socket_closed(epoch))

    async def webSocketError(self, ws: Any, error: Any) -> None:
        await self.webSocketClose(ws, 1006, "", False)

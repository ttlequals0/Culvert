"""A test double for the runtime glue: it carries out the relay's actions without a Worker."""

import base64
import json
import sqlite3
from collections import deque
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from app.api.listener import handoff_for
from app.api.router import RouteKind, classify
from app.config import DEFAULT_LIMITS, DEFAULT_RETENTION, Limits, Settings
from app.core import failures
from app.core.database import SqliteDatabase
from app.core.identity import sha256_hex
from app.core.migrations import apply_migrations
from app.core.relay_object import (
    Abort,
    Action,
    CloseAll,
    CloseCurrent,
    ClosePrevious,
    Connection,
    End,
    Fail,
    Head,
    Opened,
    RelayCore,
    SendText,
    Write,
)
from app.core.storage import SqlKeyValue

Event = tuple[Any, ...]
NOON = datetime(2026, 12, 19, 12, 0, tzinfo=UTC).timestamp()


@dataclass
class Sock:
    conn: str
    epoch: int
    open: bool = True
    last_ping: float | None = None


@dataclass
class Listener:
    stream: int
    head: Head | None = None
    body: bytearray = field(default_factory=bytearray)
    aborted: bool = False


def sql_runner(connection: sqlite3.Connection) -> Any:
    def run(sql: str, params: Any) -> list[dict[str, Any]]:
        cursor = connection.execute(sql, tuple(params))
        connection.commit()
        return [dict(row) for row in cursor.fetchall()]

    return run


class Harness:
    """One Worker, one D1 and a Durable Object per token, driven step by step."""

    def __init__(self, limits: Limits = DEFAULT_LIMITS) -> None:
        self.db = SqliteDatabase()
        self.settings = Settings(limits=limits, retention=DEFAULT_RETENTION)
        self.cores: dict[str, RelayCore] = {}
        self.socks: dict[str, list[Sock]] = {}
        self.listeners: dict[int, Listener] = {}
        self.events: deque[Event] = deque()
        self.today = "2026-12-19"
        self.now = NOON  # the wall clock every object reads
        self._tokens: dict[str, str] = {}

    async def setup(self) -> None:
        await apply_migrations(self.db)

    def core_for(self, token_hash: str) -> RelayCore:
        if token_hash not in self.cores:
            connection = sqlite3.connect(":memory:")
            connection.row_factory = sqlite3.Row
            store = SqlKeyValue(sql_runner(connection))
            self.cores[token_hash] = RelayCore(store, self.db, self.settings, wall=lambda: self.now)
            self.socks[token_hash] = []
        return self.cores[token_hash]

    def open_socks(self, token_hash: str) -> list[Sock]:
        return [s for s in self.socks.get(token_hash, []) if s.open]

    def ping(self, token_hash: str, conn: str) -> None:
        """The runtime answers a ping itself: the socket's timestamp moves and a pong goes back."""
        sock = [s for s in self.open_socks(token_hash) if s.conn == conn][0]
        sock.last_ping = self.now
        self.events.append(("pong", conn))

    async def connect(self, conn: str, headers: dict[str, str]) -> None:
        token = headers.get("x-culvert-token", "")
        token_hash = sha256_hex(token) if token else ""
        core = self.core_for(token_hash)
        result: Connection = await core.connect(headers, self.today)
        if result.refused is not None:
            self.events.append(("upgrade", conn, result.refused.status, result.refused.headers))
            return
        sock = Sock(conn, result.epoch)
        self.socks[token_hash].append(sock)
        self.events.append(("upgrade", conn, 101, {}))
        self.events.append(("text", conn, json.loads(result.ready)))
        self.apply(token_hash, result.actions, sock)

    def apply(
        self, token_hash: str, actions: list[Action], origin: Sock | None, payload: bytes = b""
    ) -> None:
        for action in actions:
            match action:
                case SendText(text):
                    current = self.open_socks(token_hash)[-1]
                    self.events.append(("text", current.conn, json.loads(text)))
                case ClosePrevious(code):
                    for sock in self.open_socks(token_hash)[:-1]:
                        sock.open = False
                        self.events.append(("close", sock.conn, code))
                case CloseAll(code):
                    for sock in self.open_socks(token_hash):
                        sock.open = False
                        self.events.append(("close", sock.conn, code))
                case CloseCurrent(code):
                    assert origin is not None
                    origin.open = False
                    self.events.append(("close", origin.conn, code))
                case Head():
                    self.listeners[action.id].head = action
                case Fail(stream_id, answer):
                    self.respond(stream_id, answer.status, answer.headers, b"")
                case Write():
                    self.listeners[action.id].body += payload
                case End(stream_id):
                    listener = self.listeners[stream_id]
                    assert listener.head is not None
                    self.respond(
                        stream_id, listener.head.status, listener.head.headers, bytes(listener.body)
                    )
                case Abort():
                    self.listeners[action.id].aborted = True

    def respond(self, stream_id: int, status: int, headers: dict[str, str], body: bytes) -> None:
        self.events.append(("response", stream_id, status, headers, body))

    async def request(
        self, method: str, path: str, query: str, headers: dict[str, str], ip: str
    ) -> int | None:
        """Run a listener request. Returns its stream id, or None when the Worker answered alone."""
        route = classify(method, path)
        if route.kind is RouteKind.NOT_FOUND:
            self.respond(0, 404, {}, b"")
            return None
        if route.kind is RouteKind.METHOD_NOT_ALLOWED:
            self.respond(0, 405, {}, b"")
            return None
        assert route.kind is RouteKind.LISTENER
        handoff, _ = await handoff_for(self.db, route.token, self.now)
        if isinstance(handoff, failures.Answer):
            self.respond(0, handoff.status, handoff.headers, b"")
            return None
        core = self.core_for(handoff)
        socks = self.open_socks(handoff)
        if socks and core.heartbeat_stale(socks[-1].last_ping):
            self.apply(handoff, core.on_stale(), None)
            socks = []
        opened = core.open_stream(method, route.rest, query, headers.get, ip, bool(socks))
        if isinstance(opened, failures.Answer):
            self.respond(0, opened.status, opened.headers, b"")
            return None
        assert isinstance(opened, Opened)
        self.listeners[opened.id] = Listener(opened.id)
        self.apply(handoff, opened.actions, None)
        return opened.id


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")

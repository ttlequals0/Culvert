"""The Durable Object's logic: identity, one socket and the streams on it. Plain Python, no runtime.

Every method returns data or a list of actions. The runtime glue in backend/entry.py carries them
out, so audio payloads only ever move between JavaScript objects.
"""

import asyncio
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from app.config import Settings
from app.contract import FORWARDED_HEADERS, HEX64, CloseCode, ErrorCode, FrameType
from app.core import failures, frames, instances
from app.core.connect import parse_connect
from app.core.database import Database
from app.core.identity import hashes_equal, sha256_hex
from app.core.storage import KeyValue
from app.core.streams import Stream, StreamState, StreamTable

KEY_SECRET_HASH = "secret_hash"
KEY_TOMBSTONE = "tombstone"
KEY_LAST_DAY = "last_connected_day"
KEY_EPOCH = "epoch"
KEY_TOKEN_HASH = "token_hash"
MIN_STATUS = 200
MAX_STATUS = 599
NO_BODY_STATUSES = (204, 304)


@dataclass(frozen=True)
class SendText:
    """Send a text frame on the current socket."""

    text: str


@dataclass(frozen=True)
class ClosePrevious:
    """Close every socket that was open before the one just accepted."""

    code: int
    reason: str


@dataclass(frozen=True)
class CloseCurrent:
    """Close the socket the last frame came from."""

    code: int
    reason: str


@dataclass(frozen=True)
class Head:
    """Answer the waiting listener with the origin's status and allowlisted headers."""

    id: int
    status: int
    headers: dict[str, str]
    body: bool  # False for HEAD, 204 and 304: the response carries no body


@dataclass(frozen=True)
class Fail:
    """Answer the waiting listener with the relay's own failure, before any head."""

    id: int
    answer: failures.Answer


@dataclass(frozen=True)
class Write:
    """Write the payload of the binary frame just received to the listener's body stream."""

    id: int
    size: int


@dataclass(frozen=True)
class End:
    """Finish the listener's body stream."""

    id: int
    status: int
    nbytes: int


@dataclass(frozen=True)
class Abort:
    """Abort the listener's body stream after the head was sent."""

    id: int
    status: int
    nbytes: int
    error: str


@dataclass(frozen=True)
class Rotate:
    """Replace the stored secret with this hash. Settled by `RelayCore.complete`."""

    secret_hash: str


Action = SendText | ClosePrevious | CloseCurrent | Head | Fail | Write | End | Abort | Rotate


@dataclass(frozen=True)
class Connection:
    """The outcome of a connect: a refusal, or the new epoch with the frame and actions to run."""

    refused: failures.Answer | None = None
    epoch: int = 0
    previous_epoch: int = 0  # the socket this one replaced: its streams end in `actions`
    ready: str = ""
    actions: list[Action] = field(default_factory=list)


@dataclass(frozen=True)
class Opened:
    """A listener request accepted onto the socket: its stream id and the actions to run."""

    id: int
    actions: list[Action]


class RelayCore:
    def __init__(
        self,
        store: KeyValue,
        db: Database,
        settings: Settings,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._store = store
        self._db = db
        self.settings = settings
        self._clock = clock
        self._streams = StreamTable()
        self._lock = asyncio.Lock()
        self._epoch: int | None = None

    @property
    def next_id(self) -> int:
        return self._streams.next_id

    def restore(self, next_id: int) -> None:
        """After a wake from hibernation, never hand out an id the socket already used."""
        self._streams.next_id = max(self._streams.next_id, next_id)

    @property
    def epoch(self) -> int:
        """The newest accepted connect. Loaded from storage after a wake."""
        if self._epoch is None:
            self._epoch = int(self._store.get(KEY_EPOCH) or 0)
        return self._epoch

    def is_current(self, epoch: int) -> bool:
        """True when `epoch` is the newest accepted connect. Frames from older sockets are ignored."""
        return epoch == self.epoch

    async def complete(self, actions: list[Action], epoch: int) -> list[Action]:
        """Settle the actions that need storage: a `Rotate` becomes its answer."""
        return [done for action in actions for done in await self._rotate(action, epoch)]

    async def _rotate(self, action: Action, epoch: int) -> list[Action]:
        if not isinstance(action, Rotate):
            return [action]
        async with self._lock:
            if not self.is_current(epoch):
                return []
            stored = await self._store_secret(action.secret_hash)
        return [SendText(frames.rotated() if stored else frames.err(ErrorCode.ROTATE_FAILED))]

    async def _store_secret(self, new_hash: str) -> bool:
        """D1 first, the object's storage last: a failure leaves what the object accepts unchanged."""
        old_hash = self._store.get(KEY_SECRET_HASH)
        token_hash = self._store.get(KEY_TOKEN_HASH)
        if old_hash is None or token_hash is None or self._store.get(KEY_TOMBSTONE) == "1":
            return False
        try:
            await instances.set_secret_hash(self._db, token_hash, new_hash)
        except Exception:
            return False
        try:
            self._store.put(KEY_SECRET_HASH, new_hash)
        except Exception:
            try:
                await instances.set_secret_hash(self._db, token_hash, old_hash)
            except Exception:
                pass  # D1 stays ahead of the object, which keeps the old secret
            return False
        return True

    async def connect(self, headers: Mapping[str, str], today: str) -> Connection:
        """Authenticate a connect, registering the token on its first one."""
        parsed = parse_connect(headers)
        if isinstance(parsed, failures.Answer):
            return Connection(refused=parsed)
        token_hash = sha256_hex(parsed.token)
        secret_hash = sha256_hex(parsed.secret)
        async with self._lock:
            refusal = await self._authenticate(token_hash, secret_hash, today)
            if refusal is not None:
                return Connection(refused=refusal)
            if self._store.get(KEY_TOKEN_HASH) != token_hash:
                self._store.put(KEY_TOKEN_HASH, token_hash)
            previous = self.epoch
            self._epoch = previous + 1
            self._store.put(KEY_EPOCH, str(self._epoch))
            actions = self._end_all()
            self._streams.reset()
            actions.append(ClosePrevious(CloseCode.REPLACED, "replaced"))
            ready = frames.ready(self.settings.limits, self.settings.retention.idle_expiry_days)
            return Connection(
                epoch=self._epoch, previous_epoch=previous, ready=ready, actions=actions
            )

    async def _authenticate(
        self, token_hash: str, secret_hash: str, today: str
    ) -> failures.Answer | None:
        if self._store.get(KEY_TOMBSTONE) == "1":
            return failures.EXPIRED
        stored = self._store.get(KEY_SECRET_HASH)
        if stored is None:
            row = await instances.lookup(self._db, token_hash)
            if row is None:
                await instances.register(self._db, token_hash, secret_hash, today)
            elif row.tombstone:
                self._store.put(KEY_TOMBSTONE, "1")
                return failures.EXPIRED
            elif not hashes_equal(row.secret_hash, secret_hash):
                return failures.SECRET_REJECTED
            self._store.put(KEY_SECRET_HASH, secret_hash)
            self._store.put(KEY_LAST_DAY, today)
            return None
        if not hashes_equal(stored, secret_hash):
            return failures.SECRET_REJECTED
        if self._store.get(KEY_LAST_DAY) != today:
            await instances.touch(self._db, token_hash, today)
            self._store.put(KEY_LAST_DAY, today)
        return None

    def open_stream(
        self,
        method: str,
        path: str,
        query: str,
        get_header: Callable[[str], object],
        client_ip: str,
        socket_open: bool,
    ) -> Opened | failures.Answer:
        """Give a listener request a stream id and its `req` frame, or the offline answer."""
        if not socket_open:
            return failures.OFFLINE
        if len(self._streams) >= self.settings.limits.max_streams:
            return failures.LIMITED
        stream = self._streams.open(method)
        headers = frames.forwarded_headers(get_header, FORWARDED_HEADERS)
        text = frames.req(stream.id, method, path, query, headers, client_ip)
        return Opened(stream.id, [SendText(text)])

    def on_text(self, text: str, epoch: int | None = None) -> list[Action]:
        """Handle a text frame from the app. A frame from a socket that is not current is dropped."""
        if epoch is not None and not self.is_current(epoch):
            return []
        try:
            frame = frames.decode_text(text)
        except frames.FrameError:
            return self._protocol_error()
        match frame.get("type"):
            case FrameType.RES:
                return self._on_res(frame)
            case FrameType.END:
                return self._on_end(frame["id"])
            case FrameType.ERR:
                return self._on_app_err(frame)
            case FrameType.ROTATE:
                secret = frame["secret"]
                if not HEX64.fullmatch(secret):
                    return [SendText(frames.err(ErrorCode.ROTATE_FAILED))]
                return [Rotate(sha256_hex(secret))]
            case _:
                return []

    def on_binary(self, stream_id: int, size: int, epoch: int | None = None) -> list[Action]:
        """Handle a binary frame of `size` total bytes. The payload itself is never seen."""
        if epoch is not None and not self.is_current(epoch):
            return []
        try:
            frames.check_binary(stream_id, size, self.settings.limits.chunk_bytes)
        except frames.FrameError:
            return self._protocol_error()
        stream = self._streams.get(stream_id)
        if stream is None:
            return self._unknown(stream_id)
        if stream.state is StreamState.OPEN:
            return self._order_error(stream)
        payload = size - frames.ID_BYTES
        if stream.unacked + payload > self.settings.limits.window_bytes:
            return self._end_with_err(stream, ErrorCode.WINDOW_EXCEEDED)
        stream.state = StreamState.BODY
        if stream.received == stream.drained:
            stream.progress_at = self._clock()
        stream.received += payload
        return [Write(stream_id, payload)]

    def on_drained(self, epoch: int, stream_id: int, nbytes: int) -> list[Action]:
        """Bytes reached the listener. Acks at the interval, or when the app could be out of window."""
        stream = self._streams.get(stream_id) if self.is_current(epoch) else None
        if stream is None:
            return []
        stream.drained += nbytes
        stream.progress_at = self._clock()
        limits = self.settings.limits
        report = stream.unreported
        app_may_block = stream.unacked + limits.chunk_bytes > limits.window_bytes
        if report <= 0 or (report < limits.ack_every_bytes and not app_may_block):
            return []
        stream.acked += report
        return [SendText(frames.ack(stream_id, report))]

    def stall_delay(self, epoch: int, stream_id: int) -> float | None:
        """Seconds until the stream counts as stalled, 0.0 once it does, None when it is gone."""
        stream = self._streams.get(stream_id) if self.is_current(epoch) else None
        if stream is None:
            return None
        limit = float(self.settings.limits.stall_timeout_s)
        if stream.received == stream.drained:
            return limit  # nothing waits on the listener, so the app is the idle side
        return max(0.0, limit - (self._clock() - stream.progress_at))

    def on_stalled(self, epoch: int, stream_id: int) -> list[Action]:
        """The listener drained nothing for the stall timeout: cancel the stream and abort it."""
        stream = self._streams.get(stream_id)
        if stream is None or self.stall_delay(epoch, stream_id) != 0.0:
            return []
        self._streams.close(stream_id, cancelled=True)
        return [
            SendText(frames.cancel(stream_id)),
            Abort(stream_id, stream.status, stream.received, "stalled"),
        ]

    def on_listener_gone(self, epoch: int, stream_id: int) -> list[Action]:
        """The listener disconnected: tell the app to stop that one stream."""
        if not self.is_current(epoch) or stream_id not in self._streams:
            return []
        self._streams.close(stream_id, cancelled=True)
        return [SendText(frames.cancel(stream_id))]

    def on_head_timeout(self, epoch: int, stream_id: int) -> list[Action]:
        """No `res` arrived in time: tell the app and answer the listener 504."""
        stream = self._streams.get(stream_id) if self.is_current(epoch) else None
        if stream is None or stream.state is not StreamState.OPEN:
            return []
        self._streams.close(stream_id, cancelled=True)
        return [
            SendText(frames.err(ErrorCode.TIMEOUT, stream_id)),
            Fail(stream_id, failures.TIMEOUT),
        ]

    def on_internal_error(self, epoch: int, stream_id: int) -> list[Action]:
        """The relay failed on one stream: tell the app and end that response only."""
        stream = self._streams.get(stream_id) if self.is_current(epoch) else None
        return [] if stream is None else self._order_error(stream)

    def on_socket_closed(self, epoch: int) -> list[Action]:
        """The current socket went away: end every stream on it."""
        if not self.is_current(epoch):
            return []
        actions = self._end_all()
        self._streams.reset()
        return actions

    def _on_res(self, frame: dict[str, Any]) -> list[Action]:
        stream_id = frame["id"]
        stream = self._streams.get(stream_id)
        if stream is None:
            return self._unknown(stream_id)
        if stream.state is not StreamState.OPEN:
            return self._order_error(stream)
        status = frame["status"]
        headers = frame["headers"]
        if not (MIN_STATUS <= status <= MAX_STATUS) or not isinstance(headers, dict):
            self._streams.close(stream_id, cancelled=True)
            return [
                SendText(frames.err(ErrorCode.INTERNAL, stream_id)),
                Fail(stream_id, failures.ORIGIN_ERROR),
            ]
        stream.state = StreamState.HEADED
        stream.status = status
        head = frames.response_head(status, headers)
        body = stream.method != "HEAD" and status not in NO_BODY_STATUSES
        return [Head(stream_id, head.status, head.headers, body)]

    def _on_end(self, stream_id: int) -> list[Action]:
        stream = self._streams.get(stream_id)
        if stream is None:
            return self._unknown(stream_id)
        if stream.state is StreamState.OPEN:
            return self._order_error(stream)
        self._streams.close(stream_id)
        return [End(stream_id, stream.status, stream.received)]

    def _on_app_err(self, frame: dict[str, Any]) -> list[Action]:
        stream_id = frame.get("id")
        stream = self._streams.get(stream_id) if isinstance(stream_id, int) else None
        if stream is None:
            return []
        # An unknown code is the app's own text, so it never reaches a log line.
        code = frame["code"]
        known = code if code in {c.value for c in ErrorCode} else "app_error"
        action = self._finish_failed(stream, known)
        self._streams.close(stream.id)
        return [action]

    def _finish_failed(self, stream: Stream, error: str) -> Action:
        """Before the head the listener gets 502. After it the response is aborted."""
        if stream.state is StreamState.OPEN:
            return Fail(stream.id, failures.ORIGIN_ERROR)
        return Abort(stream.id, stream.status, stream.received, error)

    def _end_all(self) -> list[Action]:
        """The socket is gone: a listener still without a head sees the instance offline."""
        return [
            (
                Fail(stream.id, failures.OFFLINE)
                if stream.state is StreamState.OPEN
                else self._finish_failed(stream, "socket_closed")
            )
            for stream in self._streams.all()
        ]

    def _unknown(self, stream_id: int) -> list[Action]:
        if self._streams.was_cancelled(stream_id):
            return []
        return [SendText(frames.err(ErrorCode.UNKNOWN_ID, stream_id))]

    def _order_error(self, stream: Stream) -> list[Action]:
        """A frame the stream's state does not allow: end that stream only."""
        return self._end_with_err(stream, ErrorCode.INTERNAL)

    def _end_with_err(self, stream: Stream, code: ErrorCode) -> list[Action]:
        """Send the app `err` for one stream and end it. Its frames still in flight are dropped."""
        action = self._finish_failed(stream, code.value)
        self._streams.close(stream.id, cancelled=True)
        return [SendText(frames.err(code, stream.id)), action]

    def _protocol_error(self) -> list[Action]:
        return [
            SendText(frames.err(ErrorCode.BAD_FRAME)),
            CloseCurrent(CloseCode.PROTOCOL_ERROR, "protocol error"),
        ]

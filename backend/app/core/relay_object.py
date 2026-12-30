"""The Durable Object's logic: identity, one socket and the streams on it. Plain Python, no runtime.

Every method returns data or a list of actions. The runtime glue in backend/entry.py carries them
out, so audio payloads only ever move between JavaScript objects.
"""

import asyncio
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from functools import wraps
from typing import Any

from app.config import NO_SECRETS, Secrets, Settings
from app.contract import FORWARDED_HEADERS, HEX64, CloseCode, ErrorCode, FrameType, XCulvert
from app.core import failures, frames, usage
from app.core.connect import parse_connect
from app.core.counters import Counters
from app.core.database import Database
from app.core.identity import sha256_hex
from app.core.registry import (
    KEY_LAST_CONNECT_AT,
    KEY_TOMBSTONE,
    KEY_TOMBSTONED_AT,
    Registry,
)
from app.core.scheduler import Job, Schedule
from app.core.storage import KeyValue
from app.core.streams import Stream, StreamState, StreamTable
from app.services import limits
from app.utils.clock import day_of

KEY_EPOCH = "epoch"
WASTE_WINDOW_S = 3600
MIN_STATUS = 200
MAX_STATUS = 599
NO_BODY_STATUSES = (204, 205, 304)
MAX_REQUEST_FRAME_BYTES = 65536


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
class CloseAll:
    """Close every socket this object holds, current or not."""

    code: int
    reason: str


@dataclass(frozen=True)
class Rotate:
    """Replace the stored secret with this hash. Settled by `RelayCore.complete`."""

    secret_hash: str


Action = (
    SendText | ClosePrevious | CloseCurrent | CloseAll | Head | Fail | Write | End | Abort | Rotate
)


@dataclass(frozen=True)
class Connection:
    """The outcome of a connect: a refusal, or the new epoch with the frame and actions to run."""

    refused: failures.Answer | None = None
    error: str = ""  # the exception class behind a refusal that has no `X-Culvert` value
    epoch: int = 0
    previous_epoch: int = 0  # the socket this one replaced: its streams end in `actions`
    ready: str = ""
    actions: list[Action] = field(default_factory=list)


@dataclass(frozen=True)
class Opened:
    """A listener request accepted onto the socket: its stream id and the actions to run."""

    id: int
    actions: list[Action]


# The only error classes counted, so an app cannot grow the counters with codes of its own.
ERROR_CLASSES = (
    frozenset(code.value for code in ErrorCode)
    | frozenset(marker.value for marker in XCulvert)
    | {"socket_closed", "stalled", "lifetime", "idle"}
)


def settled(method: Callable[..., list[Action]]) -> Callable[..., list[Action]]:
    """Run `RelayCore.settle` over the actions a handler returns."""

    @wraps(method)
    def wrapper(self: RelayCore, *args: Any, **kwargs: Any) -> list[Action]:
        return self.settle(method(self, *args, **kwargs))

    return wrapper


class RelayCore:
    def __init__(
        self,
        store: KeyValue,
        db: Database,
        settings: Settings,
        clock: Callable[[], float] = time.monotonic,
        *,
        wall: Callable[[], float] = time.time,
        secrets: Secrets = NO_SECRETS,
    ) -> None:
        self._store = store
        self._db = db
        self.settings = settings
        self._clock = clock
        self._wall = wall
        self._streams = StreamTable()
        self._lock = asyncio.Lock()
        self._epoch: int | None = None
        self._registry = Registry(store, db, settings, secrets)
        self._counters = Counters(store)
        self._schedule: Schedule | None = None
        self._armed: float | None = None
        self._frame_at: float | None = None  # last frame from the app, in memory only
        self._wasted = 0  # frames that did no work in the current hour of this socket
        self._wasted_since = 0.0
        self._rotations = 0  # successful rotations on the current socket
        self._dirty = False
        self._wiped = False  # storage was emptied by a purge, so nothing more is written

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

    @property
    def schedule(self) -> Schedule:
        if self._schedule is None:
            self._schedule = Schedule.load(self._store)
        return self._schedule

    def effective(self) -> limits.Effective:
        return limits.effective(self.settings, self._registry.overrides())

    def gate(self, now: float) -> failures.Answer | None:
        """The 429 owed to a banned or over-limit instance, or None."""
        eff = self.effective()
        if self.settings.quotas.kill_switch:
            return limits.kill_switch_answer(self.settings)
        over = self._counters.over(eff.daily_requests, eff.daily_bytes, now)
        if self._registry.banned or over:
            return limits.limited_answer(now)
        return None

    def heartbeat_stale(self, last_ping_at: float | None) -> bool:
        """True when a pinging socket sent no ping answer, frame or stream data within the stale limit."""
        if last_ping_at is None:
            return False  # a client that never pinged is not judged
        limit = self.settings.limits.heartbeat_stale_after_s
        alive = max(last_ping_at, self._frame_at or 0.0)  # after a wake only the ping time is known
        if self._wall() - alive <= limit:
            return False
        now = self._clock()
        return not any(
            stream.state is not StreamState.OPEN and now - stream.app_at <= limit
            for stream in self._streams.all()
        )

    def on_stale(self) -> list[Action]:
        """Drop a silent socket: end its streams and close it. The listener then sees offline."""
        actions = self._end_all()
        self._reset_streams()
        return self.settle([*actions, CloseAll(CloseCode.UNRESPONSIVE, "unresponsive")])

    def alarm_to_set(self) -> float | None:
        """The time to set the alarm to when it changed since the last call, else None."""
        due = self.schedule.next_alarm()
        return None if due is None or due == self._armed else due

    def alarm_armed(self, due: float) -> None:
        """Record the alarm as set. Called only after `setAlarm` succeeded, so a failure is retried."""
        self._armed = due

    def alarm_fired(self) -> None:
        self._armed = None

    async def complete(self, actions: list[Action], epoch: int) -> list[Action]:
        """Settle the actions that need storage: a `Rotate` becomes its answer."""
        done = [item for action in actions for item in await self._rotate(action, epoch)]
        return self._within_budget(done)

    def _waste(self) -> None:
        now = self._clock()
        if now - self._wasted_since > WASTE_WINDOW_S:
            self._wasted = 0
            self._wasted_since = now
        self._wasted += 1

    def _within_budget(self, actions: list[Action]) -> list[Action]:
        """Close the socket once it has sent more wasted frames in the hour than the limit allows."""
        over = self._wasted > self.settings.limits.wasted_frames_per_hour
        if over and not any(isinstance(action, CloseCurrent) for action in actions):
            return [*actions, CloseCurrent(CloseCode.PROTOCOL_ERROR, "protocol error")]
        return actions

    async def _rotate(self, action: Action, epoch: int) -> list[Action]:
        if not isinstance(action, Rotate):
            return [action]
        async with self._lock:
            if not self.is_current(epoch):
                return []
            if self._registry.has_secret(action.secret_hash):
                self._waste()  # nothing to change, so nothing is written
                return [SendText(frames.rotated())]
            allowed = self._rotations < self.settings.limits.rotations_per_socket
            stored = allowed and await self._registry.store_secret(action.secret_hash)
            if stored:
                self._rotations += 1
            else:
                self._waste()
        return [SendText(frames.rotated() if stored else frames.err(ErrorCode.ROTATE_FAILED))]

    async def connect(
        self, headers: Mapping[str, str], today: str, client_ip: str = ""
    ) -> Connection:
        """Authenticate a connect, registering the token on its first one."""
        parsed = parse_connect(headers)
        if isinstance(parsed, failures.Answer):
            return Connection(refused=parsed)
        token_hash = sha256_hex(parsed.token)
        secret_hash = sha256_hex(parsed.secret)
        now = self._wall()
        self._wiped = False
        async with self._lock:
            try:
                refusal = await self._registry.authenticate(
                    token_hash, secret_hash, today, client_ip, now
                )
            except Exception as exc:
                return Connection(refused=failures.DATABASE_UNAVAILABLE, error=type(exc).__name__)
            refusal = refusal or self.gate(now)
            if refusal is not None:
                return Connection(refused=refusal)
            previous = self.epoch
            self._epoch = previous + 1
            self._store.put(KEY_EPOCH, str(self._epoch))
            self._wasted = 0
            self._wasted_since = self._clock()
            self._rotations = 0
            self._frame_at = None
            self._touch_connected(now)
            actions = self._end_all()
            self._reset_streams()
            actions.append(ClosePrevious(CloseCode.REPLACED, "replaced"))
            ready = frames.ready(self._ready_limits(), self.settings.retention.idle_expiry_days)
            return Connection(
                epoch=self._epoch, previous_epoch=previous, ready=ready, actions=actions
            )

    def _ready_limits(self) -> Any:
        return replace(self.settings.limits, max_streams=self.effective().max_streams)

    def _touch_connected(self, now: float) -> None:
        """A connect or a live socket counts as the latest connection: the idle period restarts."""
        self._store.put(KEY_LAST_CONNECT_AT, repr(now))
        self.schedule.set(Job.EXPIRE, now + self.settings.retention.idle_expiry_s)
        self._schedule_checks(now)

    def _schedule_checks(self, now: float) -> None:
        timing = self.settings.timing
        self.schedule.set_if_absent(Job.CHECK, now + timing.check_interval_s)
        if self._registry.degraded:
            self.schedule.set(Job.CHECK, min(self.schedule.due[Job.CHECK], now + timing.retry_s))
        self.schedule.save(self._store)

    def open_stream(
        self,
        method: str,
        path: str,
        query: str,
        get_header: Callable[[str], object],
        client_ip: str,
        socket_open: bool,
    ) -> Opened | failures.Answer:
        """Give a listener request a stream id and its `req` frame, or the answer to send instead."""
        now = self._wall()
        refusal = self.gate(now)
        if refusal is None and not socket_open:
            refusal = failures.OFFLINE
        if refusal is None and len(self._streams) >= self.effective().max_streams:
            refusal = failures.LIMITED
        if refusal is not None:
            self._count_error(failures.error_class(refusal), now)
            return refusal
        headers = frames.forwarded_headers(get_header, FORWARDED_HEADERS)
        text = frames.req(self._streams.next_id, method, path, query, headers, client_ip)
        if len(text.encode("utf-8")) > MAX_REQUEST_FRAME_BYTES:
            self._count_error("other", now)
            return failures.BAD_REQUEST
        stream = self._streams.open(method)
        stream.opened_at = self._clock()
        stream.app_at = stream.opened_at
        self._counters.streams_changed(len(self._streams), now)
        self._count_request(now)
        return Opened(stream.id, [SendText(text)])

    def count_watch_request(self) -> None:
        """Count the second object request a watched stream costs."""
        self._count_request(self._wall())

    def _count_request(self, now: float) -> None:
        self._counters.request(now)
        self._dirty = True
        self._note_traffic(now)

    def _count_error(self, error_class: str, now: float) -> None:
        self._counters.count_error(error_class if error_class in ERROR_CLASSES else "other", now)
        self._note_traffic(now)

    def _note_traffic(self, now: float) -> None:
        """Make sure a flush is due once there is something to write."""
        if self._counters.has_pending() and Job.FLUSH not in self.schedule.due:
            self.schedule.set(Job.FLUSH, now + self.settings.timing.flush_interval_s)
            self.schedule.save(self._store)

    def _close(self, stream_id: int, cancelled: bool = False) -> None:
        self._streams.close(stream_id, cancelled=cancelled)
        self._counters.streams_changed(len(self._streams), self._wall())
        self._dirty = True

    def _reset_streams(self) -> None:
        self._streams.reset()
        self._counters.streams_changed(0, self._wall())
        self._dirty = True

    def settle(self, actions: list[Action]) -> list[Action]:
        """Save counters after a stream ended, count failures and close an over-limit socket."""
        now = self._wall()
        for action in actions:
            if isinstance(action, Fail):
                self._count_error(failures.error_class(action.answer), now)
            elif isinstance(action, Abort):
                self._count_error(action.error if action.error in ERROR_CLASSES else "other", now)
        if self._dirty:
            self._dirty = False
            self._counters.save()
        closing = any(isinstance(action, CloseAll) for action in actions)
        if not closing and not len(self._streams) and self.gate(now) is not None:
            actions = [*actions, CloseAll(CloseCode.LIMITED, "limited")]
        return actions

    @settled
    def on_text(self, text: str, epoch: int | None = None) -> list[Action]:
        """Handle a text frame from the app. A frame from a socket that is not current is dropped."""
        if epoch is not None and not self.is_current(epoch):
            return []
        self._frame_at = self._wall()
        try:
            frame = frames.decode_text(text, self.settings.limits.text_frame_bytes)
        except frames.FrameError:
            return self._protocol_error()
        match frame.get("type"):
            case FrameType.RES:
                actions = self._on_res(frame)
            case FrameType.END:
                actions = self._on_end(frame["id"])
            case FrameType.ERR:
                actions = self._on_app_err(frame)
            case FrameType.ROTATE:
                secret = frame["secret"]
                if HEX64.fullmatch(secret):
                    return [Rotate(sha256_hex(secret))]
                self._waste()
                actions = [SendText(frames.err(ErrorCode.ROTATE_FAILED))]
            case _:
                self._waste()
                actions = []
        return self._within_budget(actions)

    @settled
    def on_binary(self, stream_id: int, size: int, epoch: int | None = None) -> list[Action]:
        """Handle a binary frame of `size` total bytes. The payload itself is never seen."""
        if epoch is not None and not self.is_current(epoch):
            return []
        self._frame_at = self._wall()
        try:
            frames.check_binary(stream_id, size, self.settings.limits.chunk_bytes)
        except frames.FrameError:
            return self._protocol_error()
        stream = self._streams.get(stream_id)
        if stream is None:
            return self._within_budget(self._unknown(stream_id))
        if (
            stream.state in (StreamState.OPEN, StreamState.DRAINING)
            or stream.method == "HEAD"
            or stream.status in NO_BODY_STATUSES
        ):
            return self._within_budget(self._order_error(stream))
        payload = size - frames.ID_BYTES
        if stream.unacked + payload > self.settings.limits.window_bytes:
            return self._within_budget(self._end_with_err(stream, ErrorCode.WINDOW_EXCEEDED))
        stream.state = StreamState.BODY
        stream.app_at = self._clock()
        if stream.received == stream.drained:
            stream.window_at = self._clock()
            stream.window_drained = stream.drained
        stream.received += payload
        now = self._wall()
        self._counters.add_bytes(payload, now)
        self._note_traffic(now)
        if self._counters.totals(now)[1] >= self.effective().daily_bytes:
            return self._cut_off()
        return [Write(stream_id, payload)]

    def _cut_off(self) -> list[Action]:
        """The instance passed its byte limit: end every stream and close the socket."""
        actions = self._end_all()
        self._reset_streams()
        return [*actions, CloseAll(CloseCode.LIMITED, "limited")]

    @settled
    def on_drained(self, epoch: int, stream_id: int, nbytes: int) -> list[Action]:
        """Bytes reached the listener. Acks at the interval, or when the app could be out of window."""
        stream = self._streams.get(stream_id) if self.is_current(epoch) else None
        if stream is None:
            return []
        stream.drained += nbytes
        if stream.state is StreamState.DRAINING:
            if stream.drained == stream.received:
                self._close(stream_id)
                return [End(stream_id, stream.status, stream.received)]
            return []
        limits = self.settings.limits
        report = stream.unreported
        app_may_block = stream.unacked + limits.chunk_bytes > limits.window_bytes
        if report <= 0 or (report < limits.ack_every_bytes and not app_may_block):
            return []
        stream.acked += report
        return [SendText(frames.ack(stream_id, report))]

    def stall_delay(self, epoch: int, stream_id: int) -> float | None:
        """Seconds until the stream is stalled or too old, 0.0 once it is, None when it is gone."""
        stream = self._streams.get(stream_id) if self.is_current(epoch) else None
        if stream is None:
            return None
        delays = (
            self._window_delay(stream),
            self._lifetime_delay(stream),
            self._idle_delay(stream),
        )
        return min(delays)

    def _idle_delay(self, stream: Stream) -> float:
        """Seconds until an app that sent nothing, with nothing waiting for the listener, is idle."""
        limit = float(self.settings.limits.stall_timeout_s)
        if stream.state is StreamState.OPEN or stream.received != stream.drained:
            return (
                limit  # before `res` the head timeout rules; with bytes waiting the listener does
            )
        return max(0.0, limit - (self._clock() - stream.app_at))

    def _lifetime_delay(self, stream: Stream) -> float:
        age = self._clock() - stream.opened_at
        return max(0.0, float(self.settings.limits.stream_max_seconds) - age)

    def _window_delay(self, stream: Stream) -> float:
        """Seconds until the window ends with too little drained. Rolls the window when it is met."""
        limits = self.settings.limits
        limit = float(limits.stall_timeout_s)
        if stream.received == stream.drained:
            return limit  # nothing waits on the listener, so the app is the idle side
        left = limit - (self._clock() - stream.window_at)
        if left > 0:
            return left
        # 32 kbit/s audio drains about 240 KiB a minute, far above the default minimum.
        if stream.drained - stream.window_drained >= min(
            limits.min_drain_bytes, stream.received - stream.window_drained
        ):
            stream.window_at = self._clock()
            stream.window_drained = stream.drained
            return limit
        return 0.0

    @settled
    def on_stalled(self, epoch: int, stream_id: int) -> list[Action]:
        """The listener stalled, the app went idle or the stream is too old: end it."""
        stream = self._streams.get(stream_id)
        if stream is None or self.stall_delay(epoch, stream_id) != 0.0:
            return []
        if self._lifetime_delay(stream) == 0.0:
            error = "lifetime"
        elif self._idle_delay(stream) == 0.0:
            error = "idle"
        else:
            error = "stalled"
        self._close(stream_id, cancelled=True)
        return [
            SendText(frames.cancel(stream_id)),
            Abort(stream_id, stream.status, stream.received, error),
        ]

    @settled
    def on_listener_gone(self, epoch: int, stream_id: int) -> list[Action]:
        """The listener disconnected: tell the app to stop that one stream."""
        if not self.is_current(epoch) or stream_id not in self._streams:
            return []
        self._close(stream_id, cancelled=True)
        return [SendText(frames.cancel(stream_id))]

    @settled
    def on_head_timeout(self, epoch: int, stream_id: int) -> list[Action]:
        """No `res` arrived in time: tell the app and answer the listener 504."""
        stream = self._streams.get(stream_id) if self.is_current(epoch) else None
        if stream is None or stream.state is not StreamState.OPEN:
            return []
        self._close(stream_id, cancelled=True)
        return [
            SendText(frames.err(ErrorCode.TIMEOUT, stream_id)),
            Fail(stream_id, failures.TIMEOUT),
        ]

    @settled
    def on_internal_error(self, epoch: int, stream_id: int) -> list[Action]:
        """The relay failed on one stream: tell the app and end that response only."""
        stream = self._streams.get(stream_id) if self.is_current(epoch) else None
        return [] if stream is None else self._order_error(stream)

    @settled
    def on_socket_closed(self, epoch: int) -> list[Action]:
        """The current socket went away: end every stream on it."""
        if not self.is_current(epoch):
            return []
        actions = self._end_all()
        self._reset_streams()
        now = self._wall()
        self._touch_connected(now)  # the idle period runs from the moment the socket closed
        return actions

    async def on_alarm(self, socket_open: bool) -> list[Action]:
        """Run every job that is due. A job that fails is tried again after `retry_s`."""
        now = self._wall()
        self.alarm_fired()
        actions: list[Action] = []
        async with self._lock:
            for job in self.schedule.due_jobs(now):
                try:
                    actions += await self._run_job(job, now, socket_open)
                except Exception:
                    self.schedule.set(job, now + self.settings.timing.retry_s)
            if not self._wiped and (self._store.get(KEY_TOMBSTONE) != "1" or self.schedule.due):
                self.schedule.save(self._store)
        return actions

    async def _run_job(self, job: Job, now: float, socket_open: bool) -> list[Action]:
        match job:
            case Job.FLUSH:
                await self._flush(now)
            case Job.CHECK:
                return await self._check(now, socket_open)
            case Job.EXPIRE:
                await self._expire(now, socket_open)
            case Job.PURGE:
                await self._purge(now)
        return []

    async def _flush(self, now: float) -> None:
        token_hash = self._registry.token_hash
        flush = self._counters.take(now)
        if flush is not None and token_hash is not None:
            await usage.write(self._db, token_hash, flush)
            self._counters.commit(flush)
        self.schedule.clear(Job.FLUSH)
        self._note_traffic(now)

    async def _check(self, now: float, socket_open: bool) -> list[Action]:
        token_hash = self._registry.token_hash
        timing = self.settings.timing
        if token_hash is None or self._registry.tombstoned:
            self.schedule.clear(Job.CHECK)
            return []
        refusal = await self._registry.reconcile(
            token_hash, day_of(now), None, connected=socket_open
        )
        wait = timing.retry_s if self._registry.degraded else timing.check_interval_s
        self.schedule.set(Job.CHECK, now + wait)
        if socket_open:
            self._store.put(KEY_LAST_CONNECT_AT, repr(now))
            self.schedule.set(Job.EXPIRE, now + self.settings.retention.idle_expiry_s)
        if refusal is not None:
            return [CloseAll(CloseCode.EXPIRED, "expired")]
        return self._close_if_gated(now, socket_open)

    def _close_if_gated(self, now: float, socket_open: bool) -> list[Action]:
        if socket_open and self.gate(now) is not None:
            return [CloseAll(CloseCode.LIMITED, "limited")]
        return []

    async def _expire(self, now: float, socket_open: bool) -> None:
        """Delete a registration that has not connected for the idle period, keeping a tombstone."""
        if socket_open:
            self._touch_connected(now)  # a connected instance is never idle
            return
        last = self._store.get(KEY_LAST_CONNECT_AT)
        due = float(last) + self.settings.retention.idle_expiry_s if last else now
        if now < due:
            self.schedule.set(Job.EXPIRE, due)
            return
        try:
            await self._flush(now)
        except Exception:
            pass  # the counts of an address that is going away are not worth holding it open
        await self._registry.expire(day_of(now), now)
        self._counters = Counters(self._store)
        self._schedule = Schedule({})
        days = self.settings.retention.tombstone_retention_days
        if days is not None:
            self._schedule.set(Job.PURGE, now + days * 86400)

    async def _purge(self, now: float) -> None:
        days = self.settings.retention.tombstone_retention_days
        at = self._store.get(KEY_TOMBSTONED_AT)
        if days is None or at is None:
            self.schedule.clear(Job.PURGE)
            return
        due = float(at) + days * 86400
        if now < due:
            self.schedule.set(Job.PURGE, due)
            return
        await self._registry.purge()
        self._schedule = Schedule({})
        self._wiped = True

    async def refresh(self, socket_open: bool) -> list[Action]:
        """An operator changed a ban or a limit: re-read D1 and close the socket if now limited."""
        now = self._wall()
        async with self._lock:
            token_hash = self._registry.token_hash
            if token_hash is None or self._registry.tombstoned:
                return []
            await self._registry.reconcile(token_hash, day_of(now), None, connected=False)
            return self._close_if_gated(now, socket_open)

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
            self._waste()
            self._close(stream_id, cancelled=True)
            return [
                SendText(frames.err(ErrorCode.INTERNAL, stream_id)),
                Fail(stream_id, failures.ORIGIN_ERROR),
            ]
        stream.state = StreamState.HEADED
        stream.status = status
        stream.app_at = self._clock()
        head = frames.response_head(status, headers)
        body = stream.method != "HEAD" and status not in NO_BODY_STATUSES
        return [Head(stream_id, head.status, head.headers, body)]

    def _on_end(self, stream_id: int) -> list[Action]:
        stream = self._streams.get(stream_id)
        if stream is None:
            return self._unknown(stream_id)
        if stream.state in (StreamState.OPEN, StreamState.DRAINING):
            return self._order_error(stream)
        if stream.received != stream.drained:
            stream.state = StreamState.DRAINING
            return []
        self._close(stream_id)
        return [End(stream_id, stream.status, stream.received)]

    def _on_app_err(self, frame: dict[str, Any]) -> list[Action]:
        stream_id = frame.get("id")
        stream = self._streams.get(stream_id) if isinstance(stream_id, int) else None
        if stream is None:
            if not (isinstance(stream_id, int) and self._streams.was_cancelled(stream_id)):
                self._waste()
            return []
        # An unknown code is the app's own text, so it never reaches a log line.
        code = frame["code"]
        known = code if code in {c.value for c in ErrorCode} else "app_error"
        action = self._finish_failed(stream, known)
        self._close(stream.id)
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
        self._waste()
        return [SendText(frames.err(ErrorCode.UNKNOWN_ID, stream_id))]

    def _order_error(self, stream: Stream) -> list[Action]:
        """A frame the stream's state does not allow: end that stream only."""
        return self._end_with_err(stream, ErrorCode.INTERNAL)

    def _end_with_err(self, stream: Stream, code: ErrorCode) -> list[Action]:
        """Send the app `err` for one stream and end it. Its frames still in flight are dropped."""
        self._waste()
        action = self._finish_failed(stream, code.value)
        self._close(stream.id, cancelled=True)
        return [SendText(frames.err(code, stream.id)), action]

    def _protocol_error(self) -> list[Action]:
        return [
            SendText(frames.err(ErrorCode.BAD_FRAME)),
            CloseCurrent(CloseCode.PROTOCOL_ERROR, "protocol error"),
        ]

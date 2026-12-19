import asyncio
import json
import sqlite3
from collections.abc import Awaitable, Callable
from dataclasses import replace
from typing import Any

from app.config import DEFAULT_LIMITS, DEFAULT_RETENTION, Settings
from app.contract import CloseCode
from app.core import failures
from app.core.database import SqliteDatabase
from app.core.identity import sha256_hex
from app.core.instances import lookup
from app.core.migrations import apply_migrations
from app.core.relay_object import (
    Abort,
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
from relay_harness import sql_runner

TOKEN = "a1" * 32
SECRET = "b2" * 32
OTHER = "c3" * 32


def connect_headers(secret: str = SECRET, protocol: str = "1") -> dict[str, str]:
    return {
        "x-culvert-protocol": protocol,
        "x-culvert-token": TOKEN,
        "x-culvert-secret": secret,
        "user-agent": "MinusPod/0.0.0",
    }


class Rig:
    def __init__(self, settings: Settings | None = None) -> None:
        self.db = SqliteDatabase()
        self.connection = sqlite3.connect(":memory:")
        self.connection.row_factory = sqlite3.Row
        self.settings = settings or Settings()

    def core(self) -> RelayCore:
        """A fresh object over the same storage, as after a wake from hibernation."""
        store = SqlKeyValue(sql_runner(self.connection))
        return RelayCore(store, self.db, self.settings)


def run[T](rig: Rig, work: Callable[[], Awaitable[T]]) -> T:
    async def go() -> T:
        await apply_migrations(rig.db)
        return await work()

    return asyncio.run(go())


def texts(actions: list[Any]) -> list[dict[str, Any]]:
    return [json.loads(a.text) for a in actions if isinstance(a, SendText)]


def open_get(core: RelayCore, rest: str = "/x", sockets: bool = True) -> Opened:
    opened = core.open_stream("GET", rest, "", {"range": "bytes=0-1"}.get, "203.0.113.7", sockets)
    assert isinstance(opened, Opened)
    return opened


def test_first_connect_registers_in_both_stores() -> None:
    rig = Rig()

    async def work() -> None:
        core = rig.core()
        result = await core.connect(connect_headers(), "2026-12-19")
        assert result.refused is None and result.epoch == 1
        row = await lookup(rig.db, sha256_hex(TOKEN))
        assert row is not None and row.secret_hash == sha256_hex(SECRET)
        assert rig.core()._store.get("secret_hash") == sha256_hex(SECRET)

    run(rig, work)


def test_raw_token_and_secret_are_never_stored() -> None:
    rig = Rig()

    async def work() -> None:
        await rig.core().connect(connect_headers(), "2026-12-19")

    run(rig, work)
    rows = [tuple(r) for r in rig.connection.execute("SELECT * FROM kv")]
    rows += [tuple(r) for r in rig.db._connection.execute("SELECT * FROM instances")]
    dump = json.dumps(rows)
    assert TOKEN not in dump and SECRET not in dump


def test_wrong_secret_is_401_and_first_registration_wins() -> None:
    rig = Rig()

    async def work() -> None:
        await rig.core().connect(connect_headers(), "2026-12-19")
        result = await rig.core().connect(connect_headers(OTHER), "2026-12-19")
        assert result.refused == failures.SECRET_REJECTED
        again = await rig.core().connect(connect_headers(), "2026-12-19")
        assert again.refused is None

    run(rig, work)


def test_bad_headers_are_refused_before_any_storage() -> None:
    rig = Rig()

    async def work() -> None:
        assert (await rig.core().connect({}, "d")).refused == failures.BAD_REQUEST
        sent = connect_headers(protocol="2")
        assert (await rig.core().connect(sent, "d")).refused == failures.UNSUPPORTED_PROTOCOL
        assert rig.db.queries == 1  # only the migration table, no instances query

    run(rig, work)


def test_a_tombstone_in_storage_answers_410() -> None:
    rig = Rig()

    async def work() -> None:
        core = rig.core()
        await core.connect(connect_headers(), "2026-12-19")
        core._store.put("tombstone", "1")
        assert (await rig.core().connect(connect_headers(), "d")).refused == failures.EXPIRED

    run(rig, work)


def test_empty_storage_adopts_the_d1_row() -> None:
    rig = Rig()

    async def work() -> None:
        await rig.core().connect(connect_headers(), "2026-12-19")
        lost = Rig()
        lost.db = rig.db  # storage lost, D1 intact
        assert (
            await lost.core().connect(connect_headers(OTHER), "d")
        ).refused == failures.SECRET_REJECTED
        assert (await lost.core().connect(connect_headers(), "d")).refused is None
        await rig.db.execute("UPDATE instances SET tombstone = 1")
        fresh = Rig()
        fresh.db = rig.db
        assert (await fresh.core().connect(connect_headers(), "d")).refused == failures.EXPIRED
        assert fresh.core()._store.get("tombstone") == "1"

    run(rig, work)


def test_last_connected_day_is_written_once_a_day() -> None:
    rig = Rig()

    async def work() -> None:
        core = rig.core()
        await core.connect(connect_headers(), "2026-12-19")
        before = rig.db.queries
        await core.connect(connect_headers(), "2026-12-19")
        assert rig.db.queries == before  # same day: no database call
        await core.connect(connect_headers(), "2026-12-20")
        row = await lookup(rig.db, sha256_hex(TOKEN))
        assert row is not None
        assert (row.registered_day, row.last_connected_day) == ("2026-12-19", "2026-12-20")

    run(rig, work)


def test_a_new_connect_closes_the_previous_socket_and_ends_streams() -> None:
    rig = Rig()

    async def work() -> None:
        core = rig.core()
        first = await core.connect(connect_headers(), "d")
        opened = open_get(core)
        second = await core.connect(connect_headers(), "d")
        assert second.epoch == first.epoch + 1
        assert ClosePrevious(CloseCode.REPLACED, "replaced") in second.actions
        assert Fail(opened.id, failures.OFFLINE) in second.actions
        assert second.previous_epoch == first.epoch
        assert core.is_current(second.epoch) and not core.is_current(first.epoch)
        assert core.next_id == 1

    run(rig, work)


def test_ready_carries_the_limits_in_force() -> None:
    settings = Settings(limits=replace(DEFAULT_LIMITS, max_streams=3), retention=DEFAULT_RETENTION)
    rig = Rig(settings)

    async def work() -> None:
        result = await rig.core().connect(connect_headers(), "d")
        assert json.loads(result.ready)["maxStreams"] == 3

    run(rig, work)


def test_open_stream_when_offline_is_503() -> None:
    core = Rig().core()
    assert core.open_stream("GET", "/x", "", {}.get, "", False) == failures.OFFLINE


def test_open_stream_sends_req_with_allowlisted_headers_only() -> None:
    core = Rig().core()
    opened = core.open_stream(
        "GET", "/a/b", "key=1", {"range": "bytes=0-1", "cookie": "no"}.get, "203.0.113.7", True
    )
    assert isinstance(opened, Opened) and opened.id == 1
    assert texts(opened.actions) == [
        {
            "type": "req",
            "id": 1,
            "method": "GET",
            "path": "/a/b",
            "query": "key=1",
            "headers": {"range": "bytes=0-1"},
            "clientIp": "203.0.113.7",
        }
    ]
    assert open_get(core).id == 2


def test_restore_never_reuses_an_id() -> None:
    core = Rig().core()
    core.restore(7)
    assert open_get(core).id == 7
    core.restore(3)
    assert open_get(core).id == 8


def res(core: RelayCore, sid: int, status: int = 200, **headers: str) -> list[Any]:
    return core.on_text(
        json.dumps({"type": "res", "id": sid, "status": status, "headers": headers})
    )


def test_stream_runs_open_headed_body_ended() -> None:
    core = Rig().core()
    sid = open_get(core).id
    stream = core._streams.get(sid)
    assert stream is not None and stream.state.value == "open"
    head = res(core, sid, 206, **{"content-type": "audio/mpeg", "set-cookie": "x"})
    assert head == [Head(sid, 206, {"content-type": "audio/mpeg"}, True)]
    assert stream.state.value == "headed"
    assert core.on_binary(sid, 4 + 10) == [Write(sid, 10)]
    assert stream.state.value == "body" and stream.received == 10 and stream.unacked == 10
    assert core.on_text(json.dumps({"type": "end", "id": sid})) == [End(sid, 206, 10)]
    assert sid not in core._streams


def test_acks_follow_drained_bytes_at_the_interval() -> None:
    settings = Settings(limits=replace(DEFAULT_LIMITS, ack_every_bytes=10))
    core = Rig(settings).core()
    sid = open_get(core).id
    res(core, sid)
    assert core.on_drained(core.epoch, sid, 4) == []
    acks = core.on_drained(core.epoch, sid, 7)
    assert texts(acks) == [{"type": "ack", "id": sid, "bytes": 11}]
    assert core.on_drained(core.epoch, sid, 3) == []
    stream = core._streams.get(sid)
    assert stream is not None and stream.acked == 11 and stream.unreported == 3


def test_default_ack_interval_is_one_mib() -> None:
    core = Rig().core()
    sid = open_get(core).id
    res(core, sid)
    assert core.on_drained(core.epoch, sid, 1024 * 1024 - 1) == []
    assert texts(core.on_drained(core.epoch, sid, 1)) == [
        {"type": "ack", "id": sid, "bytes": 1024 * 1024}
    ]


def test_drained_for_an_unknown_stream_is_ignored() -> None:
    core = Rig().core()
    assert core.on_drained(core.epoch, 99, 5) == []


def test_listener_gone_cancels_and_drops_late_frames_silently() -> None:
    core = Rig().core()
    sid = open_get(core).id
    res(core, sid)
    assert texts(core.on_listener_gone(core.epoch, sid)) == [{"type": "cancel", "id": sid}]
    assert core.on_binary(sid, 8) == []
    assert core.on_text(json.dumps({"type": "end", "id": sid})) == []
    assert core.on_listener_gone(core.epoch, sid) == []


def test_head_timeout_sends_err_and_answers_504() -> None:
    core = Rig().core()
    sid = open_get(core).id
    actions = core.on_head_timeout(core.epoch, sid)
    assert texts(actions) == [{"type": "err", "code": "timeout", "id": sid}]
    assert Fail(sid, failures.TIMEOUT) in actions
    assert res(core, sid) == []  # a late res is dropped without an err


def test_head_timeout_after_the_head_does_nothing() -> None:
    core = Rig().core()
    sid = open_get(core).id
    res(core, sid)
    assert core.on_head_timeout(core.epoch, sid) == []


def test_unknown_ids_get_err_unknown_id() -> None:
    core = Rig().core()
    assert texts(core.on_binary(5, 8)) == [{"type": "err", "code": "unknown_id", "id": 5}]
    assert texts(res(core, 5)) == [{"type": "err", "code": "unknown_id", "id": 5}]
    assert texts(core.on_text('{"type":"end","id":5}')) == [
        {"type": "err", "code": "unknown_id", "id": 5}
    ]


def test_app_err_before_res_is_502_and_after_res_aborts() -> None:
    core = Rig().core()
    first, second = open_get(core).id, open_get(core).id
    res(core, second, 200, **{"content-length": "9"})
    core.on_binary(second, 6)
    assert core.on_text(json.dumps({"type": "err", "code": "origin_error", "id": first})) == [
        Fail(first, failures.ORIGIN_ERROR)
    ]
    assert core.on_text(json.dumps({"type": "err", "code": "internal", "id": second})) == [
        Abort(second, 200, 2, "internal")
    ]


def test_out_of_order_frames_end_only_that_stream() -> None:
    core = Rig().core()
    a, b = open_get(core).id, open_get(core).id
    actions = core.on_binary(a, 8)  # binary before res
    assert texts(actions) == [{"type": "err", "code": "internal", "id": a}]
    assert Fail(a, failures.ORIGIN_ERROR) in actions
    assert b in core._streams
    res(core, b)
    again = res(core, b)  # a second res
    assert texts(again) == [{"type": "err", "code": "internal", "id": b}]
    assert any(isinstance(x, Abort) for x in again)


def test_bad_status_and_bad_binary_sizes() -> None:
    core = Rig().core()
    sid = open_get(core).id
    assert Fail(sid, failures.ORIGIN_ERROR) in res(core, sid, 101)
    other = open_get(core).id
    res(core, other)
    for size in (4, 3, 4 + 262145):
        actions = core.on_binary(other, size)
        assert texts(actions) == [{"type": "err", "code": "bad_frame"}]
        assert actions[-1] == CloseCurrent(CloseCode.PROTOCOL_ERROR, "protocol error")


def test_malformed_text_closes_with_4003() -> None:
    actions = Rig().core().on_text("{not json")
    assert texts(actions) == [{"type": "err", "code": "bad_frame"}]
    assert actions[-1] == CloseCurrent(4003, "protocol error")


def test_unknown_frame_types_and_relay_only_types_are_ignored() -> None:
    core = Rig().core()
    assert core.on_text('{"type":"future"}') == []
    assert core.on_text('{"type":"ack","id":1,"bytes":1}') == []


def test_rotate_is_answered_rotate_failed_and_keeps_the_socket() -> None:
    actions = Rig().core().on_text(json.dumps({"type": "rotate", "secret": "e5" * 32}))
    assert texts(actions) == [{"type": "err", "code": "rotate_failed"}]
    assert not any(isinstance(a, CloseCurrent) for a in actions)


def test_socket_closed_ends_every_stream_of_the_current_epoch_only() -> None:
    rig = Rig()

    async def work() -> None:
        core = rig.core()
        old = await core.connect(connect_headers(), "d")
        waiting, running = open_get(core).id, open_get(core).id
        res(core, running)
        new = await core.connect(connect_headers(), "d")
        assert core.on_socket_closed(old.epoch) == []  # the replaced socket closing is ignored
        assert open_get(core).id == 1
        actions = core.on_socket_closed(new.epoch)
        assert Fail(1, failures.OFFLINE) in actions
        assert waiting != running and len(core._streams) == 0

    run(rig, work)


def test_internal_error_ends_one_stream() -> None:
    core = Rig().core()
    a, b = open_get(core).id, open_get(core).id
    res(core, a)
    actions = core.on_internal_error(core.epoch, a)
    assert texts(actions) == [{"type": "err", "code": "internal", "id": a}]
    assert b in core._streams and a not in core._streams
    assert core.on_internal_error(core.epoch, a) == []


def test_two_streams_are_independent() -> None:
    core = Rig().core()
    a, b = open_get(core).id, open_get(core).id
    res(core, a)
    res(core, b)
    assert core.on_binary(b, 6) == [Write(b, 2)]
    assert core.on_binary(a, 7) == [Write(a, 3)]
    sa, sb = core._streams.get(a), core._streams.get(b)
    assert sa is not None and sb is not None
    assert (sa.received, sb.received) == (3, 2)


def test_is_current_reads_the_stored_epoch_after_a_wake() -> None:
    rig = Rig()

    async def work() -> None:
        first = await rig.core().connect(connect_headers(), "d")
        woken = rig.core()
        assert woken.is_current(first.epoch) and not woken.is_current(first.epoch + 1)

    run(rig, work)


def test_head_requests_and_bodiless_statuses_carry_no_body() -> None:
    core = Rig().core()
    opened = core.open_stream("HEAD", "/x", "", {}.get, "", True)
    assert isinstance(opened, Opened)
    assert res(core, opened.id, 200) == [Head(opened.id, 200, {}, False)]
    sid = open_get(core).id
    assert res(core, sid, 304) == [Head(sid, 304, {}, False)]
    sid = open_get(core).id
    assert res(core, sid, 302) == [Head(sid, 302, {}, True)]


def test_stream_cap_answers_429_until_a_slot_frees() -> None:
    settings = Settings(limits=replace(DEFAULT_LIMITS, max_streams=8))
    core = Rig(settings).core()
    ids = [open_get(core).id for _ in range(8)]
    ninth = core.open_stream("GET", "/x", "", {}.get, "", True)
    assert ninth == failures.LIMITED
    assert ninth.status == 429 and ninth.headers == {"x-culvert": "limited", "retry-after": "5"}
    assert core.next_id == 9  # no id was allocated and no req frame built
    res(core, ids[0])
    core.on_text(json.dumps({"type": "end", "id": ids[0]}))
    assert open_get(core).id == 9


def exit_paths(core: RelayCore) -> list[Callable[[int], object]]:
    def end(sid: int) -> object:
        res(core, sid)
        return core.on_text(json.dumps({"type": "end", "id": sid}))

    def app_err(sid: int) -> object:
        return core.on_text(json.dumps({"type": "err", "code": "origin_error", "id": sid}))

    def bad_res(sid: int) -> object:
        return res(core, sid, 101)

    def out_of_order(sid: int) -> object:
        return core.on_binary(sid, 8)

    return [
        end,
        app_err,
        bad_res,
        out_of_order,
        lambda sid: core.on_listener_gone(core.epoch, sid),
        lambda sid: core.on_head_timeout(core.epoch, sid),
        lambda sid: core.on_internal_error(core.epoch, sid) or res(core, sid, 101),
    ]


def test_every_exit_frees_its_slot() -> None:
    settings = Settings(limits=replace(DEFAULT_LIMITS, max_streams=1))
    core = Rig(settings).core()
    for leave in exit_paths(core):
        sid = open_get(core).id
        assert core.open_stream("GET", "/x", "", {}.get, "", True) == failures.LIMITED
        leave(sid)
        assert len(core._streams) == 0, leave


def test_listener_gone_after_the_head_frees_the_slot() -> None:
    settings = Settings(limits=replace(DEFAULT_LIMITS, max_streams=1))
    core = Rig(settings).core()
    sid = open_get(core).id
    res(core, sid)
    core.on_binary(sid, 8)
    core.on_listener_gone(core.epoch, sid)
    assert isinstance(core.open_stream("GET", "/x", "", {}.get, "", True), Opened)


def test_socket_close_frees_every_slot() -> None:
    rig = Rig(Settings(limits=replace(DEFAULT_LIMITS, max_streams=2)))

    async def work() -> None:
        core = rig.core()
        sock = await core.connect(connect_headers(), "d")
        open_get(core)
        open_get(core)
        assert core.open_stream("GET", "/x", "", {}.get, "", True) == failures.LIMITED
        core.on_socket_closed(sock.epoch)
        assert isinstance(core.open_stream("GET", "/x", "", {}.get, "", True), Opened)

    run(rig, work)


def test_late_listener_gone_for_a_reused_id_leaves_the_new_stream() -> None:
    rig = Rig()

    async def work() -> None:
        core = rig.core()
        old = await core.connect(connect_headers(), "d")
        assert open_get(core).id == 1
        new = await core.connect(connect_headers(), "d")
        assert open_get(core).id == 1
        assert core.on_listener_gone(old.epoch, 1) == []
        assert core.on_head_timeout(old.epoch, 1) == []
        assert core.on_drained(old.epoch, 1, 10**7) == []
        assert core.on_internal_error(old.epoch, 1) == []
        stream = core._streams.get(1)
        assert stream is not None and stream.state.value == "open" and stream.drained == 0
        assert texts(core.on_listener_gone(new.epoch, 1)) == [{"type": "cancel", "id": 1}]

    run(rig, work)


def test_res_and_binary_from_an_old_epoch_are_ignored() -> None:
    rig = Rig()

    async def work() -> None:
        core = rig.core()
        old = await core.connect(connect_headers(), "d")
        open_get(core)
        await core.connect(connect_headers(), "d")
        assert open_get(core).id == 1
        frame = json.dumps({"type": "res", "id": 1, "status": 200, "headers": {}})
        assert core.on_text(frame, old.epoch) == []
        assert core.on_binary(1, 8, old.epoch) == []
        stream = core._streams.get(1)
        assert stream is not None and stream.state.value == "open" and stream.received == 0
        assert isinstance(core.on_text(frame, core.epoch)[0], Head)

    run(rig, work)


def test_replaced_socket_fails_its_pending_streams_once() -> None:
    rig = Rig()

    async def work() -> None:
        core = rig.core()
        first = await core.connect(connect_headers(), "d")
        waiting, running = open_get(core).id, open_get(core).id
        res(core, running)
        core.on_binary(running, 7)
        second = await core.connect(connect_headers(), "d")
        assert second.previous_epoch == first.epoch
        assert [a for a in second.actions if not isinstance(a, ClosePrevious)] == [
            Fail(waiting, failures.OFFLINE),
            Abort(running, 200, 3, "socket_closed"),
        ]
        assert core.on_socket_closed(first.epoch) == []
        assert open_get(core).id == 1
        assert core.on_socket_closed(first.epoch) == []
        assert len(core._streams) == 1  # the new epoch's stream is untouched

    run(rig, work)

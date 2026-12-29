"""Self-heal, expiry, the alarm scheduler, usage flushes, limits and bans, on a fake clock."""

import json
from dataclasses import replace
from typing import Any

import pytest
from ops import (
    DAY,
    IP_SECRET,
    KEYED,
    NOON,
    PRODUCTION,
    TOKEN_HASH,
    Ops,
    open_get,
    run,
    with_quotas,
)
from rig import OTHER, SECRET, TOKEN

from app.config import (
    DEFAULT_QUOTAS,
    DEFAULT_RETENTION,
    DEFAULT_TIMING,
    Settings,
    settings_from_vars,
)
from app.contract import CloseCode
from app.core import bans, failures, instances
from app.core.bans import BanKind
from app.core.relay_object import Abort, CloseAll, Opened
from app.core.scheduler import Job, Schedule
from app.services.limits import kill_switch_answer, limited_answer
from app.utils.security import ip_hash

HOUR = 3600
IDLE = DEFAULT_RETENTION.idle_expiry_s


def closes(actions: list[Any]) -> list[int]:
    return [int(a.code) for a in actions if isinstance(a, CloseAll)]


# --- the D1 mirror and its self-heal -------------------------------------------------------


def test_a_row_deleted_while_the_socket_is_live_is_back_at_the_daily_check() -> None:
    ops = Ops()

    async def work() -> None:
        core = ops.core()
        assert (await ops.connect(core)).refused is None
        await ops.db.execute("DELETE FROM instances")
        assert await ops.listener() == failures.UNKNOWN_TOKEN  # listeners see 404 until the check
        ops.now += DAY + 1
        await ops.core().on_alarm(True)
        assert await ops.listener() == TOKEN_HASH
        row = await instances.lookup(ops.db, TOKEN_HASH)
        assert row is not None and not row.tombstone

    run(ops, work)


def test_a_row_deleted_is_back_at_the_next_connect() -> None:
    ops = Ops()

    async def work() -> None:
        await ops.connect(ops.core())
        await ops.db.execute("DELETE FROM instances")
        assert (await ops.connect(ops.core())).refused is None
        assert await ops.listener() == TOKEN_HASH

    run(ops, work)


def test_a_wrong_secret_cannot_use_a_missing_row_to_register() -> None:
    ops = Ops()

    async def work() -> None:
        await ops.connect(ops.core())
        await ops.db.execute("DELETE FROM instances")
        assert (await ops.connect(ops.core(), OTHER)).refused == failures.SECRET_REJECTED
        assert await ops.listener() == failures.UNKNOWN_TOKEN  # the refused connect wrote nothing

    run(ops, work)


def test_d1_ahead_of_the_object_after_a_failed_write_back_is_rewritten() -> None:
    ops = Ops()

    async def work() -> None:
        await ops.connect(ops.core())
        await instances.set_secret_hash(
            ops.db, TOKEN_HASH, "f" * 64
        )  # a rotation whose undo failed
        assert (await ops.connect(ops.core())).refused is None  # the object still holds the old one
        row = await instances.lookup(ops.db, TOKEN_HASH)
        assert row is not None and row.secret_hash != "f" * 64
        assert (await ops.connect(ops.core(), OTHER)).refused == failures.SECRET_REJECTED

    run(ops, work)


def test_lost_object_storage_checks_d1_before_a_first_registration() -> None:
    ops = Ops()

    async def work() -> None:
        await ops.connect(ops.core())
        ops.lose_object_storage()
        assert (await ops.connect(ops.core(), OTHER)).refused == failures.SECRET_REJECTED
        assert (await ops.connect(ops.core())).refused is None

    run(ops, work)


def test_a_tombstone_in_the_object_comes_back_to_a_deleted_row() -> None:
    ops = Ops()

    async def work() -> None:
        core = ops.core()
        await ops.connect(core)
        await core._registry.expire(ops.today, ops.now)
        await ops.db.execute("DELETE FROM instances")
        assert (await ops.connect(ops.core())).refused == failures.EXPIRED
        assert await ops.listener() == failures.EXPIRED

    run(ops, work)


def test_a_tombstone_in_d1_closes_a_live_socket_with_4004_at_the_next_check() -> None:
    ops = Ops()

    async def work() -> None:
        await ops.connect(ops.core())
        await ops.db.execute("UPDATE instances SET tombstone = 1")
        ops.now += DAY + 1
        actions = await ops.core().on_alarm(True)
        assert closes(actions) == [CloseCode.EXPIRED]
        assert (await ops.connect(ops.core())).refused == failures.EXPIRED

    run(ops, work)


def test_a_d1_failure_on_a_known_instance_does_not_stop_the_connect() -> None:
    ops = Ops()

    class Down:
        def __getattr__(self, name: str) -> Any:
            async def fail(*args: Any) -> Any:
                raise RuntimeError("D1 is down")

            return fail

    async def work() -> None:
        await ops.connect(ops.core())
        core = ops.core()
        core._registry._db = Down()  # type: ignore[assignment]
        assert (await ops.connect(core)).refused is None
        assert core.schedule.due[Job.CHECK] <= ops.now + DEFAULT_TIMING.retry_s

    run(ops, work)


# --- idle expiry ---------------------------------------------------------------------------


def test_an_idle_registration_expires_with_a_tombstone_in_both_stores() -> None:
    ops = Ops()

    async def work() -> None:
        core = ops.core()
        await ops.connect(core)
        core.on_socket_closed(core.epoch)
        ops.now += IDLE + 1
        await ops.core().on_alarm(False)
        row = await instances.lookup(ops.db, TOKEN_HASH)
        assert row is not None and row.tombstone and row.tombstoned_day == ops.today
        assert row.secret_hash == instances.BLANK_HASH and row.last_ip_hash is None
        assert await ops.listener() == failures.EXPIRED
        assert (await ops.connect(ops.core())).refused == failures.EXPIRED
        assert (await ops.connect(ops.core(), OTHER)).refused == failures.EXPIRED
        keys = {r["key"] for r in ops.kv.execute("SELECT key FROM kv")}
        assert keys == {"token_hash", "tombstone", "tombstoned_day", "tombstoned_at"}

    run(ops, work)


def test_a_socket_that_stays_open_is_never_idle() -> None:
    ops = Ops()

    async def work() -> None:
        await ops.connect(ops.core())
        for _ in range(4):
            ops.now += IDLE
            await ops.core().on_alarm(True)
        row = await instances.lookup(ops.db, TOKEN_HASH)
        assert row is not None and not row.tombstone
        assert (await ops.connect(ops.core())).refused is None

    run(ops, work)


def test_the_idle_period_runs_from_the_moment_the_socket_closed() -> None:
    ops = Ops()

    async def work() -> None:
        core = ops.core()
        await ops.connect(core)
        ops.now += IDLE - 10  # connected the whole time
        await ops.core().on_alarm(True)
        core.on_socket_closed(core.epoch)
        ops.now += 20
        await ops.core().on_alarm(False)
        assert await ops.listener() == TOKEN_HASH  # not idle yet
        ops.now += IDLE
        await ops.core().on_alarm(False)
        assert await ops.listener() == failures.EXPIRED

    run(ops, work)


def test_a_replaced_socket_closing_does_not_restart_the_idle_clock() -> None:
    ops = Ops()

    async def work() -> None:
        first = ops.core()
        first_epoch = (await ops.connect(first)).epoch
        ops.now += 100
        await ops.connect(ops.core())
        stamp = ops.kv.execute("SELECT value FROM kv WHERE key = 'last_connect_at'").fetchone()
        ops.now += 100
        ops.core().on_socket_closed(first_epoch)
        again = ops.kv.execute("SELECT value FROM kv WHERE key = 'last_connect_at'").fetchone()
        assert stamp["value"] == again["value"]

    run(ops, work)


def test_tombstones_are_kept_unless_a_retention_is_set() -> None:
    ops = Ops()

    async def work() -> None:
        core = ops.core()
        await ops.connect(core)
        core.on_socket_closed(core.epoch)
        ops.now += IDLE + 1
        after = ops.core()
        await after.on_alarm(False)
        assert after.schedule.next_alarm() is None

    run(ops, work)


def test_a_tombstone_is_dropped_after_its_retention_and_the_address_is_free() -> None:
    retention = replace(DEFAULT_RETENTION, tombstone_retention_days=2)
    ops = Ops(Settings(retention=retention))

    async def work() -> None:
        core = ops.core()
        await ops.connect(core)
        core.on_socket_closed(core.epoch)
        ops.now += IDLE + 1
        await ops.core().on_alarm(False)
        ops.now += DAY
        await ops.core().on_alarm(False)
        assert await ops.listener() == failures.EXPIRED  # one day in
        ops.now += DAY + 1
        await ops.core().on_alarm(False)
        assert await ops.listener() == failures.UNKNOWN_TOKEN
        assert not list(ops.kv.execute("SELECT * FROM kv"))
        assert (await ops.connect(ops.core())).refused is None

    run(ops, work)


# --- the alarm scheduler -------------------------------------------------------------------


def test_the_schedule_serves_the_earliest_job_and_runs_due_jobs_in_order() -> None:
    schedule = Schedule({})
    assert schedule.next_alarm() is None
    schedule.set(Job.EXPIRE, 300.0)
    schedule.set(Job.CHECK, 200.0)
    schedule.set(Job.FLUSH, 250.0)
    assert schedule.next_alarm() == 200.0
    assert schedule.due_jobs(199.0) == []
    assert schedule.due_jobs(260.0) == [Job.FLUSH, Job.CHECK]
    assert schedule.due_jobs(300.0) == [Job.FLUSH, Job.CHECK, Job.EXPIRE]
    schedule.set_if_absent(Job.FLUSH, 999.0)
    assert schedule.due[Job.FLUSH] == 250.0
    schedule.clear(Job.CHECK)
    assert schedule.next_alarm() == 250.0


def test_the_schedule_survives_a_wake() -> None:
    ops = Ops()

    async def work() -> None:
        core = ops.core()
        await ops.connect(core)
        woken = ops.core()
        assert woken.schedule.due == core.schedule.due
        assert woken.schedule.next_alarm() == ops.now + DEFAULT_TIMING.check_interval_s

    run(ops, work)


def test_the_alarm_is_set_once_per_change() -> None:
    ops = Ops()

    async def work() -> None:
        core = ops.core()
        await ops.connect(core)
        first = core.alarm_to_set()
        assert first == ops.now + DEFAULT_TIMING.check_interval_s
        core.alarm_armed(first)
        assert core.alarm_to_set() is None  # unchanged: no second setAlarm
        opened = open_get(core)
        assert isinstance(opened, Opened)
        assert core.alarm_to_set() == ops.now + DEFAULT_TIMING.flush_interval_s  # earlier job

    run(ops, work)


def test_one_alarm_runs_the_flush_the_check_and_the_expiry_that_are_due() -> None:
    ops = Ops()

    async def work() -> None:
        core = ops.core()
        await ops.connect(core)
        open_get(core)
        core.on_socket_closed(core.epoch)
        ops.now += IDLE + 1
        woken = ops.core()
        await woken.on_alarm(False)
        usage = await ops.rows("SELECT requests FROM usage")
        assert usage == [{"requests": 1}]  # flushed before the registration went
        assert await ops.listener() == failures.EXPIRED

    run(ops, work)


def test_a_failing_job_is_retried_and_the_others_still_run() -> None:
    ops = Ops()

    async def work() -> None:
        core = ops.core()
        await ops.connect(core)
        open_get(core)
        ops.now += DAY + 1
        woken = core
        real = woken._db.batch
        calls = {"n": 0}

        async def flaky(statements: Any) -> None:
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("D1 write failed")
            await real(statements)

        woken._db.batch = flaky  # type: ignore[method-assign]
        await woken.on_alarm(True)
        assert woken.schedule.due[Job.FLUSH] == ops.now + DEFAULT_TIMING.retry_s
        assert Job.CHECK in woken.schedule.due  # the check ran and set its next day
        ops.now += DEFAULT_TIMING.retry_s
        await woken.on_alarm(True)
        total = await ops.rows("SELECT SUM(requests) AS n FROM usage")
        assert total == [{"n": 1}]  # counted once, though the first write failed

    run(ops, work)


# --- usage flush ---------------------------------------------------------------------------


def test_no_database_call_is_made_by_a_listener_request() -> None:
    ops = Ops()

    async def work() -> None:
        core = ops.core()
        await ops.connect(core)
        before = ops.db.queries
        for _ in range(5):
            opened = open_get(core)
            assert isinstance(opened, Opened)
        assert ops.db.queries == before

    run(ops, work)


def test_traffic_is_flushed_once_per_interval_and_only_when_there_was_some() -> None:
    ops = Ops()

    async def work() -> None:
        core = ops.core()
        await ops.connect(core)
        assert Job.FLUSH not in core.schedule.due  # nothing relayed, nothing to write
        ops.now += DAY + 1
        await ops.core().on_alarm(True)
        assert await ops.rows("SELECT * FROM usage") == []
        core = ops.core()
        opened = open_get(core)
        assert isinstance(opened, Opened)
        assert core.schedule.due[Job.FLUSH] == ops.now + HOUR
        ops.now += HOUR
        await core.on_alarm(True)
        row = (await ops.rows("SELECT * FROM usage"))[0]
        assert (row["token_hash"], row["day"], row["requests"]) == (TOKEN_HASH, ops.today, 1)
        assert Job.FLUSH not in core.schedule.due

    run(ops, work)


def test_a_flush_adds_to_the_day_and_keeps_the_peak() -> None:
    ops = Ops()

    async def work() -> None:
        core = ops.core()
        await ops.connect(core)
        for _ in range(3):
            assert isinstance(open_get(core), Opened)
        core.on_socket_closed(core.epoch)
        ops.now += HOUR
        await core.on_alarm(False)
        await ops.connect(core)
        assert isinstance(open_get(core), Opened)
        ops.now += HOUR
        await core.on_alarm(True)
        row = (await ops.rows("SELECT * FROM usage"))[0]
        assert (row["requests"], row["peak_streams"]) == (4, 3)

    run(ops, work)


def test_active_seconds_count_only_time_with_a_stream_open() -> None:
    ops = Ops()

    async def work() -> None:
        core = ops.core()
        await ops.connect(core)
        opened = open_get(core)
        assert isinstance(opened, Opened)
        ops.now += 30
        core.on_socket_closed(core.epoch)
        ops.now += HOUR
        await core.on_alarm(False)
        assert (await ops.rows("SELECT active_seconds FROM usage")) == [{"active_seconds": 30}]

    run(ops, work)


def test_error_classes_are_counted_without_an_instance() -> None:
    ops = Ops()

    async def work() -> None:
        core = ops.core()
        await ops.connect(core)
        core.on_socket_closed(core.epoch)
        assert open_get(core, sockets=False) == failures.OFFLINE
        ops.now += HOUR
        await core.on_alarm(False)
        rows = await ops.rows("SELECT window, name, value FROM relay_counters")
        assert rows == [{"window": ops.today, "name": "error:offline", "value": 1}]

    run(ops, work)


# --- limits and bans -----------------------------------------------------------------------


def limited(settings: Settings) -> Ops:
    return Ops(with_quotas(settings, daily_requests=2, daily_bytes=1000))


def test_a_listener_over_the_request_limit_gets_429_until_the_daily_reset() -> None:
    ops = limited(Settings())

    async def work() -> None:
        core = ops.core()
        await ops.connect(core)
        for _ in range(2):
            opened = open_get(core)
            assert isinstance(opened, Opened)
            core.on_text(json.dumps({"type": "res", "id": opened.id, "status": 204, "headers": {}}))
            core.on_text(json.dumps({"type": "end", "id": opened.id}))
        answer = open_get(core)
        assert answer == failures.limited_until(12 * HOUR)  # noon: twelve hours to midnight
        assert answer.headers["x-culvert"] == "limited"

    run(ops, work)


def test_the_socket_is_closed_with_4002_once_the_last_stream_ends_over_the_limit() -> None:
    ops = limited(Settings())

    async def work() -> None:
        core = ops.core()
        await ops.connect(core)
        ids = []
        for _ in range(2):
            opened = open_get(core)
            assert isinstance(opened, Opened)
            ids.append(opened.id)
        core.on_text(json.dumps({"type": "res", "id": ids[0], "status": 204, "headers": {}}))
        assert closes(core.on_text(json.dumps({"type": "end", "id": ids[0]}))) == []
        core.on_text(json.dumps({"type": "res", "id": ids[1], "status": 204, "headers": {}}))
        assert closes(core.on_text(json.dumps({"type": "end", "id": ids[1]}))) == [4002]

    run(ops, work)


def test_passing_the_byte_limit_cuts_the_streams_and_closes_with_4002() -> None:
    ops = limited(Settings())

    async def work() -> None:
        core = ops.core()
        await ops.connect(core)
        opened = open_get(core)
        assert isinstance(opened, Opened)
        sid = opened.id
        core.on_text(json.dumps({"type": "res", "id": sid, "status": 200, "headers": {}}))
        actions = core.on_binary(sid, 4 + 600)
        assert not any(isinstance(a, Abort) for a in actions) and closes(actions) == []
        actions = core.on_binary(sid, 4 + 600)
        assert closes(actions) == [4002]
        assert any(isinstance(a, Abort) for a in actions)

    run(ops, work)


def test_the_request_limit_never_cuts_a_stream_that_is_already_running() -> None:
    ops = limited(Settings())

    async def work() -> None:
        core = ops.core()
        await ops.connect(core)
        sid = [open_get(core).id for _ in range(2)][-1]  # the second request reaches the limit
        core.on_text(json.dumps({"type": "res", "id": sid, "status": 200, "headers": {}}))
        for _ in range(3):
            assert closes(core.on_binary(sid, 4 + 100)) == []

    run(ops, work)


def test_the_counters_reset_at_the_day_boundary_and_connect_works_again() -> None:
    ops = limited(Settings())

    async def work() -> None:
        core = ops.core()
        await ops.connect(core)
        for _ in range(2):
            assert isinstance(open_get(core), Opened)
        core.on_socket_closed(core.epoch)
        assert (await ops.connect(ops.core())).refused == failures.limited_until(12 * HOUR)
        ops.now += 13 * HOUR
        again = ops.core()
        assert (await ops.connect(again)).refused is None
        assert isinstance(open_get(again), Opened)

    run(ops, work)


def test_per_instance_overrides_replace_the_defaults() -> None:
    ops = limited(Settings())

    async def work() -> None:
        core = ops.core()
        await ops.connect(core)
        await instances.set_overrides(ops.db, TOKEN_HASH, 3, 50, None)
        assert closes(await core.refresh(True)) == []
        assert core.effective().daily_requests == 50 and core.effective().max_streams == 3
        for _ in range(3):
            assert isinstance(open_get(core), Opened)
        assert open_get(core) == failures.LIMITED  # the stream cap, 3 now
        ready = json.loads((await ops.connect(ops.core())).ready)
        assert ready["maxStreams"] == 3

    run(ops, work)


def test_lowering_an_override_closes_a_live_socket_that_is_over_it() -> None:
    ops = Ops()

    async def work() -> None:
        core = ops.core()
        await ops.connect(core)
        for _ in range(2):
            assert isinstance(open_get(core), Opened)
        await instances.set_overrides(ops.db, TOKEN_HASH, None, 2, None)
        await core.refresh(True)
        core.on_socket_closed(core.epoch)
        assert open_get(core, sockets=False) == failures.limited_until(12 * HOUR)

    run(ops, work)


def test_a_token_ban_stops_listeners_connects_and_the_live_socket() -> None:
    ops = Ops()

    async def work() -> None:
        core = ops.core()
        await ops.connect(core)
        await bans.add(ops.db, BanKind.TOKEN, TOKEN_HASH, "test", ops.today)
        await instances.set_banned(ops.db, TOKEN_HASH, True)
        assert await ops.listener() == failures.limited_until(12 * HOUR)  # the Worker, no object
        assert closes(await core.refresh(True)) == [4002]
        assert open_get(core) == failures.limited_until(12 * HOUR)  # the object's own flag
        assert (await ops.connect(ops.core())).refused == failures.limited_until(12 * HOUR)
        await bans.remove(ops.db, BanKind.TOKEN, TOKEN_HASH)
        await instances.set_banned(ops.db, TOKEN_HASH, False)
        assert closes(await core.refresh(False)) == []
        assert (await ops.connect(ops.core())).refused is None
        assert await ops.listener() == TOKEN_HASH

    run(ops, work)


def test_a_banned_token_cannot_register_before_it_ever_connected() -> None:
    ops = Ops()

    async def work() -> None:
        await bans.add(ops.db, BanKind.TOKEN, TOKEN_HASH, "test", ops.today)
        assert (await ops.connect(ops.core())).refused is not None
        assert await ops.listener() == failures.UNKNOWN_TOKEN

    run(ops, work)


def test_a_network_ban_refuses_connects_and_closes_sockets_last_seen_there() -> None:
    ops = Ops(PRODUCTION, KEYED)
    banned = ip_hash("203.0.113.7", IP_SECRET)
    assert banned is not None

    async def work() -> None:
        core = ops.core()
        await ops.connect(core, ip="203.0.113.7")
        await bans.add(ops.db, BanKind.IP, banned, "test", ops.today)
        assert closes(await core.refresh(True)) == [4002]
        assert (await ops.connect(ops.core(), ip="203.0.113.7")).refused is not None
        assert (await ops.connect(ops.core(), ip="203.0.113.9")).refused is None
        await bans.remove(ops.db, BanKind.IP, banned)
        await ops.core().refresh(False)
        assert (await ops.connect(ops.core(), ip="203.0.113.7")).refused is None

    run(ops, work)


def test_the_kill_switch_refuses_connects_and_requests() -> None:
    ops = Ops(with_quotas(Settings(), kill_switch=True))

    async def work() -> None:
        kill_switch = failures.limited_until(DEFAULT_QUOTAS.kill_switch_retry_s)
        assert kill_switch.headers["retry-after"] == "900"
        assert (await ops.connect(ops.core())).refused == kill_switch
        assert open_get(ops.core()) == kill_switch
        assert kill_switch_answer(ops.settings) == kill_switch

    run(ops, work)


def test_the_kill_switch_retry_after_is_a_var_and_daily_limits_keep_midnight() -> None:
    settings = settings_from_vars({"KILL_SWITCH": "true", "KILL_SWITCH_RETRY_S": "60"}.get)
    assert kill_switch_answer(settings) == failures.limited_until(60)
    assert limited_answer(NOON) == failures.limited_until(12 * HOUR)


def test_a_row_deleted_keeps_the_overrides_and_loses_the_ban() -> None:
    ops = Ops()

    async def work() -> None:
        core = ops.core()
        await ops.connect(core)
        await instances.set_overrides(ops.db, TOKEN_HASH, 2, 500, 1024)
        await bans.add(ops.db, BanKind.TOKEN, TOKEN_HASH, "test", ops.today)
        await core.refresh(True)
        await ops.db.execute("DELETE FROM instances")
        await ops.db.execute("DELETE FROM bans")
        assert (await ops.connect(core)).refused is None
        row = await instances.lookup(ops.db, TOKEN_HASH)
        assert row is not None
        assert (row.streams_override, row.daily_requests_override, row.daily_bytes_override) == (
            2,
            500,
            1024,
        )
        assert not row.banned

    run(ops, work)


# --- registration limit and the IP hash ----------------------------------------------------


def registering(ops: Ops, token_hex: str, ip: str) -> Any:
    """Connect `token_hex` over its own object storage and the shared D1."""
    sibling = Ops(ops.settings, ops.secrets)
    sibling.db, sibling.now = ops.db, ops.now
    sibling.kv = ops.stores.setdefault(token_hex, sibling.kv)
    headers = {
        "x-culvert-protocol": "1",
        "x-culvert-token": token_hex,
        "x-culvert-secret": SECRET,
        "user-agent": "MinusPod/0.0.0",
    }
    return sibling.core().connect(headers, ops.today, ip)


def test_registrations_from_one_network_are_limited_per_day() -> None:
    ops = Ops(with_quotas(PRODUCTION, registrations_per_ip_day=2), KEYED)

    async def work() -> None:
        assert (await registering(ops, "a1" * 32, "203.0.113.7")).refused is None
        assert (await registering(ops, "a2" * 32, "203.0.113.7")).refused is None
        third = await registering(ops, "a3" * 32, "203.0.113.7")
        assert third.refused == failures.limited_until(12 * HOUR)
        assert (await registering(ops, "a3" * 32, "203.0.113.99")).refused is None
        assert (await registering(ops, "a1" * 32, "203.0.113.7")).refused is None  # a reconnect
        ops.now += 13 * HOUR
        assert (await registering(ops, "a4" * 32, "203.0.113.7")).refused is None

    run(ops, work)


def test_moving_to_another_network_does_not_free_the_registration_limit() -> None:
    ops = Ops(with_quotas(PRODUCTION, registrations_per_ip_day=2), KEYED)

    async def work() -> None:
        for token in ("a1" * 32, "a2" * 32):
            assert (await registering(ops, token, "203.0.113.7")).refused is None
            assert (await registering(ops, token, "203.0.113.99")).refused is None  # moved
        refused = await registering(ops, "a3" * 32, "203.0.113.7")
        assert refused.refused == failures.limited_until(12 * HOUR)
        assert (await registering(ops, "a3" * 32, "203.0.113.99")).refused is None
        assert (await registering(ops, "a4" * 32, "203.0.113.99")).refused is None

    run(ops, work)


def test_a_relay_without_the_ip_secret_refuses_registration_outside_development() -> None:
    ops = Ops(PRODUCTION, None)

    async def work() -> None:
        assert (await ops.connect(ops.core(), ip="203.0.113.7")).refused == failures.UNAVAILABLE
        assert await ops.listener() == failures.UNKNOWN_TOKEN

    run(ops, work)


def test_a_registered_instance_still_connects_when_the_secret_goes_missing() -> None:
    keyed = Ops(PRODUCTION, KEYED)

    async def work() -> None:
        await keyed.connect(keyed.core(), ip="203.0.113.7")
        keyed.secrets = replace(KEYED, ip_hash_secret=None)
        assert (await keyed.connect(keyed.core(), ip="203.0.113.7")).refused is None

    run(keyed, work)


def test_development_registers_without_an_ip_hash() -> None:
    ops = Ops(Settings(), None)

    async def work() -> None:
        assert (await ops.connect(ops.core(), ip="203.0.113.7")).refused is None
        row = await instances.lookup(ops.db, TOKEN_HASH)
        assert row is not None and row.last_ip_hash is None

    run(ops, work)


def test_the_network_is_stored_only_as_a_salted_hash() -> None:
    ops = Ops(PRODUCTION, KEYED)

    async def work() -> None:
        await ops.connect(ops.core(), ip="2001:db8:5:6::9")
        row = await instances.lookup(ops.db, TOKEN_HASH)
        assert row is not None and row.last_ip_hash == ip_hash("2001:db8:5::", IP_SECRET)

    run(ops, work)
    dump = ops.dump()
    for raw in ("2001:db8", "203.0.113", TOKEN, SECRET, IP_SECRET):
        assert raw not in dump


@pytest.mark.parametrize("env", ["development", "production"])
def test_the_ready_frame_reports_the_effective_stream_cap(env: str) -> None:
    ops = Ops(Settings(environment=env), KEYED)

    async def work() -> None:
        ready = json.loads((await ops.connect(ops.core(), ip="203.0.113.7")).ready)
        assert ready["maxStreams"] == 8

    run(ops, work)

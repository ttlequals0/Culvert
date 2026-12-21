import asyncio
import json
from dataclasses import replace

from rig import Rig, open_get, res, texts

from app.config import DEFAULT_LIMITS, Settings
from app.core import failures
from app.core.pending import PendingTable
from app.core.relay_object import Abort, End, RelayCore, Write

LIMIT = 60


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def setup(**limits: int) -> tuple[RelayCore, Clock]:
    clock = Clock()
    settings = Settings(limits=replace(DEFAULT_LIMITS, stall_timeout_s=LIMIT, **limits))
    return Rig(settings).core(clock=clock), clock


def body_stream(core: RelayCore) -> int:
    sid = open_get(core).id
    res(core, sid)
    return sid


def test_the_default_stall_timeout_is_sixty_seconds() -> None:
    assert DEFAULT_LIMITS.stall_timeout_s == 60


def test_a_stream_with_no_bytes_waiting_is_not_a_listener_stall() -> None:
    core, clock = setup()
    sid = body_stream(core)
    assert core.stall_delay(core.epoch, sid) == LIMIT
    clock.now += LIMIT - 1
    assert core.stall_delay(core.epoch, sid) == 1
    assert core.on_stalled(core.epoch, sid) == []


def test_undrained_bytes_count_down_to_a_stall() -> None:
    core, clock = setup()
    sid = body_stream(core)
    core.on_binary(sid, 4 + 100)
    clock.now += 25
    assert core.stall_delay(core.epoch, sid) == LIMIT - 25
    assert core.on_stalled(core.epoch, sid) == []
    clock.now += LIMIT - 25
    assert core.stall_delay(core.epoch, sid) == 0.0


def test_a_stalled_stream_is_cancelled_aborted_and_frees_its_slot() -> None:
    core, clock = setup(max_streams=1)
    sid = body_stream(core)
    core.on_binary(sid, 4 + 100)
    assert core.open_stream("GET", "/y", "", {}.get, "203.0.113.7", True) == failures.LIMITED
    clock.now += LIMIT
    actions = core.on_stalled(core.epoch, sid)
    assert texts(actions) == [{"type": "cancel", "id": sid}]
    assert Abort(sid, 200, 100, "stalled") in actions
    assert core.open_stream("GET", "/y", "", {}.get, "203.0.113.7", True) != failures.LIMITED
    assert core.stall_delay(core.epoch, sid) is None


def test_end_keeps_the_slot_and_stall_deadline_until_the_listener_drains() -> None:
    core, clock = setup(max_streams=1)
    sid = body_stream(core)
    core.on_binary(sid, 104)
    assert core.on_text(json.dumps({"type": "end", "id": sid})) == []
    assert core.open_stream("GET", "/y", "", {}.get, "203.0.113.7", True) == failures.LIMITED
    clock.now += LIMIT
    assert core.stall_delay(core.epoch, sid) == 0
    assert Abort(sid, 200, 100, "stalled") in core.on_stalled(core.epoch, sid)
    assert core.on_drained(core.epoch, sid, 100) == []
    assert open_get(core).id != sid


def test_end_finishes_only_after_the_last_buffered_byte_drains() -> None:
    core, clock = setup()
    sid = body_stream(core)
    core.on_binary(sid, 104)
    core.on_text(json.dumps({"type": "end", "id": sid}))
    clock.now += LIMIT / 2
    assert core.on_drained(core.epoch, sid, 99) == []
    assert core.stall_delay(core.epoch, sid) is not None
    assert core.on_drained(core.epoch, sid, 1) == [End(sid, 200, 100)]
    assert core.stall_delay(core.epoch, sid) is None


def test_frames_in_flight_for_a_stalled_id_are_dropped_without_err() -> None:
    core, clock = setup()
    sid = body_stream(core)
    core.on_binary(sid, 4 + 100)
    clock.now += LIMIT
    core.on_stalled(core.epoch, sid)
    assert core.on_binary(sid, 4 + 100) == []
    assert core.on_text(json.dumps({"type": "end", "id": sid})) == []


def test_the_defaults_are_a_minimum_drain_and_a_lifetime_cap() -> None:
    assert DEFAULT_LIMITS.min_drain_bytes == 65536
    assert DEFAULT_LIMITS.stream_max_seconds == 21600


def test_a_trickle_below_the_minimum_over_one_window_is_ended() -> None:
    core, clock = setup(min_drain_bytes=1000)
    sid = body_stream(core)
    core.on_binary(sid, 4 + 5000)
    for _ in range(5):
        clock.now += LIMIT / 5
        core.on_drained(core.epoch, sid, 100)
    assert core.stall_delay(core.epoch, sid) == 0.0
    actions = core.on_stalled(core.epoch, sid)
    assert texts(actions) == [{"type": "cancel", "id": sid}]
    assert Abort(sid, 200, 5000, "stalled") in actions


def test_a_drain_at_or_above_the_minimum_rolls_the_window_forward() -> None:
    core, clock = setup(min_drain_bytes=1000)
    sid = body_stream(core)
    core.on_binary(sid, 4 + 5000)
    core.on_drained(core.epoch, sid, 1000)
    clock.now += LIMIT
    assert core.stall_delay(core.epoch, sid) == LIMIT
    assert core.on_stalled(core.epoch, sid) == []
    clock.now += LIMIT  # the next window drained nothing
    assert core.stall_delay(core.epoch, sid) == 0.0


def test_a_stream_with_nothing_waiting_is_not_ended_by_the_minimum() -> None:
    core, clock = setup(min_drain_bytes=1000)
    sid = body_stream(core)
    core.on_binary(sid, 4 + 50)
    core.on_drained(core.epoch, sid, 50)
    clock.now += LIMIT - 1
    assert core.on_stalled(core.epoch, sid) == []


def test_a_final_remainder_below_the_minimum_is_not_ended_once_drained() -> None:
    core, clock = setup(min_drain_bytes=1000)
    sid = body_stream(core)
    core.on_binary(sid, 4 + 300)
    core.on_drained(core.epoch, sid, 300)
    clock.now += LIMIT - 1
    assert core.on_stalled(core.epoch, sid) == []


def test_the_remainder_still_waiting_after_a_window_is_ended() -> None:
    core, clock = setup(min_drain_bytes=1000)
    sid = body_stream(core)
    core.on_binary(sid, 4 + 300)
    clock.now += LIMIT
    assert core.stall_delay(core.epoch, sid) == 0.0


def test_a_stream_past_the_lifetime_cap_is_ended_while_draining_fast() -> None:
    core, clock = setup(min_drain_bytes=10, stream_max_seconds=300)
    sid = body_stream(core)
    for _ in range(5):
        core.on_binary(sid, 4 + 100)
        clock.now += LIMIT - 1
        core.on_drained(core.epoch, sid, 100)
        assert core.on_stalled(core.epoch, sid) == []
        clock.now += 1
    assert core.stall_delay(core.epoch, sid) == 0.0
    actions = core.on_stalled(core.epoch, sid)
    assert texts(actions) == [{"type": "cancel", "id": sid}]
    assert Abort(sid, 200, 500, "lifetime") in actions
    assert core.stall_delay(core.epoch, sid) is None


def test_stall_delay_is_the_earliest_deadline() -> None:
    core, clock = setup(stream_max_seconds=100)
    sid = body_stream(core)
    core.on_binary(sid, 4 + 100)
    assert core.stall_delay(core.epoch, sid) == LIMIT
    clock.now += 50
    assert core.stall_delay(core.epoch, sid) == 10  # the stall window ends first
    core.on_drained(core.epoch, sid, 100)
    assert core.stall_delay(core.epoch, sid) == 10  # nothing waits: the idle deadline is next
    clock.now += 5
    core.on_binary(sid, 4 + 100)
    assert core.stall_delay(core.epoch, sid) == 45  # the lifetime ends before a new window


def test_an_app_gone_silent_with_nothing_waiting_is_ended_as_idle() -> None:
    core, clock = setup()
    sid = body_stream(core)
    core.on_binary(sid, 4 + 100)
    core.on_drained(core.epoch, sid, 100)
    clock.now += LIMIT - 1
    assert core.on_stalled(core.epoch, sid) == []
    clock.now += 1
    actions = core.on_stalled(core.epoch, sid)
    assert texts(actions) == [{"type": "cancel", "id": sid}]
    assert Abort(sid, 200, 100, "idle") in actions
    assert core.stall_delay(core.epoch, sid) is None


def test_an_app_that_keeps_sending_is_not_idle() -> None:
    core, clock = setup()
    sid = body_stream(core)
    for _ in range(10):
        core.on_binary(sid, 4 + 100)
        core.on_drained(core.epoch, sid, 100)
        clock.now += LIMIT - 1
        assert core.on_stalled(core.epoch, sid) == []


def test_a_bodyless_stream_the_app_never_ends_is_ended_as_idle() -> None:
    core, clock = setup()
    sid = open_get(core).id
    res(core, sid)
    clock.now += LIMIT
    actions = core.on_stalled(core.epoch, sid)
    assert texts(actions) == [{"type": "cancel", "id": sid}]
    assert Abort(sid, 200, 0, "idle") in actions


def test_a_listener_stall_is_reported_as_stalled_not_idle() -> None:
    core, clock = setup()
    sid = body_stream(core)
    core.on_binary(sid, 4 + 100)
    clock.now += LIMIT
    assert Abort(sid, 200, 100, "stalled") in core.on_stalled(core.epoch, sid)


def test_a_stream_before_res_is_left_to_the_head_timeout() -> None:
    core, clock = setup()
    sid = open_get(core).id
    clock.now += 10 * LIMIT
    assert core.stall_delay(core.epoch, sid) >= LIMIT
    assert core.on_stalled(core.epoch, sid) == []
    assert core.on_head_timeout(core.epoch, sid) != []


def test_the_clock_starts_when_bytes_first_wait_not_when_the_stream_opened() -> None:
    core, clock = setup()
    sid = body_stream(core)
    core.on_binary(sid, 4 + 10)
    core.on_drained(core.epoch, sid, 10)
    clock.now += 5 * LIMIT  # the app was idle, not the listener
    core.on_binary(sid, 4 + 10)
    assert core.stall_delay(core.epoch, sid) == LIMIT


def test_streams_stall_independently() -> None:
    core, clock = setup()
    a, b = body_stream(core), body_stream(core)
    core.on_binary(a, 4 + 10)
    core.on_binary(b, 4 + 10)
    clock.now += LIMIT - 1
    core.on_drained(core.epoch, b, 10)
    core.on_binary(b, 4 + 10)
    clock.now += 1
    assert core.stall_delay(core.epoch, a) == 0.0
    assert core.stall_delay(core.epoch, b) == LIMIT - 1
    assert core.on_binary(b, 4 + 10) == [Write(b, 10)]


def test_a_stale_epoch_or_unknown_stream_has_no_stall() -> None:
    core, _ = setup()
    sid = body_stream(core)
    assert core.stall_delay(core.epoch + 1, sid) is None
    assert core.stall_delay(core.epoch, sid + 1) is None
    assert core.on_stalled(core.epoch + 1, sid) == []


def test_dropping_a_pending_stops_its_watcher_but_not_the_watcher_that_drops_it() -> None:
    async def work() -> None:
        table = PendingTable()
        loop = asyncio.get_running_loop()
        item = table.add(1, 1, loop.create_future())
        item.watch = asyncio.ensure_future(asyncio.sleep(3600))
        watcher = item.watch
        table.drop(item)
        await asyncio.sleep(0)
        assert watcher.cancelled()

        own = table.add(1, 2, loop.create_future())

        async def drop_self() -> str:
            table.drop(own)
            await asyncio.sleep(0)
            return "finished"

        own.watch = asyncio.ensure_future(drop_self())
        assert await own.watch == "finished"

    asyncio.run(work())

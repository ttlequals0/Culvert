import json
from dataclasses import replace

import pytest
from rig import Rig, connect_headers, open_get, res, run

from app.config import DEFAULT_LIMITS, DEFAULT_RETENTION, Limits, Settings, settings_from_vars
from app.contract import PING_TEXT, PONG_TEXT, CloseCode, validate_frame
from app.core import failures
from app.core.relay_object import CloseAll, Fail, RelayCore

STALE_AFTER = DEFAULT_LIMITS.heartbeat_stale_after_s
INTERVAL = DEFAULT_LIMITS.heartbeat_interval_s


class Clock:
    def __init__(self) -> None:
        self.now = 1_000_000.0

    def __call__(self) -> float:
        return self.now


def core_with_clock() -> tuple[RelayCore, Clock]:
    clock = Clock()
    rig = Rig()
    return RelayCore(rig.store(), rig.db, rig.settings, clock, wall=clock), clock


def test_the_wire_words_are_ping_and_pong() -> None:
    assert (PING_TEXT, PONG_TEXT) == ("ping", "pong")


def test_ready_carries_the_heartbeat_interval() -> None:
    rig = Rig()

    async def work() -> None:
        result = await rig.core().connect(connect_headers(), "d")
        frame = json.loads(result.ready)
        assert frame["heartbeat"] == {"intervalSeconds": INTERVAL}
        assert validate_frame(frame) == []

    run(rig, work)


def test_ready_interval_follows_the_setting() -> None:
    limits = replace(DEFAULT_LIMITS, heartbeat_interval_s=2, heartbeat_stale_after_s=6)
    rig = Rig(Settings(limits=limits, retention=DEFAULT_RETENTION))

    async def work() -> None:
        result = await rig.core().connect(connect_headers(), "d")
        assert json.loads(result.ready)["heartbeat"] == {"intervalSeconds": 2}

    run(rig, work)


@pytest.mark.parametrize("beat", [{}, {"intervalSeconds": 0}, {"intervalSeconds": "20"}, 20])
def test_a_malformed_heartbeat_field_fails_validation(beat: object) -> None:
    frame = {
        "type": "ready",
        "protocol": 1,
        "contract": "0.3.0",
        "maxStreams": 8,
        "windowBytes": 1,
        "chunkBytes": 1,
        "idleExpiryDays": 1,
        "heartbeat": beat,
    }
    assert validate_frame(frame)


def test_a_ready_frame_without_heartbeat_is_valid() -> None:
    frame = {
        "type": "ready",
        "protocol": 1,
        "contract": "0.2.0",
        "maxStreams": 8,
        "windowBytes": 1,
        "chunkBytes": 1,
        "idleExpiryDays": 1,
    }
    assert validate_frame(frame) == []


def test_a_socket_that_never_pinged_is_never_stale() -> None:
    core, clock = core_with_clock()
    clock.now += 10 * STALE_AFTER
    assert core.heartbeat_stale(None) is False


def test_a_fresh_ping_is_not_stale_and_the_limit_itself_is_not_either() -> None:
    core, clock = core_with_clock()
    assert core.heartbeat_stale(clock.now - 1) is False
    assert core.heartbeat_stale(clock.now - STALE_AFTER) is False


def test_a_ping_older_than_the_limit_is_stale() -> None:
    core, clock = core_with_clock()
    assert core.heartbeat_stale(clock.now - STALE_AFTER - 0.5) is True


def test_a_stale_ping_with_a_recent_body_frame_is_not_stale() -> None:
    core, clock = core_with_clock()
    stream = open_get(core)
    res(core, stream.id)
    clock.now += 5
    core.on_binary(stream.id, 4 + 10)
    assert core.heartbeat_stale(clock.now - STALE_AFTER - 5) is False
    assert core._streams.get(stream.id) is not None


def test_a_stale_ping_and_no_frame_within_the_limit_is_stale() -> None:
    core, clock = core_with_clock()
    stream = open_get(core)
    res(core, stream.id)
    ping = clock.now
    clock.now += STALE_AFTER + 1
    assert core.heartbeat_stale(ping) is True


def test_a_never_pinged_socket_is_not_checked_whatever_frames_arrived() -> None:
    core, clock = core_with_clock()
    open_get(core)
    clock.now += 10 * STALE_AFTER
    assert core.heartbeat_stale(None) is False
    core.on_text("{}")
    clock.now += 10 * STALE_AFTER
    assert core.heartbeat_stale(None) is False


def test_a_stale_ping_with_a_stream_that_just_got_a_frame_is_not_stale() -> None:
    core, clock = core_with_clock()
    stream = open_get(core)
    res(core, stream.id)
    ping = clock.now
    clock.now += STALE_AFTER + 1
    core._frame_at = None  # as after a wake: only the stream's own frame time is known
    core._streams.get(stream.id).app_at = core._clock()  # type: ignore[union-attr]
    assert core.heartbeat_stale(ping) is False


def test_a_stale_socket_is_closed_and_the_listener_gets_the_offline_answer() -> None:
    core, _ = core_with_clock()
    waiting = open_get(core)
    actions = core.on_stale()
    assert Fail(waiting.id, failures.OFFLINE) in actions
    assert CloseAll(CloseCode.UNRESPONSIVE, "unresponsive") in actions
    assert core.open_stream("GET", "/x", "", {}.get, "", False) == failures.OFFLINE
    assert failures.OFFLINE.status == 503
    assert failures.OFFLINE.headers == {"x-culvert": "offline", "retry-after": "300"}


def test_a_stale_socket_leaves_no_streams_behind() -> None:
    core, _ = core_with_clock()
    open_get(core)
    open_get(core)
    core.on_stale()
    assert open_get(core).id == 1


def test_the_unresponsive_close_code_is_4005() -> None:
    assert CloseCode.UNRESPONSIVE == 4005


def test_stale_after_must_exceed_the_interval() -> None:
    with pytest.raises(ValueError, match="HEARTBEAT_STALE_AFTER_S"):
        Limits(heartbeat_interval_s=30, heartbeat_stale_after_s=30)


def test_the_heartbeat_vars_override_the_defaults() -> None:
    values = {"HEARTBEAT_INTERVAL_S": "5", "HEARTBEAT_STALE_AFTER_S": "15"}
    settings = settings_from_vars(values.get)
    assert (settings.limits.heartbeat_interval_s, settings.limits.heartbeat_stale_after_s) == (
        5,
        15,
    )

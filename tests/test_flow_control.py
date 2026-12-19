import json
import random
from dataclasses import replace

import pytest
from rig import Rig, open_get, res, texts

from app.config import DEFAULT_LIMITS, Limits, Settings
from app.core.relay_object import Abort, RelayCore, SendText, Write


def core_with(window: int, chunk: int, ack_every: int) -> RelayCore:
    limits = replace(
        DEFAULT_LIMITS, window_bytes=window, chunk_bytes=chunk, ack_every_bytes=ack_every
    )
    return Rig(Settings(limits=limits)).core()


def started(core: RelayCore) -> int:
    sid = open_get(core).id
    res(core, sid)
    return sid


def test_a_frame_that_fills_the_window_is_accepted() -> None:
    core = core_with(8, 4, 1)
    sid = started(core)
    assert core.on_binary(sid, 4 + 4) == [Write(sid, 4)]
    assert core.on_binary(sid, 4 + 4) == [Write(sid, 4)]


def test_a_frame_past_the_window_is_err_window_exceeded_and_aborts_the_response() -> None:
    core = core_with(8, 4, 1)
    sid = started(core)
    core.on_binary(sid, 8)
    core.on_binary(sid, 8)
    actions = core.on_binary(sid, 8)
    assert texts(actions) == [{"type": "err", "code": "window_exceeded", "id": sid}]
    assert Abort(sid, 200, 8, "window_exceeded") in actions
    assert not any(isinstance(a, Write) for a in actions)
    assert sid not in core._streams


def test_frames_in_flight_for_an_ended_id_are_dropped_without_err() -> None:
    core = core_with(8, 4, 1)
    sid = started(core)
    core.on_binary(sid, 8)
    core.on_binary(sid, 8)
    core.on_binary(sid, 8)
    assert core.on_binary(sid, 8) == []
    assert core.on_text(json.dumps({"type": "end", "id": sid})) == []


def test_window_exceeded_ends_one_stream_only() -> None:
    core = core_with(8, 4, 1)
    a, b = started(core), started(core)
    for _ in range(3):
        core.on_binary(a, 8)
    assert core.on_binary(b, 8) == [Write(b, 4)]


def test_an_ack_makes_room_again() -> None:
    core = core_with(8, 4, 1)
    sid = started(core)
    core.on_binary(sid, 8)
    core.on_binary(sid, 8)
    assert texts(core.on_drained(core.epoch, sid, 4)) == [{"type": "ack", "id": sid, "bytes": 4}]
    assert core.on_binary(sid, 8) == [Write(sid, 4)]


def test_the_window_counts_acks_the_relay_sent_not_bytes_drained() -> None:
    core = core_with(8, 4, 8)  # ack only at 8 drained bytes
    sid = started(core)
    core.on_binary(sid, 8)
    assert core.on_drained(core.epoch, sid, 4) == []  # 4 drained, no ack: 4 unacked
    assert core.on_binary(sid, 8) == [Write(sid, 4)]
    assert texts(core.on_binary(sid, 8))[0]["code"] == "window_exceeded"


def test_acks_when_the_app_could_be_out_of_window_even_below_the_interval() -> None:
    core = core_with(10, 4, 10)
    sid = started(core)
    core.on_binary(sid, 8)
    core.on_binary(sid, 8)  # 8 unacked: another 4-byte frame would pass the window
    assert texts(core.on_drained(core.epoch, sid, 4)) == [{"type": "ack", "id": sid, "bytes": 4}]


def test_no_early_ack_while_the_app_has_room() -> None:
    core = core_with(100, 4, 50)
    sid = started(core)
    core.on_binary(sid, 8)
    assert core.on_drained(core.epoch, sid, 4) == []


def test_nothing_is_acked_for_zero_bytes() -> None:
    core = core_with(8, 4, 1)
    sid = started(core)
    assert core.on_drained(core.epoch, sid, 0) == []


@pytest.mark.parametrize(
    ("window", "chunk", "ack_every"),
    [
        (8, 4, 8),
        (8, 4, 1),
        (10, 4, 10),
        (4194304, 262144, 1048576),
        (4194304, 262144, 4194304),
        (7, 7, 7),
    ],
)
def test_a_compliant_app_never_stalls_and_the_relay_never_holds_more_than_a_window(
    window: int, chunk: int, ack_every: int
) -> None:
    rng = random.Random(window * 31 + chunk)
    core = core_with(window, chunk, ack_every)
    sid = started(core)
    total = window * 5 + 3
    sent = acked_seen = drained = 0
    pending_acks: list[int] = []
    undrained_peak = 0
    for _ in range(100_000):
        while pending_acks and rng.random() < 0.7:
            acked_seen += pending_acks.pop(0)
        size = min(rng.randint(1, chunk), total - sent)
        if size and sent - acked_seen + size <= window and rng.random() < 0.6:
            assert core.on_binary(sid, 4 + size) == [Write(sid, size)]
            sent += size
        undrained_peak = max(undrained_peak, sent - drained)
        if drained < sent and rng.random() < 0.5:
            step = rng.randint(1, sent - drained)
            drained += step
            for action in core.on_drained(core.epoch, sid, step):
                assert isinstance(action, SendText)
                pending_acks.append(json.loads(action.text)["bytes"])
        if drained == total and not pending_acks:
            break
    assert drained == total, "the app stalled with bytes still to send"
    assert undrained_peak <= window


def test_settings_reject_an_ack_interval_or_chunk_over_the_window() -> None:
    with pytest.raises(ValueError, match="ACK_EVERY_BYTES"):
        Limits(window_bytes=8, chunk_bytes=4, ack_every_bytes=9)
    with pytest.raises(ValueError, match="CHUNK_BYTES"):
        Limits(window_bytes=8, chunk_bytes=9, ack_every_bytes=1)
    assert Limits(window_bytes=8, chunk_bytes=8, ack_every_bytes=8).window_bytes == 8

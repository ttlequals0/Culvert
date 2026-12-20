"""Every error code in both directions, every malformed frame, and every listener answer."""

import json
import re
from pathlib import Path

import pytest
from rig import Rig, open_get, res, texts

from app.contract import CloseCode, ErrorCode
from app.core import failures
from app.core.relay_object import Abort, CloseCurrent, Fail, RelayCore, Write

ROOT = Path(__file__).resolve().parent.parent
CHUNK = 262144


def frame(**fields: object) -> str:
    return json.dumps(fields)


def bad_frame_close(actions: list[object]) -> bool:
    return texts(actions) == [{"type": "err", "code": "bad_frame"}] and actions[-1] == CloseCurrent(
        CloseCode.PROTOCOL_ERROR, "protocol error"
    )


def headed(core: RelayCore) -> int:
    sid = open_get(core).id
    res(core, sid)
    return sid


def trigger_bad_frame(core: RelayCore) -> list[object]:
    return list(core.on_text("not json"))


def trigger_unknown_id(core: RelayCore) -> list[object]:
    return list(core.on_text(frame(type="end", id=99)))


def trigger_window_exceeded(core: RelayCore) -> list[object]:
    sid = headed(core)
    limits = core.settings.limits
    for _ in range(limits.window_bytes // limits.chunk_bytes + 1):
        if actions := core.on_binary(sid, 4 + limits.chunk_bytes):
            if texts(actions):
                return list(actions)
    return []


def trigger_timeout(core: RelayCore) -> list[object]:
    return list(core.on_head_timeout(core.epoch, open_get(core).id))


def trigger_internal(core: RelayCore) -> list[object]:
    return list(core.on_internal_error(core.epoch, headed(core)))


def trigger_rotate_failed(core: RelayCore) -> list[object]:
    return list(core.on_text(frame(type="rotate", secret="short")))


# What the relay sends, with whether the err carries an id.
RELAY_SENDS = {
    ErrorCode.BAD_FRAME: (trigger_bad_frame, False),
    ErrorCode.UNKNOWN_ID: (trigger_unknown_id, True),
    ErrorCode.WINDOW_EXCEEDED: (trigger_window_exceeded, True),
    ErrorCode.TIMEOUT: (trigger_timeout, True),
    ErrorCode.INTERNAL: (trigger_internal, True),
    ErrorCode.ROTATE_FAILED: (trigger_rotate_failed, False),
}
# What the app sends. The relay treats every code the same way.
APP_SENDS = (ErrorCode.TOO_MANY_STREAMS, ErrorCode.ORIGIN_ERROR, ErrorCode.INTERNAL)


@pytest.mark.parametrize("code", list(RELAY_SENDS))
def test_the_relay_sends_each_of_its_error_codes(code: ErrorCode) -> None:
    trigger, with_id = RELAY_SENDS[code]
    sent = [t for t in texts(trigger(Rig().core())) if t["type"] == "err"]
    assert [t["code"] for t in sent] == [code.value]
    assert ("id" in sent[0]) is with_id


@pytest.mark.parametrize("code", [c.value for c in APP_SENDS] + ["a_code_from_a_newer_minor"])
def test_an_app_err_with_an_id_ends_that_stream_whatever_the_code(code: str) -> None:
    core = Rig().core()
    before, after = open_get(core).id, headed(core)
    core.on_binary(after, 4 + 6)
    assert core.on_text(frame(type="err", code=code, id=before)) == [
        Fail(before, failures.ORIGIN_ERROR)
    ]
    logged = code if code in {c.value for c in ErrorCode} else "app_error"
    assert core.on_text(frame(type="err", code=code, id=after)) == [Abort(after, 200, 6, logged)]
    assert len(core._streams) == 0


@pytest.mark.parametrize("code", [c.value for c in ErrorCode])
def test_an_app_err_without_an_id_or_for_an_unknown_id_is_ignored(code: str) -> None:
    core = Rig().core()
    sid = headed(core)
    assert core.on_text(frame(type="err", code=code)) == []
    assert core.on_text(frame(type="err", code=code, id=sid + 50)) == []
    assert sid in core._streams


def test_every_error_code_is_covered_in_at_least_one_direction() -> None:
    assert set(RELAY_SENDS) | set(APP_SENDS) | {ErrorCode.ORIGIN_ERROR} == set(ErrorCode)


BAD_TEXT = [
    "",
    "not json",
    "{",
    "[]",
    "7",
    '"res"',
    "null",
    "{}",
    '{"type":7}',
    '{"type":null}',
    '{"type":"res"}',
    '{"type":"res","id":1}',
    '{"type":"res","id":"1","status":200,"headers":{}}',
    '{"type":"res","id":1,"status":"200","headers":{}}',
    '{"type":"res","id":1,"status":200,"headers":[]}',
    '{"type":"res","id":0,"status":200,"headers":{}}',
    '{"type":"res","id":4294967296,"status":200,"headers":{}}',
    '{"type":"res","id":true,"status":200,"headers":{}}',
    '{"type":"end"}',
    '{"type":"end","id":-1}',
    '{"type":"end","id":1.5}',
    '{"type":"err"}',
    '{"type":"err","code":7}',
    '{"type":"err","code":"internal","id":"x"}',
    '{"type":"ack","id":1}',
    '{"type":"cancel","id":null}',
]


@pytest.mark.parametrize("text", BAD_TEXT)
def test_a_malformed_text_frame_is_bad_frame_then_close_4003(text: str) -> None:
    core = Rig().core()
    headed(core)
    assert bad_frame_close(list(core.on_text(text)))


@pytest.mark.parametrize("size", [0, 1, 3, 4, CHUNK + 5])
def test_a_binary_frame_under_five_bytes_or_over_the_chunk_is_bad_frame_then_close_4003(
    size: int,
) -> None:
    core = Rig().core()
    sid = headed(core)
    assert bad_frame_close(list(core.on_binary(sid, size)))


def test_a_binary_frame_of_five_bytes_and_of_a_full_chunk_is_valid() -> None:
    core = Rig().core()
    sid = headed(core)
    assert core.on_binary(sid, 5) == [Write(sid, 1)]
    assert core.on_binary(sid, 4 + CHUNK) == [Write(sid, CHUNK)]


@pytest.mark.parametrize("stream_id", [0, 4294967296])
def test_a_binary_frame_with_an_id_outside_the_range_is_bad_frame(stream_id: int) -> None:
    assert bad_frame_close(list(Rig().core().on_binary(stream_id, 8)))


def test_frames_for_an_id_that_is_not_open_get_unknown_id_and_keep_the_socket() -> None:
    core = Rig().core()
    headed(core)
    expected = [{"type": "err", "code": "unknown_id", "id": 9}]
    for actions in (
        core.on_binary(9, 8),
        core.on_text(frame(type="res", id=9, status=200, headers={})),
        core.on_text(frame(type="end", id=9)),
    ):
        assert texts(actions) == expected
        assert not any(isinstance(a, CloseCurrent) for a in actions)


def test_frames_for_a_cancelled_id_are_dropped_without_an_err() -> None:
    core = Rig().core()
    sid = headed(core)
    core.on_listener_gone(core.epoch, sid)
    assert core.on_binary(sid, 8) == []
    assert core.on_text(frame(type="end", id=sid)) == []
    assert core.on_text(frame(type="res", id=sid, status=200, headers={})) == []


def test_unknown_frame_types_and_unknown_fields_are_ignored() -> None:
    core = Rig().core()
    sid = open_get(core).id
    assert core.on_text(frame(type="future", id=sid, extra=1)) == []
    assert core.on_text(frame(type="RES", id=sid)) == []  # types are case-sensitive
    head = core.on_text(
        frame(type="res", id=sid, status=200, headers={"content-type": "x"}, future=[1, 2])
    )
    assert head[0].status == 200  # type: ignore[attr-defined]
    assert core.on_text(frame(type="end", id=sid, future="x")) != []
    assert len(core._streams) == 0


def test_relay_only_frames_from_the_app_are_ignored() -> None:
    core = Rig().core()
    sid = headed(core)
    for text in (
        frame(
            type="ready",
            protocol=1,
            contract="0.1.0",
            maxStreams=1,
            windowBytes=1,
            chunkBytes=1,
            idleExpiryDays=1,
        ),
        frame(type="req", id=sid, method="GET", path="/", query="", headers={}, clientIp="x"),
        frame(type="ack", id=sid, bytes=1),
        frame(type="cancel", id=sid),
        frame(type="rotated"),
    ):
        assert core.on_text(text) == []
    assert sid in core._streams


ANSWERS = ROOT / "contract" / "protocol.md"
# Each row of the "Listener responses" table, with the fixture and the test that cover it.
SMOKE_FILES = ("smoke_worker", "smoke_operations")
LISTENER_ROWS = {
    "Token never registered": ("listener_unknown_token", "check_worker_answers"),
    "Token tombstoned": ("listener_expired", "check_offline_and_tombstone"),
    "Registered, socket down": ("listener_offline", "check_offline_and_tombstone"),
    "Banned, over a limit": ("listener_limited", "check_over_limit"),
    "The token lookup in the database failed": ("listener_unavailable", "check_database_failure"),
    "No `res` within 30 seconds": ("listener_timeout", "check_relay"),
    "App sent `err` before `res`": ("origin_error", "check_relay"),
    "Method other than GET or HEAD": ("listener_method", "check_worker_answers"),
    "Origin 503": ("get_origin_503", "check_relay"),
}


def listener_table_rows() -> list[str]:
    text = ANSWERS.read_text()
    section = text.split("## Listener responses", 1)[1].split("\n## ", 1)[0]
    return [
        line.split("|")[1].strip()
        for line in section.splitlines()
        if line.startswith("| ") and "---" not in line
    ][1:]


def test_every_listener_answer_row_has_a_fixture_and_a_smoke_check() -> None:
    rows = listener_table_rows()
    assert len(rows) == len(LISTENER_ROWS)
    smoke = "".join((ROOT / "scripts" / f"{name}.py").read_text() for name in SMOKE_FILES)
    for row in rows:
        key = next(k for k in LISTENER_ROWS if row.startswith(k))
        fixture, check = LISTENER_ROWS[key]
        assert (ROOT / "contract" / "fixtures" / f"{fixture}.json").exists(), row
        assert re.search(rf"^async def {check}\(", smoke, re.MULTILINE), row

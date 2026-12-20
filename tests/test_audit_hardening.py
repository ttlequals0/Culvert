"""Hardening from the security audit: bounded input, wasted-frame budget, no-store, https only."""

import ast
import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
import yaml
from ops import NOON, TOKEN_HASH, Ops, run
from rig import OTHER, SECRET, Rig
from rig import run as rig_run
from test_notifications import HOOK, Recorder
from test_rotation import FlakyDatabase

import deploy_rollback as rb
from app.api.listener import insecure_redirect
from app.config import DEFAULT_LIMITS, Secrets, Settings, settings_from_vars
from app.contract import CloseCode, validate_frame
from app.core import bans, failures, frames, instances
from app.core.bans import BanKind
from app.core.connect import parse_connect
from app.core.database import Params, Row, SqliteDatabase
from app.core.identity import sha256_hex
from app.core.instances import Instance
from app.core.relay_object import CloseCurrent, RelayCore
from app.services import admin, notifications
from app.services.admin import AdminContext

ROOT = Path(__file__).resolve().parent.parent
TODAY = "2026-12-19"
LIMITS = DEFAULT_LIMITS


def core_with(**limits: int) -> tuple[Rig, RelayCore]:
    rig = Rig(Settings(limits=replace(DEFAULT_LIMITS, **limits)))
    return rig, rig.core()


async def connected(core: RelayCore) -> int:
    from rig import connect_headers

    result = await core.connect(connect_headers(), TODAY)
    assert result.refused is None
    return core.epoch


def closes(actions: list[Any]) -> bool:
    return any(isinstance(a, CloseCurrent) and a.code == CloseCode.PROTOCOL_ERROR for a in actions)


def text(**frame: Any) -> str:
    return json.dumps(frame)


# 1. protocol header bound


def test_a_huge_protocol_value_is_a_plain_400() -> None:
    headers = {
        "x-culvert-protocol": "9" * 5000,
        "x-culvert-token": "a1" * 32,
        "x-culvert-secret": "b2" * 32,
        "user-agent": "MinusPod/0.0.0",
    }
    assert parse_connect(headers) == failures.BAD_REQUEST
    assert parse_connect({**headers, "x-culvert-protocol": "00001"}) == failures.BAD_REQUEST
    assert parse_connect({**headers, "x-culvert-protocol": "2"}) == failures.UNSUPPORTED_PROTOCOL


# 3. text frame size


def test_a_text_frame_over_the_limit_is_rejected_before_it_is_parsed() -> None:
    big = '{"type":"future","pad":"' + "x" * LIMITS.text_frame_bytes + '"}'
    with pytest.raises(frames.FrameError):
        frames.decode_text(big)
    multibyte = '{"type":"future","pad":"' + "é" * (LIMITS.text_frame_bytes // 2) + '"}'
    with pytest.raises(frames.FrameError):
        frames.decode_text(multibyte)
    assert frames.decode_text('{"type":"future"}')["type"] == "future"


def test_an_oversized_text_frame_answers_bad_frame_and_closes() -> None:
    rig, core = core_with(text_frame_bytes=100)

    async def work() -> None:
        epoch = await connected(core)
        actions = core.on_text(text(type="future", pad="x" * 200), epoch)
        assert closes(actions)
        assert json.loads(actions[0].text) == {"type": "err", "code": "bad_frame"}

    rig_run(rig, work)


# 4. wasted-frame budget


def test_a_socket_of_ignored_frames_is_closed_past_the_budget() -> None:
    rig, core = core_with(wasted_frames_per_hour=3)

    async def work() -> None:
        epoch = await connected(core)
        for _ in range(3):
            assert core.on_text(text(type="future"), epoch) == []
        assert closes(core.on_text(text(type="future"), epoch))

    rig_run(rig, work)


@pytest.mark.parametrize(
    "frame",
    [
        text(type="cancel", id=1),  # validated but ignored
        text(type="end", id=99),  # unknown stream, answered with err
        text(type="err", code="x", id=99),  # app err for no stream
        text(type="rotate", secret="nothex"),  # answered with err
    ],
)
def test_each_kind_of_wasted_frame_counts(frame: str) -> None:
    rig, core = core_with(wasted_frames_per_hour=2)

    async def work() -> None:
        epoch = await connected(core)
        assert not closes(core.on_text(frame, epoch))
        assert not closes(core.on_text(frame, epoch))
        assert closes(core.on_text(frame, epoch))

    rig_run(rig, work)


def test_an_unknown_binary_stream_counts() -> None:
    rig, core = core_with(wasted_frames_per_hour=1)

    async def work() -> None:
        epoch = await connected(core)
        assert not closes(core.on_binary(77, 10, epoch))
        assert closes(core.on_binary(77, 10, epoch))

    rig_run(rig, work)


def test_useful_frames_never_count_and_a_new_connect_resets_the_count() -> None:
    from rig import open_get, res

    rig, core = core_with(wasted_frames_per_hour=1)

    async def work() -> None:
        epoch = await connected(core)
        for _ in range(5):
            sid = open_get(core).id
            res(core, sid)
            core.on_binary(sid, 8, epoch)
            core.on_text(text(type="end", id=sid), epoch)
        assert not closes(core.on_text(text(type="future"), epoch))
        epoch = await connected(core)  # a new socket starts at zero
        assert not closes(core.on_text(text(type="future"), epoch))

    rig_run(rig, work)


# 5. rotate


def test_rotating_to_the_stored_secret_writes_nothing() -> None:
    rig = Rig()
    rig.db = FlakyDatabase()
    core = rig.core()

    async def work() -> None:
        epoch = await connected(core)
        done = await core.complete(core.on_text(text(type="rotate", secret=SECRET), epoch), epoch)
        assert [json.loads(a.text) for a in done] == [{"type": "rotated"}]
        row = await instances.lookup(rig.db, sha256_hex("a1" * 32))
        assert row is not None and row.secret_hash == sha256_hex(SECRET)
        assert rig.db.secret_writes == 0

    rig_run(rig, work)


def test_rotations_are_capped_per_socket() -> None:
    rig, core = core_with(rotations_per_socket=2, wasted_frames_per_hour=1)
    secrets = ["9a" * 32, "9b" * 32, "9c" * 32]

    async def work() -> None:
        epoch = await connected(core)
        answers = []
        for secret in secrets:
            done = await core.complete(
                core.on_text(text(type="rotate", secret=secret), epoch), epoch
            )
            answers.append([json.loads(a.text)["type"] for a in done if hasattr(a, "text")])
        assert answers[:2] == [["rotated"], ["rotated"]]
        assert answers[2] == ["err"]
        assert OTHER not in answers
        done = await core.complete(
            core.on_text(text(type="rotate", secret=secrets[0]), epoch), epoch
        )
        assert closes(done)  # the refused rotations count as wasted frames

    rig_run(rig, work)


# 6, 7. relay answers


def test_every_relay_answer_is_no_store() -> None:
    answers = [v for v in vars(failures).values() if isinstance(v, failures.Answer)]
    assert len(answers) >= 10
    for answer in answers:
        assert failures.answer_headers(answer)["cache-control"] == "no-store"
    assert failures.answer_headers(failures.OFFLINE)["x-culvert"] == "offline"


def test_a_relayed_response_keeps_its_own_cache_control() -> None:
    kept = failures.listener_headers({"cache-control": "max-age=60"})
    assert kept["cache-control"] == "max-age=60"


URL = "http://culvert.example.com/r/abc/def?key=1"


def test_plain_http_is_redirected_in_production_only() -> None:
    answer = insecure_redirect(URL, Settings(environment="production"))
    assert answer is not None and answer.status == 308
    assert answer.headers["location"] == "https://culvert.example.com/r/abc/def?key=1"
    assert failures.answer_headers(answer)["cache-control"] == "no-store"
    assert (
        insecure_redirect(URL.replace("http", "https", 1), Settings(environment="production"))
        is None
    )
    assert insecure_redirect(URL, Settings(environment="development")) is None
    assert insecure_redirect(URL, Settings(environment="smoke")) is None
    assert insecure_redirect(URL, Settings()) is None


def test_the_http_opt_out_is_a_var_that_defaults_to_enforcing() -> None:
    values = {"ENVIRONMENT": "production"}
    assert not settings_from_vars(values.get).allow_http
    on = settings_from_vars({**values, "ALLOW_HTTP": "true"}.get)
    assert insecure_redirect(URL, on) is None
    assert "ALLOW_HTTP" not in (ROOT / "wrangler.toml").read_text()


def test_the_limit_vars_are_declared_in_wrangler_toml() -> None:
    import tomllib

    declared = tomllib.loads((ROOT / "wrangler.toml").read_text())["vars"]
    assert declared["TEXT_FRAME_BYTES"] == LIMITS.text_frame_bytes
    assert declared["WASTED_FRAMES_PER_HOUR"] == LIMITS.wasted_frames_per_hour
    assert declared["ROTATIONS_PER_SOCKET"] == LIMITS.rotations_per_socket


# 2. handlers are wrapped


def method(cls_name: str, name: str) -> ast.AsyncFunctionDef:
    tree = ast.parse((ROOT / "backend" / "entry.py").read_text())
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == cls_name:
            for item in node.body:
                if isinstance(item, ast.AsyncFunctionDef) and item.name == name:
                    return item
    raise AssertionError(f"{cls_name}.{name} not found")


@pytest.mark.parametrize(
    ("cls", "name"),
    [
        ("Default", "fetch"),
        ("Relay", "fetch"),
        ("Relay", "alarm"),
        ("Relay", "webSocketMessage"),
        ("Relay", "webSocketClose"),
        ("Default", "scheduled"),
    ],
)
def test_every_runtime_handler_catches_and_logs_by_class_name(cls: str, name: str) -> None:
    body = method(cls, name).body
    tries = [n for n in body if isinstance(n, ast.Try)]
    assert tries, f"{cls}.{name} has no try block at its top level"
    source = ast.unparse(tries[0])
    assert "except Exception as exc" in source and "log_event" in source
    assert "type(exc).__name__" in source


def test_a_listen_failure_after_open_stream_releases_the_stream_and_reraises() -> None:
    body = method("Relay", "listen").body
    opened = next(
        i
        for i, n in enumerate(body)
        if "open_stream" in ast.unparse(n) and not isinstance(n, ast.Try)
    )
    tries = [n for n in body[opened + 1 :] if isinstance(n, ast.Try)]
    assert tries, "the code after open_stream is not inside a try"
    guarded = ast.unparse(tries[-1])
    assert "self.pending.add" in guarded and "await self.arm()" in guarded
    handler = ast.unparse(tries[-1].handlers[0])
    assert "release_failed" in handler and "raise" in handler


def test_an_accept_failure_after_accept_web_socket_closes_the_socket_and_reraises() -> None:
    body = method("Relay", "accept").body
    accepted = next(i for i, n in enumerate(body) if "acceptWebSocket" in ast.unparse(n))
    tries = [n for n in body[accepted + 1 :] if isinstance(n, ast.Try)]
    assert tries, "the code after acceptWebSocket is not inside a try"
    guarded = ast.unparse(tries[-1])
    assert "server.send" in guarded and "await self.arm()" in guarded
    handler = tries[-1].handlers[0]
    assert "server.close(1011" in ast.unparse(handler)
    assert isinstance(handler.body[-1], ast.Raise)


def test_release_failed_ends_the_stream_and_swallows_cleanup_errors() -> None:
    node = method("Relay", "release_failed")
    source = ast.unparse(node)
    assert "self.gone(item)" in source and "on_listener_gone" in source
    assert "except Exception as exc" in source and "type(exc).__name__" in source
    assert not any(isinstance(n, ast.Raise) for n in ast.walk(node))


def test_webSocketError_goes_through_the_guarded_close() -> None:
    assert "webSocketClose" in ast.unparse(method("Relay", "webSocketError"))


def test_the_arm_records_the_alarm_only_after_set_alarm() -> None:
    source = ast.unparse(method("Relay", "arm"))
    assert source.index("setAlarm") < source.index("alarm_armed")


def test_a_failed_set_alarm_is_retried_by_the_next_arm() -> None:
    ops = Ops()

    async def work() -> None:
        core = ops.core()
        await ops.connect(core)
        due = core.alarm_to_set()
        assert due is not None
        assert core.alarm_to_set() == due  # not armed yet, so the same time is offered again
        core.alarm_armed(due)
        assert core.alarm_to_set() is None

    run(ops, work)


# 8. connect checks the headers before D1


def test_the_connect_handler_checks_the_headers_before_the_kill_switch_read() -> None:
    source = ast.unparse(method("Default", "connect"))
    assert source.index("parse_connect") < source.index("connect_refusal")


# 9a, 9b. latent defects


class RacingDatabase(SqliteDatabase):
    """The first insert of a registration finds a row that another writer just added."""

    def __init__(self, rival: Instance) -> None:
        super().__init__()
        self.rival = rival

    async def fetch_one(self, sql: str, params: Params = ()) -> Row | None:
        if sql.startswith("INSERT INTO instances") and self.rival is not None:
            rival, self.rival = self.rival, None  # type: ignore[assignment]
            await instances.write_row(self, rival)
        return await super().fetch_one(sql, params)


def rival_row(**changes: Any) -> Instance:
    return Instance(TOKEN_HASH, sha256_hex(OTHER), TODAY, TODAY, **changes)


def test_a_row_that_appeared_with_another_secret_refuses_the_connect() -> None:
    ops = Ops()
    ops.db = RacingDatabase(rival_row())

    async def work() -> None:
        core = ops.core()
        result = await ops.connect(core)
        assert result.refused == failures.SECRET_REJECTED
        assert ops.core()._store.get("secret_hash") is None

    run(ops, work)


def test_a_row_that_appeared_tombstoned_refuses_the_connect() -> None:
    ops = Ops()
    ops.db = RacingDatabase(rival_row(tombstone=True, tombstoned_day=TODAY))

    async def work() -> None:
        result = await ops.connect(ops.core())
        assert result.refused == failures.EXPIRED
        assert ops.core()._store.get("secret_hash") is None

    run(ops, work)


def test_a_row_that_appeared_with_the_same_secret_is_adopted() -> None:
    ops = Ops()
    ops.db = RacingDatabase(Instance(TOKEN_HASH, sha256_hex(SECRET), TODAY, TODAY))

    async def work() -> None:
        assert (await ops.connect(ops.core())).refused is None

    run(ops, work)


def test_write_row_never_clears_a_tombstone() -> None:
    ops = Ops()

    async def work() -> None:
        await instances.write_row(ops.db, rival_row(tombstone=True, tombstoned_day=TODAY))
        await instances.write_row(ops.db, Instance(TOKEN_HASH, sha256_hex(SECRET), TODAY, TODAY))
        row = await instances.lookup(ops.db, TOKEN_HASH)
        assert row is not None and row.tombstone and row.tombstoned_day == TODAY
        assert row.secret_hash == sha256_hex(OTHER)

    run(ops, work)


def test_write_row_still_updates_a_live_row() -> None:
    ops = Ops()

    async def work() -> None:
        await instances.write_row(ops.db, rival_row())
        await instances.write_row(ops.db, Instance(TOKEN_HASH, sha256_hex(SECRET), TODAY, TODAY))
        row = await instances.lookup(ops.db, TOKEN_HASH)
        assert row is not None and row.secret_hash == sha256_hex(SECRET)

    run(ops, work)


# 10. webhook redirect


def test_a_redirect_is_a_failed_delivery_and_is_not_retried() -> None:
    sender = Recorder(status=307)
    done = run_async(notifications.deliver(sender, HOOK, "daily_cap", {}, NOON))
    assert done is False and sender.attempts == 1


def test_the_webhook_sender_does_not_follow_redirects() -> None:
    source = (ROOT / "backend" / "entry.py").read_text()
    assert 'redirect="manual"' in source and "AbortSignal.timeout" in source


def run_async(coro: Any) -> Any:
    import asyncio

    return asyncio.run(coro)


# 11. unban keeps a network ban


def test_lifting_a_token_ban_keeps_the_flag_while_a_network_ban_covers_the_instance() -> None:
    ops = Ops()

    async def work() -> None:
        await ops.connect(ops.core())
        await ops.db.execute("UPDATE instances SET last_ip_hash = ?", ["ab" * 32])
        await bans.add(ops.db, BanKind.IP, "ab" * 32, "abuse", TODAY)
        await bans.add(ops.db, BanKind.TOKEN, TOKEN_HASH, "abuse", TODAY)

        async def signal(_: str) -> bool:
            return True

        ctx = AdminContext(ops.db, ops.settings, Secrets(), signal, NOON)
        assert await admin.unban(ctx, BanKind.TOKEN, TOKEN_HASH) is not None
        row = await instances.lookup(ops.db, TOKEN_HASH)
        assert row is not None and row.banned
        assert await admin.unban(ctx, BanKind.IP, "ab" * 32) is not None
        await bans.add(ops.db, BanKind.TOKEN, TOKEN_HASH, "abuse", TODAY)
        assert await admin.unban(ctx, BanKind.TOKEN, TOKEN_HASH) is not None
        row = await instances.lookup(ops.db, TOKEN_HASH)
        assert row is not None and not row.banned

    run(ops, work)


# 12. GITHUB_OUTPUT


@pytest.mark.parametrize("value", ["1.0\nversion_id=evil", "1.0\r", "a\nb"])
def test_a_line_break_in_an_output_value_is_refused(value: str, tmp_path: Path) -> None:
    out = tmp_path / "out"
    with pytest.raises(SystemExit):
        rb.write_outputs(str(out), {"version_id": "x", "app_version": value})
    assert not out.exists() or out.read_text() == ""


def test_a_plain_output_value_is_written(tmp_path: Path) -> None:
    out = tmp_path / "out"
    rb.write_outputs(str(out), {"version_id": "x", "app_version": "1.2.3"})
    assert out.read_text() == "version_id=x\napp_version=1.2.3\n"


# 13. deploy environment


def test_the_deploy_job_runs_in_the_production_environment() -> None:
    doc = yaml.safe_load((ROOT / ".github" / "workflows" / "main.yml").read_text())
    assert doc["jobs"]["deploy"]["environment"] == "production"


# 14. query with a question mark


def test_a_query_with_a_question_mark_passes_the_relays_own_frame_check() -> None:
    frame = json.loads(frames.req(1, "GET", "/a", "a=1?b", {}, "203.0.113.7"))
    assert validate_frame(frame) == []
    bad = json.loads(frames.req(1, "GET", "/a", "?a=1", {}, "203.0.113.7"))
    assert validate_frame(bad) != []


def test_the_waste_budget_is_per_hour_not_per_socket_lifetime() -> None:
    from rig import connect_headers

    now = [1000.0]
    rig = Rig(Settings(limits=replace(DEFAULT_LIMITS, wasted_frames_per_hour=200)))
    core = rig.core(clock=lambda: now[0])

    async def work() -> None:
        epoch = await connected(core)
        for _ in range(200):  # 200 spread over more than an hour
            now[0] += 20
            assert not closes(core.on_text(text(type="future"), epoch))
        assert now[0] - 1000.0 > 3600
        now[0] += 3601
        for _ in range(200):  # a fresh hour, 200 more
            now[0] += 1
            assert not closes(core.on_text(text(type="future"), epoch))
        assert closes(core.on_text(text(type="future"), epoch))  # the 201st inside the hour
        assert (await core.connect(connect_headers(), TODAY)).refused is None

    rig_run(rig, work)

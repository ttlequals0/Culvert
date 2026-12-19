import json
from typing import Any

from rig import OTHER, SECRET, TOKEN, Rig, connect_headers, run, texts

from app.contract import CloseCode
from app.core import failures
from app.core.database import Params, SqliteDatabase
from app.core.identity import sha256_hex
from app.core.instances import lookup
from app.core.relay_object import CloseCurrent, Rotate, SendText

NEW = "9a" * 32
TODAY = "2026-12-19"


class FlakyDatabase(SqliteDatabase):
    """A database that fails the writes of a secret hash on demand."""

    def __init__(self, fail_on: tuple[int, ...] = ()) -> None:
        super().__init__()
        self.fail_on = fail_on
        self.secret_writes = 0

    async def execute(self, sql: str, params: Params = ()) -> None:
        if "SET secret_hash" in sql:
            self.secret_writes += 1
            if self.secret_writes in self.fail_on:
                raise RuntimeError("D1 write failed")
        await super().execute(sql, params)


class FlakyStore:
    """A key-value store whose write of the secret hash fails on demand."""

    def __init__(self, inner: Any, fail: bool) -> None:
        self._inner = inner
        self.fail = fail

    def get(self, key: str) -> str | None:
        return self._inner.get(key)  # type: ignore[no-any-return]

    def put(self, key: str, value: str) -> None:
        if self.fail and key == "secret_hash":
            raise RuntimeError("storage write failed")
        self._inner.put(key, value)


async def rotate(core: Any, secret: str) -> list[Any]:
    frame = json.dumps({"type": "rotate", "secret": secret})
    return await core.complete(core.on_text(frame, core.epoch), core.epoch)  # type: ignore[no-any-return]


async def stored_hashes(rig: Rig) -> tuple[str | None, str | None]:
    row = await lookup(rig.db, sha256_hex(TOKEN))
    return rig.store().get("secret_hash"), None if row is None else row.secret_hash


async def accepts(rig: Rig, secret: str) -> bool:
    result = await rig.core().connect(connect_headers(secret), TODAY)
    return result.refused is None


def test_rotation_stores_the_new_hash_in_both_places_and_answers_rotated() -> None:
    rig = Rig()

    async def work() -> None:
        core = rig.core()
        await core.connect(connect_headers(), TODAY)
        assert texts(await rotate(core, NEW)) == [{"type": "rotated"}]
        assert await stored_hashes(rig) == (sha256_hex(NEW), sha256_hex(NEW))
        assert not await accepts(rig, SECRET)
        assert await accepts(rig, NEW)

    run(rig, work)


def test_rotation_never_changes_the_token_hash() -> None:
    rig = Rig()

    async def work() -> None:
        core = rig.core()
        await core.connect(connect_headers(), TODAY)
        await rotate(core, NEW)
        row = await lookup(rig.db, sha256_hex(TOKEN))
        assert row is not None and row.token_hash == sha256_hex(TOKEN)
        assert rig.store().get("token_hash") == sha256_hex(TOKEN)
        again = await rotate(core, OTHER)  # a second rotation on the same socket
        assert texts(again) == [{"type": "rotated"}]
        assert not await accepts(rig, NEW) and await accepts(rig, OTHER)

    run(rig, work)


def test_rotation_works_on_a_fresh_object_after_a_wake() -> None:
    rig = Rig()

    async def work() -> None:
        core = rig.core()
        result = await core.connect(connect_headers(), TODAY)
        woken = rig.core()
        woken.restore(1)
        assert woken.epoch == result.epoch
        assert texts(await rotate(woken, NEW)) == [{"type": "rotated"}]
        assert await stored_hashes(rig) == (sha256_hex(NEW), sha256_hex(NEW))

    run(rig, work)


def test_a_failed_d1_write_keeps_the_old_secret_everywhere() -> None:
    rig = Rig()
    rig.db = FlakyDatabase(fail_on=(1,))

    async def work() -> None:
        core = rig.core()
        await core.connect(connect_headers(), TODAY)
        actions = await rotate(core, NEW)
        assert texts(actions) == [{"type": "err", "code": "rotate_failed"}]
        assert not any(isinstance(a, CloseCurrent) for a in actions)
        assert await stored_hashes(rig) == (sha256_hex(SECRET), sha256_hex(SECRET))
        assert await accepts(rig, SECRET) and not await accepts(rig, NEW)
        assert texts(await rotate(core, NEW)) == [{"type": "rotated"}]  # the socket still works

    run(rig, work)


def test_a_failed_object_write_puts_the_old_hash_back_in_d1() -> None:
    rig = Rig()

    async def work() -> None:
        first = rig.core()
        await first.connect(connect_headers(), TODAY)
        core = rig.core(store=FlakyStore(rig.store(), fail=True))
        actions = await rotate(core, NEW)
        assert texts(actions) == [{"type": "err", "code": "rotate_failed"}]
        assert await stored_hashes(rig) == (sha256_hex(SECRET), sha256_hex(SECRET))
        assert await accepts(rig, SECRET) and not await accepts(rig, NEW)

    run(rig, work)


def test_when_the_put_back_fails_too_d1_is_ahead_and_the_object_keeps_the_old_secret() -> None:
    rig = Rig()
    rig.db = FlakyDatabase(fail_on=(2,))

    async def work() -> None:
        first = rig.core()
        await first.connect(connect_headers(), TODAY)
        core = rig.core(store=FlakyStore(rig.store(), fail=True))
        assert texts(await rotate(core, NEW)) == [{"type": "err", "code": "rotate_failed"}]
        assert await stored_hashes(rig) == (sha256_hex(SECRET), sha256_hex(NEW))
        assert await accepts(rig, SECRET) and not await accepts(rig, NEW)

    run(rig, work)


def test_malformed_secrets_are_rotate_failed_with_the_socket_kept_and_nothing_written() -> None:
    rig = Rig()

    async def work() -> None:
        core = rig.core()
        await core.connect(connect_headers(), TODAY)
        writes = rig.db.queries
        for bad in ("", "abc", "A" * 64, "g" * 64, NEW + "0", NEW[:-1]):
            actions = core.on_text(json.dumps({"type": "rotate", "secret": bad}), core.epoch)
            assert actions == [
                SendText(
                    json.dumps({"type": "err", "code": "rotate_failed"}, separators=(",", ":"))
                )
            ]
        assert rig.db.queries == writes
        assert await stored_hashes(rig) == (sha256_hex(SECRET), sha256_hex(SECRET))

    run(rig, work)


def test_a_rotate_without_a_string_secret_is_bad_frame_and_closes_4003() -> None:
    core = Rig().core()
    for frame in (
        '{"type":"rotate"}',
        '{"type":"rotate","secret":7}',
        '{"type":"rotate","secret":null}',
    ):
        actions = core.on_text(frame)
        assert texts(actions) == [{"type": "err", "code": "bad_frame"}]
        assert actions[-1] == CloseCurrent(CloseCode.PROTOCOL_ERROR, "protocol error")


def test_a_rotate_from_a_replaced_socket_is_dropped() -> None:
    rig = Rig()

    async def work() -> None:
        core = rig.core()
        old = (await core.connect(connect_headers(), TODAY)).epoch
        await core.connect(connect_headers(), TODAY)
        assert core.on_text(json.dumps({"type": "rotate", "secret": NEW}), old) == []
        pending = [Rotate(sha256_hex(NEW))]
        assert await core.complete(pending, old) == []  # replaced while the rotate waited
        assert await stored_hashes(rig) == (sha256_hex(SECRET), sha256_hex(SECRET))

    run(rig, work)


def test_a_tombstoned_instance_cannot_rotate() -> None:
    rig = Rig()

    async def work() -> None:
        core = rig.core()
        await core.connect(connect_headers(), TODAY)
        rig.store().put("tombstone", "1")
        assert texts(await rotate(core, NEW)) == [{"type": "err", "code": "rotate_failed"}]
        assert (await stored_hashes(rig))[0] == sha256_hex(SECRET)

    run(rig, work)


def test_the_new_secret_is_in_no_action_log_or_stored_value() -> None:
    rig = Rig()

    async def work() -> None:
        core = rig.core()
        await core.connect(connect_headers(), TODAY)
        frame = json.dumps({"type": "rotate", "secret": NEW})
        pending = core.on_text(frame, core.epoch)
        assert NEW not in repr(pending)
        answer = await core.complete(pending, core.epoch)
        assert NEW not in repr(answer)

    run(rig, work)
    rows = [tuple(r) for r in rig.connection.execute("SELECT * FROM kv")]
    rows += [tuple(r) for r in rig.db._connection.execute("SELECT * FROM instances")]
    assert NEW not in json.dumps(rows)


def test_a_wrong_secret_after_rotation_is_401() -> None:
    rig = Rig()

    async def work() -> None:
        core = rig.core()
        await core.connect(connect_headers(), TODAY)
        await rotate(core, NEW)
        result = await rig.core().connect(connect_headers(SECRET), TODAY)
        assert result.refused == failures.SECRET_REJECTED

    run(rig, work)

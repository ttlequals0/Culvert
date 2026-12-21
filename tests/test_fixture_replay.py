"""Replays contract/fixtures against the relay logic, so the relay provably matches the contract."""

import asyncio
import base64
import json
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from ops import FailingDatabase

from app.config import DEFAULT_LIMITS, DEFAULT_TIMING
from app.core import bans, instances
from app.core.bans import BanKind
from app.core.database import Database, Params, Row
from app.core.identity import sha256_hex
from app.core.streams import StreamState
from relay_harness import Harness

FIXTURES = Path(__file__).resolve().parent.parent / "contract" / "fixtures"
Doc = dict[str, Any]

TOKEN = "a1b2c3d4" * 8
SECRET = "0f1e2d3c" * 8

# Fixtures the relay does not implement, each with the reason.
SKIPPED = {
    "close_restart": "a Worker cannot send 1001; a restart drops the socket with no close frame",
}

# Fixtures that run with the small limits their `ready` frame states.
SMALL_WINDOW = {"window", "err_window_exceeded"}

# State the relay holds before the transcript starts, for fixtures that do not create it.
REGISTERED = {"connect_known", "connect_bad_secret", "listener_offline", "listener_limited"}
TOMBSTONED = {"connect_expired", "listener_expired"}


def fixture_names() -> list[str]:
    index = json.loads((FIXTURES / "index.json").read_text())
    return [entry["name"] for entry in index["fixtures"]]


def load(name: str) -> Doc:
    doc: Doc = json.loads((FIXTURES / f"{name}.json").read_text())
    return doc


# The fixtures state Retry-After as the seconds left in the UTC day at this local time.
RETRY_AFTER_CLOCK = {
    "connect_limited": datetime(2026, 12, 19, 23, 0, tzinfo=UTC).timestamp(),
    "listener_limited": datetime(2026, 12, 19, 23, 59, tzinfo=UTC).timestamp(),
}


async def prepare(harness: Harness, name: str) -> None:
    await harness.setup()
    harness.now = RETRY_AFTER_CLOCK.get(name, harness.now)
    token_hash = sha256_hex(TOKEN)
    if name == "connect_limited":
        await bans.add(harness.db, BanKind.TOKEN, token_hash, "test", "2026-12-19")
    if name in REGISTERED:
        await instances.register(harness.db, token_hash, sha256_hex(SECRET), "2026-12-01")
        harness.core_for(token_hash)
    if name == "listener_limited":
        await instances.set_banned(harness.db, token_hash, True)
    if name in TOMBSTONED:
        await instances.register(harness.db, token_hash, sha256_hex(SECRET), "2026-12-01")
        await harness.db.execute("UPDATE instances SET tombstone = 1")


async def trigger(harness: Harness, name: str) -> None:
    """Cause the relay-side event a fixture's last step describes, when no frame does."""
    token_hash = sha256_hex(TOKEN)
    core = harness.cores[token_hash]
    if name == "close_limited":
        await bans.add(harness.db, BanKind.TOKEN, token_hash, "test", "2026-12-19")
        harness.apply(token_hash, await core.refresh(True), None)
    elif name == "close_expired":
        await harness.db.execute("UPDATE instances SET tombstone = 1")
        harness.now += DEFAULT_TIMING.check_interval_s + 1
        harness.apply(token_hash, await core.on_alarm(True), None)


def expect_event(harness: Harness, kind: str) -> tuple[Any, ...]:
    assert harness.events, f"the relay produced nothing, expected {kind}"
    event = harness.events.popleft()
    assert event[0] == kind, f"expected {kind}, the relay produced {event}"
    return tuple(event)


class RejectingRotation:
    """A database whose write of a new secret hash fails, as D1 can."""

    def __init__(self, inner: Database) -> None:
        self._inner = inner

    async def fetch_one(self, sql: str, params: Params = ()) -> Row | None:
        return await self._inner.fetch_one(sql, params)

    async def fetch_all(self, sql: str, params: Params = ()) -> list[Row]:
        return await self._inner.fetch_all(sql, params)

    async def batch(self, statements: Any) -> None:
        await self._inner.batch(statements)

    async def execute(self, sql: str, params: Params = ()) -> None:
        if "SET secret_hash" in sql:
            raise RuntimeError("D1 write failed")
        await self._inner.execute(sql, params)


async def replay(name: str) -> None:
    doc = load(name)
    # The fixtures drive each drain, so any drained byte is acked.
    limits = replace(DEFAULT_LIMITS, ack_every_bytes=1)
    if name in SMALL_WINDOW:
        limits = replace(limits, window_bytes=8, chunk_bytes=4)
    harness = Harness(limits)
    await prepare(harness, name)
    if name == "listener_unavailable":
        harness.db = FailingDatabase()  # type: ignore[assignment]
    if name == "rotate_failed":
        harness.db = RejectingRotation(harness.db)
    streams: dict[int, int] = {}
    token_hash = sha256_hex(TOKEN)
    for i, step in enumerate(doc["steps"]):
        kind, actor = step["kind"], step["actor"]
        where = f"{name} step {i}"
        conn = step.get("conn", "")
        if kind == "connect":
            await harness.connect(conn, step["headers"])
        elif kind == "upgrade":
            _, got_conn, status, headers = expect_event(harness, "upgrade")
            assert (got_conn, status, headers) == (conn, step["status"], step["headers"]), where
        elif kind == "http_request":
            stream = await harness.request(
                step["method"], step["path"], step["query"], step["headers"], step["ip"]
            )
            if "stream" not in step:
                assert stream is None, where
            if stream is not None:
                streams[step["stream"]] = stream
        elif kind == "http_response":
            core = harness.cores.get(token_hash)
            stream = core._streams.get(streams.get(step.get("stream"), -1)) if core else None
            if core is not None and stream is not None and stream.state is StreamState.DRAINING:
                harness.apply(
                    token_hash,
                    core.on_drained(core.epoch, stream.id, stream.received - stream.drained),
                    None,
                )
            _, _, status, headers, body = expect_event(harness, "response")
            assert status == step["status"], where
            assert headers == step["headers"], where
            assert base64.b64encode(body).decode() == step["body_b64"], where
        elif kind == "text" and actor == "app":
            core = harness.cores[token_hash]
            actions = await core.complete(core.on_text(json.dumps(step["frame"])), core.epoch)
            harness.apply(token_hash, actions, None)
        elif kind == "text":
            frame = step["frame"]
            core = harness.cores[token_hash]
            if frame["type"] == "ack":
                harness.apply(
                    token_hash, core.on_drained(core.epoch, frame["id"], frame["bytes"]), None
                )
            elif frame["type"] == "err" and frame["code"] == "timeout":
                harness.apply(token_hash, core.on_head_timeout(core.epoch, frame["id"]), None)
            elif frame["type"] == "err" and frame["code"] == "internal":
                harness.apply(token_hash, core.on_internal_error(core.epoch, frame["id"]), None)
            elif frame["type"] == "err" and frame["code"] == "bad_frame":
                origin = harness.open_socks(token_hash)[-1]
                harness.apply(token_hash, core.on_text("not json"), origin)
            _, got_conn, got = expect_event(harness, "text")
            assert (got_conn, got) == (conn, frame), where
        elif kind == "binary":
            payload = base64.b64decode(step["payload_b64"])
            core = harness.cores[token_hash]
            harness.apply(token_hash, core.on_binary(step["id"], 4 + len(payload)), None, payload)
        elif kind == "ping":
            harness.ping(token_hash, conn)
        elif kind == "pong":
            _, got_conn = expect_event(harness, "pong")
            assert got_conn == conn, where
        elif kind == "wait":
            harness.now += step["seconds"]
        elif kind == "listener_disconnect":
            core = harness.cores[token_hash]
            harness.apply(token_hash, core.on_listener_gone(core.epoch, step["stream"]), None)
        elif kind == "close" and actor == "relay":
            if not harness.events:
                await trigger(harness, name)
            _, got_conn, code = expect_event(harness, "close")
            assert (got_conn, code) == (conn, step["code"]), where
        elif kind == "close":
            sock = [s for s in harness.socks[token_hash] if s.conn == conn][0]
            sock.open = False
            harness.apply(token_hash, harness.cores[token_hash].on_socket_closed(sock.epoch), None)
        else:
            raise AssertionError(f"{where}: unhandled step {kind}")
    assert not harness.events, f"{name}: unexpected relay output {list(harness.events)}"


@pytest.mark.parametrize("name", fixture_names())
def test_fixture(name: str) -> None:
    if name in SKIPPED:
        pytest.skip(SKIPPED[name])
    asyncio.run(replay(name))


def test_every_skip_names_a_real_fixture() -> None:
    assert set(SKIPPED) <= set(fixture_names())

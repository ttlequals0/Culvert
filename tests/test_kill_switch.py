"""The runtime kill switch: set through the admin API, read in the Worker's one lookup."""

import asyncio

from ops import FailingDatabase, Ops, run, with_quotas
from rig import SECRET, TOKEN

from app.api.listener import connect_refusal, handoff_for
from app.config import DEFAULT_QUOTAS, Settings
from app.core import failures, instances
from app.core.identity import sha256_hex
from app.services.limits import kill_switch_answer
from relay_harness import Harness

SHORT = failures.limited_until(DEFAULT_QUOTAS.kill_switch_retry_s)


def test_the_switch_on_refuses_a_listener_without_waking_an_object() -> None:
    async def work() -> None:
        harness = Harness()
        await harness.setup()
        await instances.register(harness.db, sha256_hex(TOKEN), sha256_hex(SECRET), "2026-12-19")
        await instances.set_kill_switch(harness.db, True)
        before = harness.db.queries
        await harness.request("GET", f"/r/{TOKEN}/feed", "", {}, "203.0.113.7")
        _, _, status, headers, _ = harness.events.popleft()
        assert (status, headers) == (429, SHORT.headers)
        assert headers["retry-after"] == "900" and headers["x-culvert"] == "limited"
        assert harness.db.queries - before == 1
        assert harness.cores == {}

    asyncio.run(work())


def test_the_switch_off_restores_service_without_a_deploy() -> None:
    ops = Ops()

    async def work() -> None:
        await ops.connect(ops.core())
        await instances.set_kill_switch(ops.db, True)
        handoff, error = await handoff_for(ops.db, TOKEN, ops.now)
        assert (handoff, error) == (SHORT, "limited")
        assert await connect_refusal(ops.db, ops.settings) == SHORT
        await instances.set_kill_switch(ops.db, False)
        assert await handoff_for(ops.db, TOKEN, ops.now) == (sha256_hex(TOKEN), "")
        assert await connect_refusal(ops.db, ops.settings) is None

    run(ops, work)


def test_the_switch_wins_over_404_and_410() -> None:
    ops = Ops()

    async def work() -> None:
        await instances.set_kill_switch(ops.db, True)
        unknown, _ = await handoff_for(ops.db, "e5" * 32, ops.now)
        assert unknown == SHORT
        await ops.connect(ops.core())
        await ops.db.execute("UPDATE instances SET tombstone = 1")
        expired, _ = await handoff_for(ops.db, TOKEN, ops.now)
        assert expired == SHORT

    run(ops, work)


def test_the_retry_after_follows_the_var() -> None:
    settings = with_quotas(Settings(), kill_switch_retry_s=60)
    ops = Ops(settings)

    async def work() -> None:
        await instances.set_kill_switch(ops.db, True)
        handoff, _ = await handoff_for(ops.db, TOKEN, ops.now, settings)
        assert handoff == kill_switch_answer(settings)
        assert handoff.headers["retry-after"] == "60"  # type: ignore[union-attr]

    run(ops, work)


def test_a_database_error_on_a_connect_lets_it_through() -> None:
    assert asyncio.run(connect_refusal(FailingDatabase(), Settings())) is None  # type: ignore[arg-type]

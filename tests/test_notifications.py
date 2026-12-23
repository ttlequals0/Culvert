"""Operator webhooks and the hourly job: payload, signature, dedupe and silence."""

import hashlib
import hmac
import json
import tomllib
from dataclasses import replace
from pathlib import Path
from typing import Any

from ops import NOON, TOKEN_HASH, Ops, run
from rig import SECRET, TOKEN

from app.config import DEFAULT_CAPS, Secrets, Settings
from app.services import maintenance, notifications
from app.services.notifications import SIGNATURE_HEADER

ROOT = Path(__file__).resolve().parent.parent
HOOK = Secrets(webhook_url="https://example.com/hook", webhook_secret="s3cret-for-tests")


class Recorder:
    def __init__(self, status: int = 200, raises: bool = False) -> None:
        self.sent: list[tuple[str, dict[str, Any], dict[str, str]]] = []
        self.status, self.raises = status, raises
        self.attempts = 0

    async def post(self, url: str, body: bytes, headers: dict[str, str]) -> int:
        self.attempts += 1
        if self.raises:
            raise OSError("down")
        self.sent.append((url, json.loads(body), headers))
        return self.status

    def events(self) -> list[str]:
        return [payload["event"] for _, payload, _ in self.sent]


def settings(**caps: int) -> Settings:
    return Settings(caps=replace(DEFAULT_CAPS, **caps))


async def usage_row(ops: Ops, requests: int = 0, nbytes: int = 0, seconds: int = 0) -> None:
    await ops.db.execute(
        "INSERT INTO usage VALUES (?, ?, ?, ?, ?, 1)",
        [TOKEN_HASH, ops.today, requests, nbytes, seconds],
    )


def test_the_payload_has_minuspods_shape_and_signature() -> None:
    body, headers = notifications.build("Relay Cap Warning", {"cap": "d1_writes"}, NOON, "k")
    assert json.loads(body) == {
        "event": "Relay Cap Warning",
        "timestamp": "2026-12-19T12:00:00Z",
        "cap": "d1_writes",
    }
    digest = hmac.new(b"k", body, hashlib.sha256).hexdigest()
    assert headers == {"Content-Type": "application/json", SIGNATURE_HEADER: f"sha256={digest}"}
    _, unsigned = notifications.build("x", {}, NOON, None)
    assert SIGNATURE_HEADER not in unsigned


def test_a_relay_with_no_url_sends_nothing_and_writes_nothing() -> None:
    ops = Ops(settings(do_requests=10))
    sender = Recorder()

    async def work() -> None:
        await usage_row(ops, requests=50)
        before = ops.db.queries
        for secrets in (
            Secrets(),
            Secrets(webhook_secret="only-a-secret"),
            Secrets(webhook_url="ftp://x"),
        ):
            await maintenance.notify(ops.db, ops.settings, secrets, sender, ops.now)
        assert sender.sent == [] and ops.db.queries == before

    run(ops, work)


def test_a_cap_at_80_percent_warns_once_a_day_and_at_100_percent_reports_reached() -> None:
    ops = Ops(settings(worker_requests=100, do_requests=10**9, do_gb_s=10**9, d1_writes=10**9))
    sender = Recorder()

    async def work() -> None:
        await usage_row(ops, requests=79)
        await maintenance.notify(ops.db, ops.settings, HOOK, sender, ops.now)
        assert sender.sent == []
        await ops.db.execute("UPDATE usage SET requests = 80")
        await maintenance.notify(ops.db, ops.settings, HOOK, sender, ops.now)
        await maintenance.notify(ops.db, ops.settings, HOOK, sender, ops.now + 3600)
        assert sender.events() == [notifications.EVENT_CAP_WARNING]
        _, payload, headers = sender.sent[0]
        assert (payload["cap"], payload["used"], payload["limit"], payload["percent"]) == (
            "worker_requests",
            80,
            100,
            80,
        )
        assert SIGNATURE_HEADER in headers
        await ops.db.execute("UPDATE usage SET requests = 120")
        await maintenance.notify(ops.db, ops.settings, HOOK, sender, ops.now + 7200)
        assert sender.events() == [notifications.EVENT_CAP_WARNING, notifications.EVENT_CAP_REACHED]

    run(ops, work)


def test_duration_and_write_caps_are_watched_from_the_usage_totals() -> None:
    ops = Ops(settings(do_gb_s=100, worker_requests=10**9, do_requests=10**9, d1_writes=3))
    sender = Recorder()

    async def work() -> None:
        await usage_row(ops, requests=1, seconds=800)  # 100 GB-s at 128 MB
        await maintenance.notify(ops.db, ops.settings, HOOK, sender, ops.now)
        caps = {p["cap"]: p["percent"] for _, p, _ in sender.sent}
        assert caps["durable_object_duration"] == 100

    run(ops, work)


def test_a_registration_spike_and_instances_over_their_limit_are_counts_only() -> None:
    ops = Ops(settings(registration_spike_per_day=2))
    sender = Recorder()

    async def work() -> None:
        await ops.connect(ops.core())
        await ops.db.execute(
            "INSERT INTO instances (token_hash, secret_hash, registered_day, last_connected_day) "
            "VALUES (?, ?, ?, ?)",
            ["b" * 64, "c" * 64, ops.today, ops.today],
        )
        await usage_row(ops, requests=ops.settings.quotas.daily_requests)
        await maintenance.notify(ops.db, ops.settings, HOOK, sender, ops.now)
        await maintenance.notify(ops.db, ops.settings, HOOK, sender, ops.now + 60)
        assert sorted(sender.events()) == [
            notifications.EVENT_INSTANCES_OVER_LIMIT,
            notifications.EVENT_REGISTRATION_SPIKE,
        ]
        text = json.dumps(sender.sent)
        for value in (TOKEN_HASH, TOKEN, SECRET, "b" * 64):
            assert value not in text
        assert {k for _, p, _ in sender.sent for k in p} <= {
            "event",
            "timestamp",
            "instances",
            "registrations_today",
            "threshold",
        }
        await ops.db.execute(
            "INSERT INTO usage VALUES (?, ?, ?, 0, 0, 1)",
            ["b" * 64, ops.today, ops.settings.quotas.daily_requests],
        )
        await maintenance.notify(ops.db, ops.settings, HOOK, sender, ops.now + 120)
        assert sender.events().count(notifications.EVENT_INSTANCES_OVER_LIMIT) == 2  # 1 then 2

    run(ops, work)


def test_an_event_is_capped_per_hour_with_one_notice() -> None:
    ops = Ops()
    sender = Recorder()

    async def work() -> None:
        for n in range(8):
            await notifications.send_limited(
                ops.db, sender, HOOK, "Relay Cap Warning", {"n": n}, "2026-12-19T12", ops.now
            )
        assert sender.events() == ["Relay Cap Warning"] * 5 + [notifications.EVENT_SUPPRESSED]
        await notifications.send_limited(
            ops.db, sender, HOOK, "Relay Cap Warning", {}, "2026-12-19T13", ops.now
        )
        assert len(sender.sent) == 7

    run(ops, work)


def test_a_failing_receiver_is_tried_twice_and_never_raises() -> None:
    ops = Ops()

    async def work() -> None:
        for sender in (Recorder(raises=True), Recorder(status=500)):
            assert not await notifications.deliver(sender, HOOK, "x", {}, ops.now)
            assert sender.attempts == 2

    run(ops, work)


def test_old_usage_and_counters_are_dropped_after_the_retention() -> None:
    ops = Ops()

    async def work() -> None:
        await ops.db.execute("INSERT INTO usage VALUES (?, '2026-11-18', 1, 1, 1, 1)", [TOKEN_HASH])
        await ops.db.execute("INSERT INTO usage VALUES (?, '2026-11-19', 1, 1, 1, 1)", [TOKEN_HASH])
        await ops.db.execute("INSERT INTO relay_counters VALUES ('2026-11-18', 'error:offline', 1)")
        await maintenance.purge(ops.db, ops.settings, ops.now)
        days = [r["day"] for r in await ops.rows("SELECT day FROM usage")]
        assert days == ["2026-11-19"]  # 30 days before 2026-12-19 is kept, older is not
        assert await ops.rows("SELECT * FROM relay_counters") == []

    run(ops, work)


def test_run_hourly_notifies_even_when_the_purge_fails() -> None:
    ops = Ops(settings(worker_requests=10, do_requests=10**9, do_gb_s=10**9, d1_writes=10**9))
    sender = Recorder()

    async def work() -> None:
        await usage_row(ops, requests=50)
        real = ops.db.execute

        async def broken(sql: str, params: Any = ()) -> None:
            if sql.startswith("DELETE"):
                raise RuntimeError("D1 down")
            await real(sql, params)

        ops.db.execute = broken  # type: ignore[method-assign]
        try:
            await maintenance.run_hourly(ops.db, ops.settings, HOOK, sender, ops.now)
        except RuntimeError:
            pass
        assert notifications.EVENT_CAP_REACHED in sender.events()

    run(ops, work)


def test_the_cron_in_wrangler_toml_is_the_one_the_code_names() -> None:
    config = tomllib.loads((ROOT / "wrangler.toml").read_text())
    assert config["triggers"]["crons"] == [maintenance.HOURLY_CRON]

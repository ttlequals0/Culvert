"""The admin routes, called as ASGI with a real database and a recording signal."""

import json
from dataclasses import replace
from typing import Any

import pytest
from ops import TOKEN_HASH, Ops, run
from rig import SECRET, TOKEN

from app.api.admin.app import app
from app.config import DEFAULT_QUOTAS, Secrets, Settings
from app.core import bans, instances
from app.core.bans import BanKind
from app.core.identity import sha256_hex
from app.services.admin import AdminContext
from app.utils.security import ip_hash

ADMIN = "admin-token-for-tests-0123456789-abcdef"
IP_SECRET = "ip-secret-for-tests-0123456789-abcdef"
AUTH = {"authorization": f"Bearer {ADMIN}"}
FEED = f"https://culvert.minuspod.app/r/{TOKEN}/0123456789abcdef"
KEY = "feedc0defeedc0defeedc0defeedc0defeedc0defeedc0defeedc0defeedc0de"


class Signals:
    def __init__(self, fail: bool = False) -> None:
        self.sent: list[str] = []
        self.fail = fail

    async def __call__(self, token_hash: str) -> bool:
        if self.fail:
            raise RuntimeError("object unreachable")
        self.sent.append(token_hash)
        return True


async def call_with_headers(
    ops: Ops,
    method: str,
    path: str,
    body: Any = None,
    headers: dict[str, str] | None = None,
    signal: Signals | None = None,
    settings: Settings | None = None,
) -> tuple[int, Any, dict[str, str]]:
    context = AdminContext(
        db=ops.db,
        settings=settings or ops.settings,
        secrets=Secrets(admin_token=ADMIN, ip_hash_secret=IP_SECRET),
        signal=signal or Signals(),
        now=ops.now,
    )
    raw = b"" if body is None else json.dumps(body).encode()
    sent = {"content-type": "application/json", **(AUTH if headers is None else headers)}
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "https",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "headers": [(k.encode(), v.encode()) for k, v in sent.items()],
        "env": context,
    }
    chunks: list[bytes] = []
    status = 0
    answered_headers: dict[str, str] = {}
    pending = [{"type": "http.request", "body": raw, "more_body": False}]

    async def receive() -> dict[str, Any]:
        return pending.pop(0) if pending else {"type": "http.disconnect"}

    async def send(message: dict[str, Any]) -> None:
        nonlocal status
        if message["type"] == "http.response.start":
            status = message["status"]
            answered_headers.update(
                {k.decode().lower(): v.decode() for k, v in message.get("headers", [])}
            )
        else:
            chunks.append(message.get("body", b""))

    await app(scope, receive, send)
    return status, json.loads(b"".join(chunks) or "null"), answered_headers


async def call(
    ops: Ops,
    method: str,
    path: str,
    body: Any = None,
    headers: dict[str, str] | None = None,
    signal: Signals | None = None,
    settings: Settings | None = None,
) -> tuple[int, Any]:
    status, parsed, _ = await call_with_headers(ops, method, path, body, headers, signal, settings)
    return status, parsed


async def registered(ops: Ops) -> None:
    await ops.connect(ops.core())


def test_every_route_needs_the_token() -> None:
    ops = Ops()

    async def work() -> None:
        for method, path in [
            ("GET", "/admin/v1/limits"),
            ("GET", "/admin/v1/health"),
            ("GET", "/admin/v1/metrics"),
            ("GET", "/admin/v1/bans"),
            ("POST", f"/admin/v1/bans/tokens/{TOKEN_HASH}"),
            ("POST", "/admin/v1/bans/from-url"),
            ("POST", f"/admin/v1/bans/networks/from-instance/{TOKEN_HASH}"),
            ("PUT", "/admin/v1/limits/kill-switch"),
        ]:
            for headers in ({}, {"authorization": "Bearer wrong"}, {"authorization": ADMIN}):
                status, body = await call(ops, method, path, {}, headers)
                assert (status, body) == (401, {"error": "unauthorized"}), (method, path)

    run(ops, work)


def test_every_admin_answer_is_no_store() -> None:
    ops = Ops()

    async def work() -> None:
        await registered(ops)
        for method, path, body, headers, expected in [
            ("GET", "/admin/v1/limits", None, None, 200),
            ("GET", "/admin/v1/health", None, None, 200),
            ("GET", "/admin/v1/metrics", None, None, 200),
            ("GET", "/admin/v1/bans", None, None, 200),
            ("PUT", "/admin/v1/limits/kill-switch", {"enabled": False}, None, 200),
            ("POST", f"/admin/v1/bans/tokens/{TOKEN_HASH}", {"reason": "abuse"}, None, 200),
            ("GET", f"/admin/v1/instances/{'0' * 64}", None, None, 404),
            ("POST", "/admin/v1/bans/from-url", {"url": "nope"}, None, 422),
            ("POST", "/admin/v1/bans/from-url", {}, None, 422),
            ("GET", "/admin/v1/limits", None, {}, 401),
            ("GET", "/admin/v1/nowhere", None, None, 404),
        ]:
            status, _, answered_headers = await call_with_headers(ops, method, path, body, headers)
            assert status == expected, (method, path)
            assert answered_headers["cache-control"] == "no-store", (method, path, status)

    run(ops, work)


def test_ban_from_a_url_stores_only_the_hash() -> None:
    ops = Ops()

    async def work() -> None:
        await registered(ops)
        signal = Signals()
        for url in (
            f"{FEED}?key={KEY}",
            FEED,
            f"/r/{TOKEN}/episodes/x/y.mp3?key={KEY}",
            f"{FEED}?",
        ):
            await bans.remove(ops.db, BanKind.TOKEN, TOKEN_HASH)
            status, body = await call(
                ops,
                "POST",
                "/admin/v1/bans/from-url",
                {"url": url, "reason": "takedown"},
                signal=signal,
            )
            assert status == 200, url
            assert body == {"kind": "token", "hash": TOKEN_HASH, "banned": True, "notified": 1}
        rows = await ops.rows("SELECT * FROM bans")
        assert rows == [
            {"kind": "token", "hash": TOKEN_HASH, "reason": "takedown", "banned_day": ops.today}
        ]
        row = await instances.lookup(ops.db, TOKEN_HASH)
        assert row is not None and row.banned
        assert signal.sent[-1] == TOKEN_HASH
        dump = ops.dump()
        assert TOKEN not in dump and KEY not in dump and "0123456789abcdef" not in dump

    run(ops, work)


def test_a_url_without_a_token_is_refused_and_not_echoed() -> None:
    ops = Ops()

    async def work() -> None:
        bad = "https://culvert.minuspod.app/r/not-a-token/x?key=secret-looking-value"
        status, body = await call(ops, "POST", "/admin/v1/bans/from-url", {"url": bad})
        assert (status, body) == (422, {"error": "no_token_in_url"})
        status, body = await call(ops, "POST", "/admin/v1/bans/from-url", {"nope": bad})
        assert (status, body) == (422, {"error": "invalid_request"})
        assert "secret-looking-value" not in json.dumps(body)
        assert await ops.rows("SELECT * FROM bans") == []

    run(ops, work)


@pytest.mark.parametrize("reason", [f"see {FEED}", "a" * 40, "x" * 201, ""])
def test_a_reason_cannot_carry_an_address_or_a_long_value(reason: str) -> None:
    ops = Ops()

    async def work() -> None:
        status, _ = await call(
            ops, "POST", "/admin/v1/bans/from-url", {"url": FEED, "reason": reason}
        )
        assert status == 422
        assert await ops.rows("SELECT * FROM bans") == []

    run(ops, work)


def test_ban_and_unban_by_token_hash_reach_the_object() -> None:
    ops = Ops()

    async def work() -> None:
        await registered(ops)
        signal = Signals()
        path = f"/admin/v1/bans/tokens/{TOKEN_HASH}"
        status, body = await call(ops, "POST", path, {"reason": "abuse"}, signal=signal)
        assert (status, body["banned"], body["notified"]) == (200, True, 1)
        _, listing = await call(ops, "GET", "/admin/v1/bans")
        assert listing["bans"][0]["reason"] == "abuse"
        status, body = await call(ops, "DELETE", path, signal=signal)
        assert (status, body["banned"]) == (200, False)
        assert signal.sent == [TOKEN_HASH, TOKEN_HASH]
        assert (await call(ops, "DELETE", path))[0] == 404
        row = await instances.lookup(ops.db, TOKEN_HASH)
        assert row is not None and not row.banned

    run(ops, work)


def test_a_ban_holds_when_the_object_cannot_be_reached() -> None:
    ops = Ops()

    async def work() -> None:
        await registered(ops)
        status, body = await call(
            ops, "POST", f"/admin/v1/bans/tokens/{TOKEN_HASH}", {}, signal=Signals(fail=True)
        )
        assert (status, body["notified"]) == (200, 0)
        row = await instances.lookup(ops.db, TOKEN_HASH)
        assert row is not None and row.banned  # the Worker already answers 429

    run(ops, work)


def test_a_network_ban_signals_the_instances_last_seen_there() -> None:
    ops = Ops(Settings(), Secrets(ip_hash_secret=IP_SECRET))

    async def work() -> None:
        await ops.connect(ops.core(), ip="203.0.113.7")
        network = ip_hash("203.0.113.7", IP_SECRET)
        assert network is not None
        signal = Signals()
        status, body = await call(
            ops, "POST", f"/admin/v1/bans/networks/{network}", {"reason": "abuse"}, signal=signal
        )
        assert (status, body["notified"], signal.sent) == (200, 1, [TOKEN_HASH])
        assert (await call(ops, "DELETE", f"/admin/v1/bans/networks/{network}"))[0] == 200

    run(ops, work)


@pytest.mark.parametrize("token_banned", [False, True])
def test_network_bans_reach_listeners_even_when_signalling_fails(token_banned: bool) -> None:
    ops = Ops(Settings(), Secrets(ip_hash_secret=IP_SECRET))

    async def work() -> None:
        await ops.connect(ops.core(), ip="203.0.113.7")
        network = ip_hash("203.0.113.7", IP_SECRET)
        path = f"/admin/v1/bans/networks/{network}"
        status, body = await call(ops, "POST", path, {}, signal=Signals(fail=True))
        assert (status, body["notified"]) == (200, 0)
        assert (await ops.listener()).status == 429
        if token_banned:
            await bans.add(ops.db, BanKind.TOKEN, TOKEN_HASH, "abuse", ops.today)
        status, body = await call(ops, "DELETE", path, signal=Signals(fail=True))
        assert (status, body["notified"]) == (200, 0)
        if token_banned:
            assert (await ops.listener()).status == 429
        else:
            assert await ops.listener() == TOKEN_HASH

    run(ops, work)


def test_ban_the_network_an_instance_last_connected_from() -> None:
    ops = Ops(Settings(), Secrets(ip_hash_secret=IP_SECRET))
    path = f"/admin/v1/bans/networks/from-instance/{TOKEN_HASH}"

    async def work() -> None:
        await ops.connect(ops.core(), ip="203.0.113.7")
        network = ip_hash("203.0.113.7", IP_SECRET)
        signal = Signals()
        status, body = await call(ops, "POST", path, {"reason": "abuse"}, signal=signal)
        assert status == 200
        assert body == {"kind": "ip", "hash": network, "banned": True, "notified": 1}
        assert signal.sent == [TOKEN_HASH]
        assert await bans.is_banned(ops.db, "0" * 64, network)
        assert (await call(ops, "DELETE", f"/admin/v1/bans/networks/{network}"))[0] == 200
        assert not await bans.is_banned(ops.db, "0" * 64, network)

    run(ops, work)


def test_ban_the_network_of_an_unknown_or_expired_instance_is_404() -> None:
    ops = Ops(Settings(), Secrets(ip_hash_secret=IP_SECRET))
    path = f"/admin/v1/bans/networks/from-instance/{TOKEN_HASH}"

    async def work() -> None:
        assert await call(ops, "POST", path, {}) == (404, {"error": "not_found"})
        await ops.connect(ops.core(), ip="203.0.113.7")
        await instances.tombstone(ops.db, TOKEN_HASH, ops.today)
        assert await call(ops, "POST", path, {}) == (404, {"error": "not_found"})
        assert await bans.listing(ops.db) == []

    run(ops, work)


def test_ban_the_network_of_an_instance_with_no_recorded_network_is_409() -> None:
    ops = Ops()
    path = f"/admin/v1/bans/networks/from-instance/{TOKEN_HASH}"

    async def work() -> None:
        await ops.connect(ops.core())  # development mode records no network
        assert await call(ops, "POST", path, {}) == (409, {"error": "no_network_recorded"})
        assert await bans.listing(ops.db) == []

    run(ops, work)


def test_ban_the_network_of_an_instance_needs_a_plain_reason() -> None:
    ops = Ops(Settings(), Secrets(ip_hash_secret=IP_SECRET))
    path = f"/admin/v1/bans/networks/from-instance/{TOKEN_HASH}"

    async def work() -> None:
        await ops.connect(ops.core(), ip="203.0.113.7")
        status, body = await call(ops, "POST", path, {"reason": "see https://example.com/x"})
        assert (status, body) == (422, {"error": "invalid_reason"})
        assert await bans.listing(ops.db) == []

    run(ops, work)


def test_limits_overrides_are_stored_and_signalled() -> None:
    ops = Ops()

    async def work() -> None:
        await registered(ops)
        signal = Signals()
        path = f"/admin/v1/instances/{TOKEN_HASH}"
        body = {"streams": 4, "dailyRequests": 10, "dailyBytes": None}
        status, answer = await call(ops, "PUT", path + "/limits", body, signal=signal)
        assert (status, answer["notified"]) == (200, True)
        _, view = await call(ops, "GET", path)
        assert view["overrides"] == {"streams": 4, "dailyRequests": 10, "dailyBytes": None}
        assert view["effective"]["dailyBytes"] == ops.settings.quotas.daily_bytes
        assert (await call(ops, "PUT", path + "/limits", {"streams": 0}))[0] == 422
        missing = "0" * 64
        assert (await call(ops, "PUT", f"/admin/v1/instances/{missing}/limits", {}))[0] == 404
        assert (await call(ops, "GET", f"/admin/v1/instances/{missing}"))[0] == 404

    run(ops, work)


def test_the_global_limits_show_the_kill_switch() -> None:
    ops = Ops()

    async def work() -> None:
        status, body = await call(ops, "GET", "/admin/v1/limits")
        assert status == 200 and body["killSwitch"] is False and body["provisional"] is True
        assert (await call(ops, "PUT", "/admin/v1/limits", {}))[0] == 405

    run(ops, work)


def test_health_and_metrics_read_the_flushed_usage() -> None:
    ops = Ops()

    async def work() -> None:
        await ops.db.execute(
            "INSERT INTO usage VALUES (?, ?, 40, 5000000, 3600, 2)", [TOKEN_HASH, ops.today]
        )
        await ops.db.execute(
            "INSERT INTO relay_counters VALUES (?, 'error:offline', 10)", [ops.today]
        )
        _, health = await call(ops, "GET", "/admin/v1/health")
        assert health["status"] == "ok" and health["errorsToday"] == {"offline": 10}
        assert health["listenerRequestsToday"] == 50
        assert health["errorPercentToday"] == {"offline": 20.0}
        assert health["instancesTotal"] == 0 and health["instancesSeenToday"] == 0
        _, metrics = await call(ops, "GET", "/admin/v1/metrics")
        caps = {c["cap"]: c for c in metrics["caps"]}
        assert caps["durable_object_duration"]["used"] == 450.0  # 3600 s at 128 MB
        assert caps["worker_requests"]["used"] == 40
        assert metrics["instances"][0]["tokenHash"] == TOKEN_HASH
        assert metrics["estimated"] is True

    run(ops, work)


def test_health_counts_every_non_expired_instance_banned_ones_included() -> None:
    ops = Ops()

    async def work() -> None:
        sql = (
            "INSERT INTO instances (token_hash, secret_hash, registered_day, last_connected_day,"
            " tombstone, banned) VALUES (?, ?, ?, ?, ?, ?)"
        )
        rows = [(0, 0, ops.today), (0, 1, "2020-01-01"), (1, 0, ops.today)]
        for n, (tombstone, banned, seen) in enumerate(rows):
            await ops.db.execute(
                sql, [f"{n:064d}", "f" * 64, "2020-01-01", seen, tombstone, banned]
            )
        _, health = await call(ops, "GET", "/admin/v1/health")
        assert health["instancesTotal"] == 2
        assert health["instancesSeenToday"] == 1

    run(ops, work)


def test_nothing_secret_is_in_any_response() -> None:
    ops = Ops()

    async def work() -> None:
        await registered(ops)
        seen = []
        for path in ("/admin/v1/limits", "/admin/v1/health", "/admin/v1/metrics", "/admin/v1/bans"):
            seen.append(json.dumps(await call(ops, "GET", path)))
        seen.append(json.dumps(await call(ops, "GET", f"/admin/v1/instances/{TOKEN_HASH}")))
        text = " ".join(seen)
        for value in (ADMIN, IP_SECRET, TOKEN, SECRET, sha256_hex(SECRET)):
            assert value not in text

    run(ops, work)


def test_the_kill_switch_is_set_and_cleared_at_runtime() -> None:
    ops = Ops()

    async def work() -> None:
        path = "/admin/v1/limits/kill-switch"
        off = {"killSwitch": False, "killSwitchVar": False, "killSwitchRuntime": False}
        assert (await call(ops, "GET", "/admin/v1/limits"))[1].items() >= off.items()
        status, body = await call(ops, "PUT", path, {"enabled": True})
        assert (status, body) == (200, {**off, "killSwitch": True, "killSwitchRuntime": True})
        assert (await call(ops, "GET", "/admin/v1/limits"))[1]["killSwitch"] is True
        assert await instances.kill_switch_on(ops.db)
        assert (await call(ops, "PUT", path, {"enabled": False}))[1] == off
        assert not await instances.kill_switch_on(ops.db)
        assert (await call(ops, "PUT", path, {"enabled": "yes"}))[0] == 422
        assert (await call(ops, "PUT", path, {}))[0] == 422

    run(ops, work)


def test_the_kill_switch_var_wins_over_a_cleared_flag() -> None:
    settings = Settings(quotas=replace(DEFAULT_QUOTAS, kill_switch=True))
    ops = Ops(settings)

    async def work() -> None:
        status, body = await call(
            ops, "PUT", "/admin/v1/limits/kill-switch", {"enabled": False}, settings=settings
        )
        assert status == 200
        assert body == {"killSwitch": True, "killSwitchVar": True, "killSwitchRuntime": False}

    run(ops, work)

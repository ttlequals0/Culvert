"""Local Worker checks of the operations layer: limits, bans, expiry, self-heal, admin and webhooks."""

import asyncio
import hashlib
import hmac
import http.client
import json
import threading
import time
from collections.abc import Awaitable, Callable
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any

from websockets.asyncio.client import ClientConnection
from websockets.exceptions import ConnectionClosed

from smoke_kit import (
    CLIENTS,
    KEY,
    SECRET,
    DevServer,
    Failed,
    StandIn,
    connect_instance,
    eventually,
    expect,
    free_port,
    listener,
    pattern,
    refused,
    request,
)

ADMIN_TOKEN = "smoke-admin-token-0123456789-abcdefghij"
IP_SECRET = "smoke-ip-hash-secret-0123456789-abcdefgh"
WEBHOOK_SECRET = "smoke-webhook-secret"
CHECK_INTERVAL_S = 4
FLUSH_INTERVAL_S = 3
IDLE_EXPIRY_S = 12
DAILY_REQUESTS = 4
REGISTRATIONS_PER_IP = 2
CAP_WORKER_REQUESTS = 6
WEBHOOK_PATH = "/cdn-cgi/handler/scheduled?cron=7+*+*+*+*"
HOOK_KEYS = {"event", "timestamp", "cap", "used", "limit", "percent"}
SERVER_SECRETS = {"ADMIN_TOKEN", "IP_HASH_SECRET", "WEBHOOK_URL", "WEBHOOK_SECRET"}


def token(n: int) -> str:
    return f"{n:02x}" * 32


def hash_of(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def blank_secrets() -> list[str]:
    """Empty values for every secret, so a developer's own .dev.vars cannot change a run."""
    return [f"{name}:" for name in sorted(SERVER_SECRETS)]


class Receiver:
    """A webhook endpoint on localhost that records what it is sent."""

    def __init__(self) -> None:
        self.received: list[tuple[dict[str, str], bytes]] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                size = int(self.headers.get("content-length", 0))
                outer.received.append(
                    ({k.lower(): v for k, v in self.headers.items()}, self.rfile.read(size))
                )
                self.send_response(200)
                self.end_headers()

            def log_message(self, *args: Any) -> None:
                return

        self.port = free_port()
        self.server = HTTPServer(("127.0.0.1", self.port), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self) -> Receiver:
        self.thread.start()
        return self

    def __exit__(self, *_: object) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(5)


def call(
    port: int, method: str, path: str, body: Any = None, bearer: str | None = ADMIN_TOKEN
) -> tuple[int, dict[str, Any]]:
    headers = {"content-type": "application/json"}
    if bearer is not None:
        headers["authorization"] = f"Bearer {bearer}"
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=60)
    try:
        conn.request(method, path, None if body is None else json.dumps(body), headers)
        response = conn.getresponse()
        text = response.read()
        return response.status, json.loads(text) if text else {}
    finally:
        conn.close()


async def admin(
    port: int, method: str, path: str, body: Any = None, bearer: str | None = ADMIN_TOKEN
) -> tuple[int, dict[str, Any]]:
    return await asyncio.get_running_loop().run_in_executor(
        CLIENTS, call, port, method, path, body, bearer
    )


async def serving(port: int, tok: str, ip: str) -> tuple[StandIn, asyncio.Task[None]]:
    stand_in = StandIn(await connect_instance(port, SECRET, tok, ip), pattern(1024))
    await stand_in.ready()
    return stand_in, asyncio.create_task(stand_in.serve())


async def closed_with(ws: ClientConnection, code: int, label: str, seconds: float = 30.0) -> None:
    async def closed() -> bool:
        return ws.protocol.close_rcvd is not None

    await eventually(f"{label}: close frame", closed, seconds)
    got = ws.protocol.close_rcvd
    expect(f"{label}: close code", got.code if got else None, code)


async def get(port: int, tok: str, rest: str = "/feed") -> tuple[int, dict[str, str]]:
    status, headers, _ = await request(port, "GET", listener(rest, tok))
    return status, headers


async def check_admin_access(port: int) -> None:
    for bearer in (None, "wrong", ADMIN_TOKEN[:-1]):
        expect(
            f"admin with {bearer!r}",
            (await admin(port, "GET", "/admin/v1/limits", None, bearer))[0],
            401,
        )
    status, body = await admin(port, "GET", "/admin/v1/limits")
    expect(
        "limits", (status, body["killSwitch"], body["dailyRequests"]), (200, False, DAILY_REQUESTS)
    )
    expect("health", (await admin(port, "GET", "/admin/v1/health"))[1]["status"], "ok")
    expect("metrics", (await admin(port, "GET", "/admin/v1/metrics"))[0], 200)
    expect("not an admin path", (await admin(port, "GET", "/admin/v2/limits"))[0], 404)


async def check_over_limit(port: int) -> None:
    tok = token(0x11)
    stand_in, task = await serving(port, tok, "203.0.113.11")
    for n in range(DAILY_REQUESTS):
        status, _ = await get(port, tok)
        expect(f"request {n + 1} of {DAILY_REQUESTS}", status, 200)
    await closed_with(stand_in.ws, 4002, "over the daily request limit")
    status, headers = await get(port, tok)
    expect("listener over the limit", (status, headers.get("x-culvert")), (429, "limited"))
    if not 0 < int(headers.get("retry-after", "0")) <= 86400:
        raise Failed(
            f"Retry-After is {headers.get('retry-after')!r}, not seconds to the daily reset"
        )
    status, headers = await refused(port, connect_headers(tok, "203.0.113.11"))
    expect("connect over the limit", (status, headers.get("x-culvert")), (429, "limited"))
    task.cancel()


def connect_headers(tok: str, ip: str) -> dict[str, str]:
    return {
        "X-Culvert-Protocol": "1",
        "X-Culvert-Token": tok,
        "X-Culvert-Secret": SECRET,
        "cf-connecting-ip": ip,
    }


async def check_ban_and_unban(port: int) -> None:
    tok = token(0x22)
    stand_in, task = await serving(port, tok, "203.0.113.22")
    expect("before the ban", (await get(port, tok))[0], 200)
    path = f"/admin/v1/bans/tokens/{hash_of(tok)}"
    status, body = await admin(port, "POST", path, {"reason": "abuse"})
    expect("ban", (status, body["notified"]), (200, 1))
    await closed_with(stand_in.ws, 4002, "banned")
    status, headers = await get(port, tok)
    expect("listener of a banned instance", (status, headers.get("x-culvert")), (429, "limited"))
    status, headers = await refused(port, connect_headers(tok, "203.0.113.22"))
    expect("connect of a banned instance", (status, headers.get("x-culvert")), (429, "limited"))
    task.cancel()
    expect("unban", (await admin(port, "DELETE", path))[0], 200)
    stand_in, task = await serving(port, tok, "203.0.113.22")
    expect("after the unban", (await get(port, tok))[0], 200)
    task.cancel()
    await stand_in.ws.close()


async def check_ban_from_url(port: int, server: DevServer) -> None:
    tok = token(0x33)
    stand_in, task = await serving(port, tok, "203.0.113.33")
    url = f"https://culvert.example.com/r/{tok}/0123456789abcdef?{KEY}"
    status, body = await admin(port, "POST", "/admin/v1/bans/from-url", {"url": url})
    expect("ban from a url", (status, body["hash"], body["notified"]), (200, hash_of(tok), 1))
    await closed_with(stand_in.ws, 4002, "banned from a url")
    task.cancel()
    rows = await asyncio.to_thread(server.sql, "SELECT kind, hash FROM bans")
    expect("the ban rows", rows, [{"kind": "token", "hash": hash_of(tok)}])
    everything = ""
    for table in ("instances", "bans", "usage", "relay_counters"):
        everything += json.dumps(await asyncio.to_thread(server.sql, f"SELECT * FROM {table}"))
    for secret in (tok, KEY.removeprefix("key="), "0123456789abcdef", url, SECRET):
        if secret in everything:
            raise Failed("a value from the reported address was stored in D1")
    status, _ = await admin(port, "POST", "/admin/v1/bans/from-url", {"url": "https://x/r/short"})
    expect("a url with no token", status, 422)


async def check_database_failure(port: int, server: DevServer) -> None:
    tok = token(0x44)
    stand_in, task = await serving(port, tok, "203.0.113.44")
    await asyncio.to_thread(server.sql, "ALTER TABLE instances RENAME TO instances_hidden")
    try:
        status, headers = await get(port, tok)
        expect("listener with no database table", (status, headers.get("x-culvert")), (503, None))
        expect("its Retry-After", headers.get("retry-after"), "30")
    finally:
        await asyncio.to_thread(server.sql, "ALTER TABLE instances_hidden RENAME TO instances")
    expect("listener once the table is back", (await get(port, tok))[0], 200)
    task.cancel()
    await stand_in.ws.close()


async def check_ban_network_of_instance(port: int) -> None:
    tok = token(0x99)
    stand_in, task = await serving(port, tok, "203.0.113.99")
    path = f"/admin/v1/bans/networks/from-instance/{hash_of(tok)}"
    status, body = await admin(port, "POST", path, {"reason": "abuse"})
    expect(
        "ban the network of an instance", (status, body["kind"], body["notified"]), (200, "ip", 1)
    )
    await closed_with(stand_in.ws, 4002, "its network was banned")
    status, headers = await refused(port, connect_headers(tok, "203.0.113.99"))
    expect("connect from the banned network", (status, headers.get("x-culvert")), (429, "limited"))
    lifted = await admin(port, "DELETE", f"/admin/v1/bans/networks/{body['hash']}")
    expect("lift the network ban", lifted[0], 200)
    unknown = f"/admin/v1/bans/networks/from-instance/{'0' * 64}"
    expect(
        "an unknown instance", await admin(port, "POST", unknown, {}), (404, {"error": "not_found"})
    )
    task.cancel()


async def check_registration_limit(port: int) -> None:
    ip = "203.0.113.77"
    kept = []
    for n in range(REGISTRATIONS_PER_IP):
        ws = await connect_instance(port, SECRET, token(0x40 + n), ip)
        await ws.recv()
        kept.append(ws)
    status, headers = await refused(port, connect_headers(token(0x4F), ip))
    expect("registration over the limit", (status, headers.get("x-culvert")), (429, "limited"))
    again = await connect_instance(port, SECRET, token(0x40), ip)
    await again.close()
    other = await connect_instance(port, SECRET, token(0x4F), "203.0.113.78")
    await other.close()
    for ws in kept:
        await ws.close()


async def check_expiry(port: int, server: DevServer) -> None:
    tok = token(0x55)
    ws = await connect_instance(port, SECRET, tok, "203.0.113.55")
    await ws.recv()
    started = time.monotonic()
    await ws.close()

    async def expired() -> bool:
        return (await get(port, tok))[0] == 410

    await eventually("idle expiry", expired, IDLE_EXPIRY_S + 6 * CHECK_INTERVAL_S + 20)
    elapsed = time.monotonic() - started
    status, headers = await refused(port, connect_headers(tok, "203.0.113.55"))
    expect("connect after expiry", (status, headers.get("x-culvert")), (410, "expired"))
    rows = await asyncio.to_thread(
        server.sql,
        f"SELECT tombstone, secret_hash FROM instances WHERE token_hash = '{hash_of(tok)}'",
    )
    expect("tombstone row", rows, [{"tombstone": 1, "secret_hash": "0" * 64}])
    if elapsed < IDLE_EXPIRY_S - 1:
        raise Failed(f"expired after {elapsed:.1f} s, before the idle period of {IDLE_EXPIRY_S} s")
    live = token(0x56)
    held = await connect_instance(port, SECRET, live, "203.0.113.56")
    await held.recv()
    await asyncio.sleep(IDLE_EXPIRY_S + 2 * CHECK_INTERVAL_S)
    row = f"SELECT tombstone FROM instances WHERE token_hash = '{hash_of(live)}'"
    expect(
        "a connected instance is not idle",
        await asyncio.to_thread(server.sql, row),
        [{"tombstone": 0}],
    )
    await asyncio.to_thread(
        server.sql, f"UPDATE instances SET tombstone = 1 WHERE token_hash = '{hash_of(live)}'"
    )
    await closed_with(held, 4004, "expired while connected", 3 * CHECK_INTERVAL_S + 10)


async def check_self_heal(port: int, server: DevServer) -> None:
    tok = token(0x66)
    stand_in, task = await serving(port, tok, "203.0.113.66")
    expect("before", (await get(port, tok))[0], 200)
    await asyncio.to_thread(
        server.sql, f"DELETE FROM instances WHERE token_hash = '{hash_of(tok)}'"
    )
    expect("row deleted, socket live", (await get(port, tok))[0], 404)

    async def healed() -> bool:
        return (await get(port, tok))[0] == 200

    await eventually("the daily check rewrites the row", healed, 3 * CHECK_INTERVAL_S + 10)
    task.cancel()
    await stand_in.ws.close()


async def check_usage_and_webhook(port: int, receiver: Receiver) -> None:
    async def flushed() -> bool:
        metrics = (await admin(port, "GET", "/admin/v1/metrics"))[1]
        return int(metrics["requests"]) >= CAP_WORKER_REQUESTS

    await eventually("usage flushed to D1", flushed, 6 * FLUSH_INTERVAL_S + 15)
    health = (await admin(port, "GET", "/admin/v1/health"))[1]
    if health["errorsToday"].get("limited", 0) < 1:
        raise Failed(f"error counts missing 'limited': {health['errorsToday']}")
    for _ in range(2):
        status, _, _ = await request(port, "GET", WEBHOOK_PATH)
        expect("hourly trigger", status, 200)
    await eventually("webhook delivered", lambda: _got(receiver), 20)
    await asyncio.sleep(1)
    events = [json.loads(body)["event"] for _, body in receiver.received]
    for headers, body in receiver.received:
        want = "sha256=" + hmac.new(WEBHOOK_SECRET.encode(), body, hashlib.sha256).hexdigest()
        expect("webhook signature", headers.get("x-minuspod-signature"), want)
        if not set(json.loads(body)) <= HOOK_KEYS | {
            "instances",
            "registrations_today",
            "threshold",
        }:
            raise Failed(f"unexpected webhook fields: {sorted(json.loads(body))}")
        if any(hash_of(token(n)) in body.decode() for n in (0x11, 0x22, 0x33)):
            raise Failed("a webhook carried an instance identifier")
    if "Relay Cap Reached" not in events:
        raise Failed(f"no cap event was sent: {events}")
    pairs = [
        (json.loads(body)["event"], json.loads(body).get("cap")) for _, body in receiver.received
    ]
    expect("each event once per day", len(pairs), len(set(pairs)))


async def _got(receiver: Receiver) -> bool:
    return bool(receiver.received)


async def run_operations(server: DevServer, receiver: Receiver) -> None:
    port = server.port
    checks: list[tuple[str, Callable[[], Awaitable[None]]]] = [
        ("admin access", lambda: check_admin_access(port)),
        ("over the daily limit", lambda: check_over_limit(port)),
        ("ban and unban", lambda: check_ban_and_unban(port)),
        ("ban from a url", lambda: check_ban_from_url(port, server)),
        ("database failure", lambda: check_database_failure(port, server)),
        ("ban the network of an instance", lambda: check_ban_network_of_instance(port)),
        ("registration limit", lambda: check_registration_limit(port)),
        ("expiry", lambda: check_expiry(port, server)),
        ("self-heal", lambda: check_self_heal(port, server)),
    ]
    for label, work in checks:
        try:
            await work()
        except (Failed, ConnectionClosed, OSError, TimeoutError) as exc:
            raise Failed(f"{label}: {type(exc).__name__}: {exc}") from exc
    try:
        await check_usage_and_webhook(port, receiver)
    except Failed as exc:
        raise Failed(f"usage and webhook: {exc}") from exc


def operations_vars(hook_port: int) -> list[str]:
    return [
        "ENVIRONMENT:smoke",
        f"ADMIN_TOKEN:{ADMIN_TOKEN}",
        f"IP_HASH_SECRET:{IP_SECRET}",
        f"WEBHOOK_URL:http://127.0.0.1:{hook_port}/hook",
        f"WEBHOOK_SECRET:{WEBHOOK_SECRET}",
        f"DAILY_REQUESTS:{DAILY_REQUESTS}",
        f"REGISTRATIONS_PER_IP_DAY:{REGISTRATIONS_PER_IP}",
        f"FLUSH_INTERVAL_S:{FLUSH_INTERVAL_S}",
        f"CHECK_INTERVAL_S:{CHECK_INTERVAL_S}",
        f"IDLE_EXPIRY_SECONDS:{IDLE_EXPIRY_S}",
        f"CAP_WORKER_REQUESTS:{CAP_WORKER_REQUESTS}",
    ]


async def check_unconfigured(server: DevServer) -> None:
    """Production without the IP hash secret refuses registration, and the admin routes are off."""
    port = server.port
    status, headers = await refused(port, connect_headers(token(0x77), "203.0.113.77"))
    expect("registration without the secret", (status, "x-culvert" in headers), (503, False))
    expect("admin routes are off", (await admin(port, "GET", "/admin/v1/limits"))[0], 404)
    expect(
        "not even with a token",
        (await admin(port, "GET", "/admin/v1/health", None, "x" * 40))[0],
        404,
    )
    expect("the relay is up", (await request(port, "GET", "/v1/health"))[0], 200)


async def check_kill_switch_runtime(server: DevServer) -> None:
    port = server.port
    tok = token(0x88)
    stand_in, task = await serving(port, tok, "203.0.113.88")
    expect("before the switch", (await get(port, tok))[0], 200)
    status, body = await admin(port, "PUT", "/admin/v1/limits/kill-switch", {"enabled": True})
    expect("switch on", (status, body["killSwitch"], body["killSwitchVar"]), (200, True, False))
    for label, tok_in_use in (("registered", tok), ("unknown", token(0x89))):
        status, headers = await get(port, tok_in_use)
        expect(f"{label} listener", (status, headers.get("x-culvert")), (429, "limited"))
        expect(f"{label} listener Retry-After", headers.get("retry-after"), "900")
    status, headers = await refused(port, connect_headers(token(0x8A), "203.0.113.138"))
    expect("connect with the switch", (status, headers.get("x-culvert")), (429, "limited"))
    expect("health still answers", (await request(port, "GET", "/v1/health"))[0], 200)
    status, body = await admin(port, "GET", "/admin/v1/limits")
    expect("limits", (status, body["killSwitchRuntime"], body["killSwitch"]), (200, True, True))
    if stand_in.ws.protocol.close_rcvd is not None:
        raise Failed("the switch closed a live socket")
    status, body = await admin(port, "PUT", "/admin/v1/limits/kill-switch", {"enabled": False})
    expect("switch off", (status, body["killSwitch"]), (200, False))
    expect("service restored", (await get(port, tok))[0], 200)
    task.cancel()
    await stand_in.ws.close()


async def check_kill_switch_var(server: DevServer) -> None:
    port = server.port
    status, headers = await get(port, token(0x88))
    expect("listener with the var", (status, headers.get("x-culvert")), (429, "limited"))
    status, headers = await refused(port, connect_headers(token(0x88), "203.0.113.88"))
    expect("connect with the var", (status, headers.get("x-culvert")), (429, "limited"))
    expect("health still answers", (await request(port, "GET", "/v1/health"))[0], 200)
    path = "/admin/v1/limits/kill-switch"
    status, body = await admin(port, "PUT", path, {"enabled": False})
    expect("a cleared flag", (status, body["killSwitch"], body["killSwitchVar"]), (200, True, True))
    expect("the var still wins", (await get(port, token(0x88)))[0], 429)


def phases() -> list[tuple[str, list[str], Any, float]]:
    """Name, vars and checks of the phases that need their own Worker settings."""
    return [
        (
            "unconfigured production",
            ["ENVIRONMENT:production", "ALLOW_HTTP:true", *blank_secrets()],
            check_unconfigured,
            90.0,
        ),
        (
            "kill switch set through the admin API",
            ["ENVIRONMENT:smoke", f"ADMIN_TOKEN:{ADMIN_TOKEN}", f"IP_HASH_SECRET:{IP_SECRET}"],
            check_kill_switch_runtime,
            90.0,
        ),
        (
            "kill switch var",
            [
                "ENVIRONMENT:smoke",
                "KILL_SWITCH:true",
                f"ADMIN_TOKEN:{ADMIN_TOKEN}",
                f"IP_HASH_SECRET:{IP_SECRET}",
            ],
            check_kill_switch_var,
            90.0,
        ),
    ]

"""Run the Worker locally under `pywrangler dev` with a stand-in instance and check the relay end to end."""

import argparse
import asyncio
import hashlib
import http.client
import json
import os
import re
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from collections.abc import Awaitable, Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed, InvalidStatus

from check_deploy_health import source_version
from redaction import scrub

ROOT = Path(__file__).resolve().parent.parent
CONTRACT_FILE = ROOT / "backend" / "app" / "contract.py"
D1_NAME = "culvert"
MIGRATE_SECONDS = 300.0
READY_SECONDS = 240.0
CHECK_SECONDS = 120.0
LOG_TAIL_LINES = 60
HEAD_TIMEOUT_S = 3
TOKEN = "a1b2c3d4" * 8
SECRET = "0f1e2d3c" * 8
OTHER_SECRET = "9a8b7c6d" * 8
UNKNOWN_TOKEN = "e7e7e7e7" * 8
CLIENT_IP = "203.0.113.7"
KEY = "key=feedc0defeedc0defeedc0defeedc0defeedc0defeedc0defeedc0defeedc0de"
MIB = 1024 * 1024
SECURITY = {
    "x-content-type-options": "nosniff",
    "content-security-policy": "default-src 'none'; sandbox",
}
MAX_STREAMS = 8
# The default pool is sized by core count and would starve the held requests on a small runner.
CLIENTS = ThreadPoolExecutor(max_workers=2 * MAX_STREAMS)
FORWARDED = {
    "range",
    "if-range",
    "if-none-match",
    "if-modified-since",
    "user-agent",
    "accept",
    "accept-encoding",
}


class Failed(Exception):
    """One check did not hold."""


def contract_version(path: Path = CONTRACT_FILE) -> str:
    match = re.search(r'^CONTRACT_VERSION\s*=\s*"([^"]+)"', path.read_text(), re.MULTILINE)
    if match is None:
        raise ValueError(f"no CONTRACT_VERSION in {path}")
    return match.group(1)


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port: int = sock.getsockname()[1]
        return port


def child_env() -> dict[str, str]:
    """The environment for local runs: no Cloudflare credentials, no wrangler telemetry."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("CLOUDFLARE_")}
    env["WRANGLER_SEND_METRICS"] = "false"
    return env


def run_cli(args: list[str], timeout: float) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        args, cwd=ROOT, env=child_env(), capture_output=True, text=True, timeout=timeout
    )


def wait_until_ready(proc: subprocess.Popen[bytes], base_url: str, timeout: float) -> str | None:
    """Return None once /v1/health answers, else why the server did not come up."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            return f"the dev server exited with code {proc.returncode}"
        try:
            with urllib.request.urlopen(base_url + "/v1/health", timeout=30):
                return None
        except urllib.error.HTTPError:
            return None
        except OSError:
            time.sleep(2.0)
    return f"no answer from /v1/health within {timeout:.0f} s"


def stop(proc: subprocess.Popen[bytes]) -> None:
    """Stop the dev server and every process it started, which share its session."""
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    try:
        proc.wait(timeout=15)
    except subprocess.TimeoutExpired:
        pass
    try:
        os.killpg(proc.pid, signal.SIGKILL)  # a child can outlive the parent that exited
    except ProcessLookupError:
        pass
    proc.wait(timeout=15)


def log_tail(path: Path) -> str:
    lines = path.read_text(errors="replace").splitlines()
    return scrub("\n".join(lines[-LOG_TAIL_LINES:]), literals=(TOKEN, SECRET, OTHER_SECRET))


Reply = tuple[int, dict[str, str], bytes]


def http_get(
    port: int,
    method: str,
    path: str,
    headers: dict[str, str] | None = None,
    read: int | None = None,
) -> Reply:
    """One request without redirects. `read` closes the connection after that many body bytes."""
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=60)
    try:
        conn.request(method, path, headers=headers or {})
        response = conn.getresponse()
        body = response.read() if read is None else response.read(read)
        return response.status, {k.lower(): v for k, v in response.getheaders()}, body
    finally:
        conn.close()


def partial_get(port: int, path: str) -> tuple[int, int, bool]:
    """GET and read to the end. Returns the status, the bytes received and whether the body broke off."""
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=60)
    received = 0
    try:
        conn.request("GET", path)
        response = conn.getresponse()
        try:
            while chunk := response.read(64 * 1024):
                received += len(chunk)
        except http.client.HTTPException, OSError:
            return response.status, received, True
        return response.status, received, received < int(response.getheader("content-length", 0))
    finally:
        conn.close()


def pattern(size: int) -> bytes:
    return hashlib.shake_256(b"culvert smoke").digest(size)


@dataclass
class StandIn:
    """A fake MinusPod instance: answers `req` frames the way the relay contract describes."""

    ws: ClientConnection
    audio: bytes
    window: int = 0
    chunk: int = 0
    requests: list[dict[str, Any]] = field(default_factory=list)
    cancelled: set[int] = field(default_factory=set)
    unacked: dict[int, int] = field(default_factory=dict)
    acks: asyncio.Condition = field(default_factory=asyncio.Condition)
    release: asyncio.Event = field(default_factory=asyncio.Event)

    async def ready(self) -> dict[str, Any]:
        frame: dict[str, Any] = json.loads(await asyncio.wait_for(self.ws.recv(), 30))
        self.window, self.chunk = frame["windowBytes"], frame["chunkBytes"]
        return frame

    async def serve(self) -> None:
        tasks: list[asyncio.Task[None]] = []
        try:
            async for message in self.ws:
                frame = json.loads(message)
                if frame["type"] == "req":
                    self.requests.append(frame)
                    tasks.append(asyncio.create_task(self.answer(frame)))
                elif frame["type"] == "ack":
                    async with self.acks:
                        self.unacked[frame["id"]] -= frame["bytes"]
                        self.acks.notify_all()
                elif frame["type"] == "cancel":
                    self.cancelled.add(frame["id"])
                    async with self.acks:
                        self.acks.notify_all()
        except ConnectionClosed:
            pass
        finally:
            for task in tasks:
                task.cancel()

    async def send_res(self, sid: int, status: int, headers: dict[str, str]) -> None:
        await self.ws.send(
            json.dumps({"type": "res", "id": sid, "status": status, "headers": headers})
        )

    async def send_body(self, sid: int, body: bytes, pause: float = 0.0) -> None:
        """Send a body in chunk-sized frames, waiting for acks as the flow-control rule says."""
        self.unacked[sid] = 0
        for start in range(0, len(body), self.chunk):
            piece = body[start : start + self.chunk]

            def has_room(size: int = len(piece)) -> bool:
                return self.unacked[sid] + size <= self.window or sid in self.cancelled

            async with self.acks:
                await self.acks.wait_for(has_room)
            if sid in self.cancelled:
                return
            self.unacked[sid] += len(piece)
            await self.ws.send(struct.pack(">I", sid) + piece)
            if pause:
                await asyncio.sleep(pause)
        await self.ws.send(json.dumps({"type": "end", "id": sid}))

    async def answer(self, frame: dict[str, Any]) -> None:
        sid, path, headers = frame["id"], frame["path"], frame["headers"]
        audio = self.audio
        if path == "/feed":
            body = b"<rss></rss>"
            await self.send_res(
                sid,
                200,
                {
                    "content-type": "application/rss+xml",
                    "content-length": str(len(body)),
                    "etag": '"a1"',
                    "cache-control": "max-age=300",
                    "set-cookie": "dropped=1",
                    "x-internal": "dropped",
                },
            )
            await self.send_body(sid, body)
        elif path == "/audio" and "range" in headers:
            first, _, last = headers["range"].removeprefix("bytes=").partition("-")
            part = audio[int(first) : int(last) + 1]
            await self.send_res(
                sid,
                206,
                {
                    "content-type": "audio/mpeg",
                    "content-range": f"bytes {first}-{last}/{len(audio)}",
                    "content-length": str(len(part)),
                    "accept-ranges": "bytes",
                },
            )
            await self.send_body(sid, part)
        elif path == "/audio":
            await self.send_res(
                sid,
                200,
                {
                    "content-type": "audio/mpeg",
                    "content-length": str(len(audio)),
                    "accept-ranges": "bytes",
                },
            )
            if frame["method"] == "HEAD":
                await self.ws.send(json.dumps({"type": "end", "id": sid}))
            else:
                await self.send_body(sid, audio)
        elif path == "/unchanged":
            await self.send_res(sid, 304, {"etag": '"a1"', "cache-control": "max-age=300"})
            await self.ws.send(json.dumps({"type": "end", "id": sid}))
        elif path == "/busy":
            await self.send_res(sid, 503, {"content-type": "text/plain", "retry-after": "120"})
            await self.send_body(sid, b"busy")
        elif path == "/broken":
            await self.ws.send(json.dumps({"type": "err", "code": "origin_error", "id": sid}))
        elif path == "/hold":
            await self.send_res(sid, 200, {"content-type": "text/plain", "content-length": "4"})
            await self.release.wait()
            await self.send_body(sid, b"held")
        elif path == "/slow":
            await self.send_res(
                sid, 200, {"content-type": "audio/mpeg", "content-length": str(len(audio))}
            )
            await self.send_body(sid, audio[: self.chunk])
            await asyncio.Event().wait()  # the rest never comes
        elif path == "/stream":
            await self.send_res(sid, 200, {"content-type": "audio/mpeg"})
            await self.send_body(sid, audio, pause=0.05)
        # any other path (such as /silent) is never answered


async def connect_instance(port: int, secret: str = SECRET) -> ClientConnection:
    headers = {"X-Culvert-Protocol": "1", "X-Culvert-Token": TOKEN, "X-Culvert-Secret": secret}
    return await connect(
        f"ws://127.0.0.1:{port}/v1/connect",
        additional_headers=headers,
        user_agent_header="MinusPod/0.0.0",
        open_timeout=30,
    )


async def refused(port: int, headers: dict[str, str]) -> tuple[int, dict[str, str]]:
    try:
        ws = await connect(
            f"ws://127.0.0.1:{port}/v1/connect",
            additional_headers=headers,
            user_agent_header="MinusPod/0.0.0",
        )
    except InvalidStatus as exc:
        return exc.response.status_code, {k.lower(): v for k, v in exc.response.headers.raw_items()}
    await ws.close()
    raise Failed("the connect was accepted")


def expect(label: str, got: object, want: object) -> None:
    if got != want:
        raise Failed(f"{label}: got {got!r}, expected {want!r}")


async def request(
    port: int,
    method: str,
    path: str,
    headers: dict[str, str] | None = None,
    read: int | None = None,
) -> Reply:
    try:
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(CLIENTS, http_get, port, method, path, headers, read)
    except TimeoutError as exc:
        raise Failed(f"{method} {path.replace(TOKEN, '<token>')} timed out") from exc


async def eventually(
    label: str, check: Callable[[], Awaitable[bool]], seconds: float = 20.0
) -> None:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if await check():
            return
        await asyncio.sleep(0.25)
    raise Failed(f"{label}: not true within {seconds:.0f} s")


def expect_secured(label: str, headers: dict[str, str]) -> None:
    got = {k: headers.get(k) for k in SECURITY}
    expect(f"{label} security headers", got, SECURITY)


def listener(rest: str) -> str:
    return f"/r/{TOKEN}{rest}?{KEY}"


async def check_worker_answers(port: int, version: str, contract: str) -> None:
    status, headers, body = await request(port, "GET", "/v1/health")
    health = json.loads(body)
    expect("/v1/health status", status, 200)
    expect("/v1/health body", (health["status"], health["version"]), ("ok", version))
    status, _, body = await request(port, "GET", "/v1/contract")
    doc = json.loads(body)
    expect("/v1/contract status", status, 200)
    expect("/v1/contract versions", (doc["contract"], doc["version"]), (contract, version))
    for path in ("/", "/nothing", "/r/zzz/x", f"/r/{TOKEN[:-1]}/x", f"/r/{TOKEN}", f"/r/{TOKEN}/"):
        status, headers, _ = await request(port, "GET", path)
        expect(f"GET {path[:20]}", (status, "x-culvert" in headers), (404, False))
    status, headers, _ = await request(port, "GET", listener("/feed"))
    expect("unknown token", status, 404)
    expect_secured("404", headers)
    status, _, _ = await request(port, "POST", listener("/feed"))
    expect("POST on a listener path", status, 405)


async def check_connect_refusals(port: int) -> None:
    base = {"X-Culvert-Protocol": "1", "X-Culvert-Token": TOKEN, "X-Culvert-Secret": SECRET}
    status, _ = await refused(port, {**base, "X-Culvert-Token": "abc"})
    expect("bad token", status, 400)
    status, headers = await refused(port, {**base, "X-Culvert-Protocol": "2"})
    expect("protocol", (status, headers.get("x-culvert")), (426, "protocol"))


async def check_registration(port: int, contract: str, audio: bytes) -> StandIn:
    first = await connect_instance(port)
    stand_in = StandIn(first, audio)
    ready = await stand_in.ready()
    expect("ready", ready, {
        "type": "ready", "protocol": 1, "contract": contract, "maxStreams": 8,
        "windowBytes": 4 * MIB, "chunkBytes": 256 * 1024, "idleExpiryDays": 90,
    })  # fmt: skip
    status, headers = await refused(port, {
        "X-Culvert-Protocol": "1", "X-Culvert-Token": TOKEN, "X-Culvert-Secret": OTHER_SECRET,
    })  # fmt: skip
    expect("wrong secret", (status, headers.get("x-culvert")), (401, "secret_rejected"))
    second = await connect_instance(port)

    async def close_frame_seen() -> bool:
        return first.protocol.close_rcvd is not None

    await eventually("close frame on the replaced socket", close_frame_seen, 10.0)
    close = first.protocol.close_rcvd
    expect("replaced socket close code", close.code if close else None, 4001)
    replacement = StandIn(second, audio)
    await replacement.ready()
    return replacement


async def check_relay(port: int, stand_in: StandIn, audio: bytes) -> dict[str, float]:
    sha = hashlib.sha256(audio).hexdigest()
    sent = {"cf-connecting-ip": CLIENT_IP, "cookie": "a=b", "user-agent": "ExampleApp/1.0"}
    status, headers, body = await request(port, "GET", listener("/feed"), sent)
    expect("feed", (status, body), (200, b"<rss></rss>"))
    expect_secured("200", headers)
    expect("feed headers", {k: headers.get(k) for k in ("content-type", "etag", "cache-control")}, {
        "content-type": "application/rss+xml", "etag": '"a1"', "cache-control": "max-age=300",
    })  # fmt: skip
    if "set-cookie" in headers or "x-internal" in headers or "x-culvert" in headers:
        raise Failed(f"feed: the relay passed a header outside the allowlist: {sorted(headers)}")
    req = stand_in.requests[-1]
    expect("req path and query", (req["path"], req["query"]), ("/feed", KEY))
    expect("req user agent", req["headers"]["user-agent"], "ExampleApp/1.0")
    outside = set(req["headers"]) - FORWARDED
    if outside:
        raise Failed(f"the req frame forwards headers outside the allowlist: {sorted(outside)}")
    expect("req clientIp", req["clientIp"], CLIENT_IP)
    if TOKEN in json.dumps(req):
        raise Failed("the req frame carries the route token")

    started = time.monotonic()
    status, headers, body = await request(port, "GET", listener("/audio"))
    elapsed = time.monotonic() - started
    expect("audio status", (status, len(body)), (200, len(audio)))
    expect("audio sha256", hashlib.sha256(body).hexdigest(), sha)
    expect("audio headers", headers.get("content-length"), str(len(audio)))

    status, headers, body = await request(port, "HEAD", listener("/audio"))
    expect("HEAD", (status, body, headers.get("content-length")), (200, b"", str(len(audio))))
    expect("HEAD req", stand_in.requests[-1]["method"], "HEAD")

    status, headers, body = await request(
        port, "GET", listener("/audio"), {"range": "bytes=100-299"}
    )
    expect("range", (status, body), (206, audio[100:300]))
    expect_secured("206", headers)
    expect("content-range", headers.get("content-range"), f"bytes 100-299/{len(audio)}")
    expect("range forwarded", stand_in.requests[-1]["headers"]["range"], "bytes=100-299")

    status, headers, body = await request(
        port, "GET", listener("/unchanged"), {"if-none-match": '"a1"'}
    )
    expect("304", (status, body, headers.get("etag")), (304, b"", '"a1"'))

    status, headers, body = await request(port, "GET", listener("/busy"))
    expect("origin 503", (status, body, headers.get("retry-after")), (503, b"busy", "120"))
    expect("origin 503 has no marker", "x-culvert" in headers, False)
    expect_secured("origin 503", headers)

    status, headers, _ = await request(port, "GET", listener("/broken"))
    expect("origin_error", (status, headers.get("x-culvert")), (502, "origin_error"))
    expect_secured("502", headers)

    status, headers, _ = await request(port, "GET", listener("/silent"))
    expect("timeout", (status, headers.get("x-culvert")), (504, "timeout"))
    expect_secured("504", headers)

    ids = [r["id"] for r in stand_in.requests]
    expect("stream ids rise from 1", ids, list(range(1, len(ids) + 1)))
    return {"seconds": elapsed, "mib": len(audio) / MIB}


async def check_stream_cap(port: int, stand_in: StandIn) -> None:
    held = [
        asyncio.create_task(request(port, "GET", listener("/hold"))) for _ in range(MAX_STREAMS)
    ]

    async def all_open() -> bool:
        return sum(r["path"] == "/hold" for r in stand_in.requests) == MAX_STREAMS

    await eventually("eight streams open", all_open)
    seen = len(stand_in.requests)
    status, headers, _ = await request(port, "GET", listener("/feed"))
    expect("ninth stream", (status, headers.get("x-culvert")), (429, "limited"))
    expect("ninth stream retry-after", headers.get("retry-after"), "5")
    expect_secured("429", headers)
    expect("no req frame for the refused stream", len(stand_in.requests), seen)
    stand_in.release.set()
    for reply_ in await asyncio.gather(*held):
        expect("held stream", (reply_[0], reply_[2]), (200, b"held"))
    status, _, body = await request(port, "GET", listener("/feed"))
    expect("stream after one ended", (status, body), (200, b"<rss></rss>"))


async def check_reconnect_during_stream(
    port: int, stand_in: StandIn, audio: bytes
) -> tuple[StandIn, asyncio.Task[None]]:
    old = asyncio.ensure_future(
        asyncio.get_running_loop().run_in_executor(CLIENTS, partial_get, port, listener("/slow"))
    )

    async def slow_started() -> bool:
        return any(r["path"] == "/slow" for r in stand_in.requests)

    await eventually("slow stream started", slow_started)
    reused = stand_in.requests[-1]["id"]
    replacement = StandIn(await connect_instance(port), audio)
    await replacement.ready()
    serving = asyncio.create_task(replacement.serve())
    status, got, broke = await asyncio.wait_for(old, 30)
    expect("old stream aborted", (status, got > 0, broke), (200, True, True))
    for _ in range(reused - 1):
        await request(port, "GET", listener("/feed"))
    status, headers, body = await request(port, "GET", listener("/audio"))
    expect("new stream id", replacement.requests[-1]["id"], reused)
    expect("new stream on the reused id", (status, len(body)), (200, len(audio)))
    expect("new stream bytes", hashlib.sha256(body).digest(), hashlib.sha256(audio).digest())
    expect("new stream was not cancelled", replacement.cancelled, set())
    return replacement, serving


async def check_cancel(port: int, stand_in: StandIn) -> None:
    status, _, body = await request(port, "GET", listener("/stream"), read=100_000)
    expect("stream status", (status, len(body) > 0), (200, True))
    sid = stand_in.requests[-1]["id"]

    async def cancelled() -> bool:
        return sid in stand_in.cancelled

    await eventually("cancel after the listener left", cancelled)


async def check_offline_and_tombstone(
    port: int, stand_in: StandIn, tombstone: Callable[[], None]
) -> None:
    await stand_in.ws.close()

    async def offline() -> bool:
        status, headers, _ = await request(port, "GET", listener("/feed"))
        return (status, headers.get("x-culvert"), headers.get("retry-after")) == (
            503,
            "offline",
            "300",
        )

    await eventually("503 offline after the socket closed", offline)
    _, headers, _ = await request(port, "GET", listener("/feed"))
    expect_secured("503", headers)
    await asyncio.to_thread(tombstone)
    status, headers, _ = await request(port, "GET", listener("/feed"))
    expect("tombstone", (status, headers.get("x-culvert")), (410, "expired"))


async def step[T](label: str, work: Awaitable[T]) -> T:
    """Run one check and name it in the failure."""
    try:
        return await work
    except Exception as exc:
        raise Failed(f"{label}: {type(exc).__name__}: {exc}") from exc


async def run_checks(port: int, state: Path, size_mib: int) -> dict[str, float]:
    audio = pattern(size_mib * MIB)
    await check_worker_answers(port, source_version(), contract_version())
    await check_connect_refusals(port)
    stand_in = await check_registration(port, contract_version(), audio)
    serving = asyncio.create_task(stand_in.serve())
    try:
        measured = await step("relay", check_relay(port, stand_in, audio))
        await step("stream cap", check_stream_cap(port, stand_in))
        await step("cancel", check_cancel(port, stand_in))
        reconnect = check_reconnect_during_stream(port, stand_in, audio)
        stand_in, serving = await step("reconnect during stream", reconnect)

        def tombstone() -> None:
            sql = "UPDATE instances SET tombstone = 1"
            done = run_cli(
                ["uv", "run", "pywrangler", "d1", "execute", D1_NAME, "--local", "--command", sql]
                + ["--persist-to", str(state)],
                MIGRATE_SECONDS,
            )
            if done.returncode:
                raise Failed(f"could not tombstone the row:\n{(done.stdout + done.stderr)[-1500:]}")

        await step("offline and tombstone", check_offline_and_tombstone(port, stand_in, tombstone))
    finally:
        serving.cancel()
    return measured


def smoke(size_mib: int) -> int:
    port = free_port()
    with tempfile.TemporaryDirectory(prefix="culvert-smoke-") as workdir:
        state = Path(workdir) / "state"
        log_path = Path(workdir) / "dev.log"
        migrate = run_cli(
            ["uv", "run", "pywrangler", "d1", "migrations", "apply", D1_NAME]
            + ["--local", "--persist-to", str(state)],
            MIGRATE_SECONDS,
        )
        if migrate.returncode:
            print(f"local migrations failed:\n{(migrate.stdout + migrate.stderr)[-2000:]}")
            return 1
        server_cmd = ["uv", "run", "pywrangler", "dev", "--ip", "127.0.0.1", "--port", str(port)]
        server_cmd += ["--persist-to", str(state), "--show-interactive-dev-session=false"]
        server_cmd += ["--var", f"RESPONSE_HEAD_TIMEOUT_S:{HEAD_TIMEOUT_S}", "ENVIRONMENT:smoke"]
        proc: subprocess.Popen[bytes] | None = None
        failure = ""
        measured: dict[str, float] = {}
        with log_path.open("wb") as log:
            try:
                proc = subprocess.Popen(
                    server_cmd,
                    cwd=ROOT,
                    env=child_env(),
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                )
                failure = wait_until_ready(proc, f"http://127.0.0.1:{port}", READY_SECONDS) or ""
                if not failure:
                    try:
                        measured = asyncio.run(
                            asyncio.wait_for(run_checks(port, state, size_mib), CHECK_SECONDS)
                        )
                    except Exception as exc:  # report any failure with the dev server log
                        failure = f"{type(exc).__name__}: {exc}"
            finally:
                if proc is not None:
                    stop(proc)
        if failure:
            print(f"Worker smoke test failed:\n  - {scrub(failure)}")
            print(f"--- last {LOG_TAIL_LINES} lines of the dev server log ---")
            print(log_tail(log_path))
            return 1
    rate = measured["mib"] / measured["seconds"]
    print(
        f"relayed {measured['mib']:.0f} MiB byte-identical in {measured['seconds']:.2f} s "
        f"({rate:.1f} MiB/s) through the local Worker"
    )
    print(f"Worker smoke test passed at version {source_version()}")
    return 0


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--size-mib", type=int, default=16, help="size of the relayed audio body")
    args = parser.parse_args(argv[1:])
    return smoke(args.size_mib)


if __name__ == "__main__":
    sys.exit(main(sys.argv))

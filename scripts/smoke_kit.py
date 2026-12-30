"""Shared parts of the local Worker smoke tests: stand-in instance, requests and helpers."""

import asyncio
import gzip
import hashlib
import http.client
import json
import os
import re
import signal
import socket
import struct
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from collections.abc import Awaitable, Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed, InvalidStatus

from redaction import scrub

ROOT = Path(__file__).resolve().parent.parent
CONTRACT_FILE = ROOT / "backend" / "app" / "contract.py"
D1_NAME = "culvert"
MIGRATE_SECONDS = 300.0
READY_SECONDS = 240.0
CHECK_SECONDS = 120.0
OPERATIONS_SECONDS = 240.0
LOG_TAIL_LINES = 60
HEAD_TIMEOUT_S = 3
STALL_TIMEOUT_S = 3
HEARTBEAT_INTERVAL_S = 2
HEARTBEAT_STALE_AFTER_S = 6
TOKEN = "a1b2c3d4" * 8
SECRET = "0f1e2d3c" * 8
OTHER_SECRET = "9a8b7c6d" * 8
NEW_SECRET = "5e4d3c2b" * 8
UNKNOWN_TOKEN = "e7e7e7e7" * 8
CLIENT_IP = "203.0.113.7"
CONNECT_IP = "203.0.113.50"
LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}
KEY = "key=feedc0defeedc0defeedc0defeedc0defeedc0defeedc0defeedc0defeedc0de"
MIB = 1024 * 1024
SECURITY = {
    "x-content-type-options": "nosniff",
    "content-security-policy": "default-src 'none'; sandbox",
}
MAX_STREAMS = 8
LISTENER_RCVBUF = 8192
BLOCK_ROTATION_SQL = (
    "CREATE TRIGGER block_rotation BEFORE UPDATE OF secret_hash ON instances "
    "BEGIN SELECT RAISE(ABORT, 'rotation blocked'); END"
)
ALLOW_ROTATION_SQL = "DROP TRIGGER block_rotation"
TOMBSTONE_SQL = "UPDATE instances SET tombstone = 1"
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
    return scrub(
        "\n".join(lines[-LOG_TAIL_LINES:]), literals=(TOKEN, SECRET, OTHER_SECRET, NEW_SECRET)
    )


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


ENCODED_FEED = (
    b"<rss><channel>" + b"<item><title>Example episode</title></item>" * 200 + b"</channel></rss>"
)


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
    peak_unacked: dict[int, int] = field(default_factory=dict)
    errors: list[dict[str, Any]] = field(default_factory=list)
    control: asyncio.Queue[dict[str, Any]] = field(default_factory=asyncio.Queue)
    acks: asyncio.Condition = field(default_factory=asyncio.Condition)
    release: asyncio.Event = field(default_factory=asyncio.Event)
    heartbeat: dict[str, Any] | None = None
    pongs: int = 0
    large: bytes | None = None
    packed: bytes | None = None

    async def ready(self) -> dict[str, Any]:
        frame: dict[str, Any] = json.loads(await asyncio.wait_for(self.ws.recv(), 30))
        self.window, self.chunk = frame["windowBytes"], frame["chunkBytes"]
        self.heartbeat = frame.get("heartbeat")
        return frame

    async def serve(self) -> None:
        tasks: list[asyncio.Task[None]] = []
        try:
            async for message in self.ws:
                if message == "pong":
                    self.pongs += 1
                    continue
                frame = json.loads(message)
                if frame["type"] == "req":
                    self.requests.append(frame)
                    tasks.append(asyncio.create_task(self.answer(frame)))
                elif frame["type"] == "ack":
                    async with self.acks:
                        self.unacked[frame["id"]] = (
                            self.unacked.get(frame["id"], 0) - frame["bytes"]
                        )
                        self.acks.notify_all()
                elif frame["type"] == "cancel":
                    self.cancelled.add(frame["id"])
                    async with self.acks:
                        self.acks.notify_all()
                elif frame["type"] == "err":
                    self.errors.append(frame)
                    if "id" not in frame:
                        self.control.put_nowait(frame)
                elif frame["type"] == "rotated":
                    self.control.put_nowait(frame)
        except ConnectionClosed:
            pass
        finally:
            for task in tasks:
                task.cancel()

    async def send_res(self, sid: int, status: int, headers: dict[str, str]) -> None:
        await self.ws.send(
            json.dumps({"type": "res", "id": sid, "status": status, "headers": headers})
        )

    async def send_piece(self, sid: int, piece: bytes) -> bool:
        """Send one binary frame once the window has room. False when the stream was cancelled."""

        def has_room() -> bool:
            return self.unacked[sid] + len(piece) <= self.window or sid in self.cancelled

        async with self.acks:
            await self.acks.wait_for(has_room)
        if sid in self.cancelled:
            return False
        self.unacked[sid] += len(piece)
        self.peak_unacked[sid] = max(self.peak_unacked.get(sid, 0), self.unacked[sid])
        await self.ws.send(struct.pack(">I", sid) + piece)
        return True

    async def send_body(self, sid: int, body: bytes, pause: float = 0.0) -> None:
        """Send a body in chunk-sized frames, waiting for acks as the flow-control rule says."""
        self.unacked[sid] = 0
        for start in range(0, len(body), self.chunk):
            if not await self.send_piece(sid, body[start : start + self.chunk]):
                return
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
        elif path == "/encoded":
            body, encoded = ENCODED_FEED, "gzip" in headers.get("accept-encoding", "")
            if encoded:
                body = gzip.compress(body, mtime=0)
            res = {"content-type": "application/rss+xml", "content-length": str(len(body))}
            await self.send_res(sid, 200, {**res, "content-encoding": "gzip"} if encoded else res)
            await self.send_body(sid, body)
        elif path == "/unchanged":
            await self.send_res(sid, 304, {"etag": '"a1"', "cache-control": "max-age=300"})
            await self.ws.send(json.dumps({"type": "end", "id": sid}))
        elif path == "/redirect":
            await self.send_res(sid, 302, {"location": "https://example.com/moved?k=1"})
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
        elif path == "/endless":
            await self.send_res(sid, 200, {"content-type": "audio/mpeg"})
            self.unacked[sid] = 0
            while await self.send_piece(sid, audio[: self.chunk]):
                pass
        elif path == "/overrun":
            await self.send_res(sid, 200, {"content-type": "audio/mpeg"})
            piece = struct.pack(">I", sid) + bytes(self.chunk)
            for _ in range(4 * self.window // self.chunk):  # ignores the window on purpose
                await self.ws.send(piece)
        elif path == "/encoded-large":
            body = self.packed = self.packed or gzip.compress(audio[: 2 * MIB], mtime=0)
            res = {"content-type": "audio/mpeg", "content-length": str(len(body))}
            await self.send_res(sid, 200, {**res, "content-encoding": "gzip"})
            await self.send_body(sid, body)
        elif path == "/fails":
            await self.send_res(sid, 200, {"content-type": "audio/mpeg"})
            self.unacked[sid] = 0
            await self.send_piece(sid, audio[:1024])
            await self.ws.send(json.dumps({"type": "err", "code": "origin_error", "id": sid}))
        elif path == "/large":
            body = self.large = (
                self.large or (audio * (32 * MIB // max(len(audio), 1) + 1))[: 32 * MIB]
            )
            await self.send_res(
                sid, 200, {"content-type": "audio/mpeg", "content-length": str(len(body))}
            )
            await self.send_body(sid, body)
        elif path == "/stream":
            await self.send_res(sid, 200, {"content-type": "audio/mpeg"})
            await self.send_body(sid, audio, pause=0.05)
        # any other path (such as /silent) is never answered


async def connect_relay(
    ws_base: str, secret: str = SECRET, token: str = TOKEN, ip: str = CONNECT_IP
) -> ClientConnection:
    """Open the instance socket on a relay at `ws_base` (a ws:// or wss:// URL)."""
    headers = {
        "X-Culvert-Protocol": "1",
        "X-Culvert-Token": token,
        "X-Culvert-Secret": secret,
    }
    # Cloudflare's edge answers 403 (error 1000) to a client that sends this header itself.
    if urlsplit(ws_base).hostname in LOCAL_HOSTS:
        headers["cf-connecting-ip"] = ip
    return await connect(
        f"{ws_base}/v1/connect",
        additional_headers=headers,
        user_agent_header="MinusPod/0.0.0",
        open_timeout=30,
    )


async def connect_instance(
    port: int, secret: str = SECRET, token: str = TOKEN, ip: str = CONNECT_IP
) -> ClientConnection:
    return await connect_relay(f"ws://127.0.0.1:{port}", secret, token, ip)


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


def listener(rest: str, token: str = TOKEN) -> str:
    return f"/r/{token}{rest}?{KEY}"


class DevServer:
    """A local Worker under `pywrangler dev` with a fresh local D1, stopped on exit."""

    def __init__(self, workdir: Path, env_vars: list[str], flags: list[str] | None = None) -> None:
        self.state = workdir / "state"
        self.log_path = workdir / "dev.log"
        self.env_vars = env_vars
        self.flags = flags or []
        self.port = free_port()
        self.proc: subprocess.Popen[bytes] | None = None

    def start(self) -> str:
        """Migrate and start. Returns why it did not come up, or an empty string."""
        migrate = run_cli(
            ["uv", "run", "pywrangler", "d1", "migrations", "apply", D1_NAME]
            + ["--local", "--persist-to", str(self.state)],
            MIGRATE_SECONDS,
        )
        if migrate.returncode:
            return f"local migrations failed:\n{(migrate.stdout + migrate.stderr)[-2000:]}"
        cmd = ["uv", "run", "pywrangler", "dev", "--ip", "127.0.0.1", "--port", str(self.port)]
        cmd += ["--persist-to", str(self.state), "--show-interactive-dev-session=false"]
        cmd += [*self.flags, "--var", *self.env_vars]
        with self.log_path.open("wb") as log:
            self.proc = subprocess.Popen(
                cmd,
                cwd=ROOT,
                env=child_env(),
                stdout=log,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        return wait_until_ready(self.proc, f"http://127.0.0.1:{self.port}", READY_SECONDS) or ""

    def stop(self) -> None:
        if self.proc is not None:
            stop(self.proc)

    def sql(self, statement: str) -> list[dict[str, Any]]:
        """Run one statement on the local D1 and return its rows."""
        done = run_cli(
            ["uv", "run", "pywrangler", "d1", "execute", D1_NAME, "--local", "--json"]
            + ["--command", statement, "--persist-to", str(self.state)],
            MIGRATE_SECONDS,
        )
        if done.returncode:
            raise Failed(
                f"could not run {statement[:40]!r}:\n{(done.stdout + done.stderr)[-1500:]}"
            )
        found = done.stdout[done.stdout.index("[\n") :]
        rows: list[dict[str, Any]] = json.loads(found)[0].get("results", [])
        return rows


def run_phase[T](
    label: str,
    env_vars: list[str],
    checks: Callable[[DevServer], Awaitable[T]],
    seconds: float,
    flags: list[str] | None = None,
) -> tuple[T | None, str]:
    """Boot a local Worker with the vars, run the checks against it and stop it. Returns the result
    and a failure message, which is empty when the checks passed."""
    with tempfile.TemporaryDirectory(prefix="culvert-smoke-") as workdir:
        server = DevServer(Path(workdir), env_vars, flags)
        failure = ""
        result: T | None = None
        try:
            failure = server.start()
            if not failure:
                try:
                    result = asyncio.run(asyncio.wait_for(checks(server), seconds))
                except Exception as exc:  # report any failure with the dev server log
                    failure = f"{type(exc).__name__}: {exc}"
        finally:
            server.stop()
        if failure:
            tail = log_tail(server.log_path) if server.log_path.exists() else ""
            failure = (
                f"{label}: {scrub(failure)}\n--- last {LOG_TAIL_LINES} lines of its dev server log ---\n"
                + tail
            )
        return result, failure

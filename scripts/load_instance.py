"""Register stand-in instances on a relay, drive listener requests at them and report latency.

The stand-in is the one in smoke_kit. A remote relay is refused unless --i-own-this-relay is given.
Registrations have no unregister path: they stay until idle expiry (IDLE_EXPIRY_DAYS).
"""

import argparse
import asyncio
import contextlib
import http.client
import json
import math
import secrets
import sys
import time
from collections import Counter
from collections.abc import Iterable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from redaction import scrub
from smoke_kit import (
    KEY,
    MIB,
    DevServer,
    Failed,
    StandIn,
    connect_relay,
    pattern,
    run_phase,
)
from smoke_operations import IP_SECRET

LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}
REGISTRATIONS_PER_IP_DAY = 5  # the relay's default; a remote run cannot register more
FEED_BYTES = len(b"<rss></rss>")
READ_CHUNK = 64 * 1024
REQUEST_TIMEOUT_S = 60
SELF_TEST_SECONDS = 150.0


@dataclass
class Sample:
    status: int
    marker: str
    seconds: float
    ttfb: float
    size: int
    error: str


def percentile(values: Sequence[float], q: float) -> float:
    """Linear interpolation between closest ranks, 0.0 for no values."""
    if not values:
        return 0.0
    ordered = sorted(values)
    rank = (len(ordered) - 1) * q / 100
    low, high = math.floor(rank), math.ceil(rank)
    return ordered[low] + (ordered[high] - ordered[low]) * (rank - low)


def spread(values: Sequence[float]) -> dict[str, float]:
    return {
        "p50": percentile(values, 50),
        "p95": percentile(values, 95),
        "p99": percentile(values, 99),
        "max": max(values, default=0.0),
    }


def answered(samples: Iterable[Sample]) -> list[Sample]:
    return [s for s in samples if not s.error and s.status < 400]


def summarize(
    samples: list[Sample],
    wake: list[Sample],
    close_codes: dict[int, int],
    duration: float,
    instances: int,
) -> dict[str, Any]:
    good = answered(samples)
    total_bytes = sum(s.size for s in samples)
    return {
        "instances": instances,
        "durationSeconds": duration,
        "requests": len(samples),
        "requestsPerSecond": len(samples) / duration,
        "bytes": total_bytes,
        "throughputMiBPerSecond": total_bytes / duration / MIB,
        "statuses": dict(
            sorted(Counter("transport" if s.error else str(s.status) for s in samples).items())
        ),
        "markers": dict(sorted(Counter(s.marker for s in samples if s.marker).items())),
        "transportErrors": dict(sorted(Counter(s.error for s in samples if s.error).items())),
        "closeCodes": {str(k): v for k, v in sorted(close_codes.items())},
        "latencySeconds": spread([s.seconds for s in good]),
        "ttfbSeconds": spread([s.ttfb for s in good]),
        "wake": (
            {
                "count": len(wake),
                "latencySeconds": spread([s.seconds for s in wake]),
                "ttfbSeconds": spread([s.ttfb for s in wake]),
                "statuses": dict(sorted(Counter(s.error or str(s.status) for s in wake).items())),
            }
            if wake
            else None
        ),
    }


def format_table(out: dict[str, Any]) -> str:
    def row(label: str, stats: dict[str, float]) -> str:
        cells = "  ".join(f"{stats[k] * 1000:9.1f}" for k in ("p50", "p95", "p99", "max"))
        return f"{label:<22}{cells}"

    lines = [
        f"{out['requests']} requests over {out['durationSeconds']:.1f} s on {out['instances']} "
        f"instance(s): {out['requestsPerSecond']:.2f} req/s, "
        f"{out['throughputMiBPerSecond']:.2f} MiB/s",
        f"{'milliseconds':<22}{'p50':>9}  {'p95':>9}  {'p99':>9}  {'max':>9}",
        row("latency", out["latencySeconds"]),
        row("time to first byte", out["ttfbSeconds"]),
    ]
    if out["wake"]:
        wake = out["wake"]
        lines.append(row(f"wake first byte x{wake['count']}", wake["ttfbSeconds"]))
        lines.append(row(f"wake latency x{wake['count']}", wake["latencySeconds"]))
    lines.append(f"statuses: {out['statuses']}")
    lines.append(f"x-culvert markers: {out['markers'] or 'none'}")
    if out["transportErrors"]:
        lines.append(f"transport errors: {out['transportErrors']}")
    lines.append(f"websocket close codes seen: {out['closeCodes'] or 'none'}")
    return "\n".join(lines)


def is_local(base_url: str) -> bool:
    return urlsplit(base_url).hostname in LOCAL_HOSTS


def positive(kind: type[int] | type[float]) -> Any:
    def parse(text: str) -> Any:
        value = kind(text)
        if value <= 0:
            raise argparse.ArgumentTypeError("must be above zero")
        return value

    return parse


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base_url", nargs="?", help="relay base URL, such as http://127.0.0.1:8787")
    parser.add_argument("--instances", type=positive(int), default=1, help="stand-ins to register")
    parser.add_argument(
        "--listeners", type=positive(int), default=2, help="concurrent listeners per instance"
    )
    parser.add_argument(
        "--size-mib", type=int, default=1, help="audio body size, 0 for feed polls only"
    )
    parser.add_argument("--duration", type=positive(float), default=10, help="load seconds")
    parser.add_argument(
        "--rate", type=positive(float), default=2.0, help="requests per second, all listeners"
    )
    parser.add_argument(
        "--idle-seconds",
        type=float,
        default=20,
        help="idle time before the wake request, 0 to skip it",
    )
    parser.add_argument("--i-own-this-relay", action="store_true", help="allow a non-local relay")
    parser.add_argument("--self-test", action="store_true", help="run against a local dev Worker")
    args = parser.parse_args(argv)
    if args.self_test == bool(args.base_url):
        parser.error("give a base URL or --self-test, not both and not neither")
    if args.size_mib < 0 or args.idle_seconds < 0:
        parser.error("--size-mib and --idle-seconds cannot be negative")
    if args.base_url:
        try:
            parts = urlsplit(args.base_url.rstrip("/"))
            _ = parts.port
        except ValueError:
            parser.error("the base URL is not valid")
        if parts.scheme not in ("http", "https") or not parts.hostname:
            parser.error("the base URL must be http:// or https:// with a host")
        args.base_url = f"{parts.scheme}://{parts.netloc}{parts.path}"
        if not is_local(args.base_url):
            if not args.i_own_this_relay:
                parser.error("refusing a non-local relay without --i-own-this-relay")
            if args.instances > REGISTRATIONS_PER_IP_DAY:
                parser.error(
                    f"a relay allows {REGISTRATIONS_PER_IP_DAY} registrations per network a day"
                )
    return args


class Pacer:
    """Spaces request starts so all listeners together stay at `rate` per second."""

    def __init__(self, rate: float) -> None:
        self.interval = 1 / rate
        self.next = 0.0
        self.lock = asyncio.Lock()

    async def wait(self) -> None:
        async with self.lock:
            now = time.monotonic()
            start = max(now, self.next)
            self.next = start + self.interval
        await asyncio.sleep(start - now)


def fetch(base_url: str, path: str, expected: int) -> Sample:
    """One blocking GET. Never raises: a failure comes back as a sample with `error` set."""
    parts = urlsplit(base_url)
    cls = http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection
    started = time.perf_counter()
    ttfb, size, status, marker, error = 0.0, 0, 0, "", ""
    conn = cls(parts.hostname or "", parts.port, timeout=REQUEST_TIMEOUT_S)
    try:
        conn.request("GET", path, headers={"user-agent": "culvert-load/1"})
        response = conn.getresponse()
        ttfb = time.perf_counter() - started
        status, marker = response.status, response.getheader("x-culvert") or ""
        while chunk := response.read(READ_CHUNK):
            size += len(chunk)
        if status == 200 and size != expected:
            error = "short_body"
    except Exception as exc:  # any transport failure is data for the report
        error = type(exc).__name__
    finally:
        conn.close()
    return Sample(status, marker, time.perf_counter() - started, ttfb, size, error)


def listener_path(token: str, rest: str) -> str:
    return f"/r/{token}{rest}?{KEY}"


async def run_load(args: argparse.Namespace) -> dict[str, Any]:
    base_url: str = args.base_url
    ws_base = "ws" + base_url[len("http") :]
    audio = pattern(args.size_mib * MIB)
    tokens = [secrets.token_hex(32) for _ in range(args.instances)]
    secs = [secrets.token_hex(32) for _ in range(args.instances)]
    stand_ins: list[StandIn] = []
    serving: list[asyncio.Task[None]] = []
    pool = ThreadPoolExecutor(max_workers=args.instances * args.listeners + 1)
    try:
        for i, (token, secret) in enumerate(zip(tokens, secs, strict=True)):
            try:
                ws = await connect_relay(ws_base, secret, token, f"203.0.113.{10 + i}")
            except Exception as exc:
                status = getattr(getattr(exc, "response", None), "status_code", "")
                raise Failed(
                    f"registering instance {i + 1} failed: {type(exc).__name__} {status}".strip()
                ) from None
            stand_in = StandIn(ws, audio)
            await stand_in.ready()
            stand_ins.append(stand_in)
            serving.append(asyncio.create_task(stand_in.serve()))

        samples: list[Sample] = []
        wake: list[Sample] = []
        pacer = Pacer(args.rate)
        loop = asyncio.get_running_loop()
        plan = [("/feed", FEED_BYTES)] + ([("/audio", len(audio))] if audio else [])

        async def one(token: str, rest: str, expected: int) -> Sample:
            path = listener_path(token, rest)
            return await loop.run_in_executor(pool, fetch, base_url, path, expected)

        async def listen(token: str, offset: int, until: float) -> None:
            turn = offset
            while time.monotonic() < until:
                await pacer.wait()
                if time.monotonic() >= until:
                    return
                rest, expected = plan[turn % len(plan)]
                turn += 1
                samples.append(await one(token, rest, expected))

        started = time.monotonic()
        until = started + args.duration
        await asyncio.gather(*(listen(t, n, until) for t in tokens for n in range(args.listeners)))
        duration = time.monotonic() - started

        if args.idle_seconds:
            await asyncio.sleep(args.idle_seconds)
            for token in tokens:
                wake.append(await one(token, "/feed", FEED_BYTES))

        close_codes: Counter[int] = Counter(
            s.ws.protocol.close_rcvd.code for s in stand_ins if s.ws.protocol.close_rcvd
        )
        out = summarize(samples, wake, dict(close_codes), duration, args.instances)
        out["cleanup"] = (
            f"{args.instances} registration(s) have no unregister path and stay until idle expiry"
        )
        return out
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
        for task in serving:
            task.cancel()
        for stand_in in stand_ins:
            with contextlib.suppress(Exception):
                await stand_in.ws.close()


def report(out: dict[str, Any]) -> None:
    print(format_table(out))
    print(f"note: {out['cleanup']}")
    print(json.dumps(out, indent=2))


def self_test() -> int:
    """Run a short load against a local dev Worker. Returns 1 when any request failed."""
    env_vars = [
        "ENVIRONMENT:smoke",
        f"IP_HASH_SECRET:{IP_SECRET}",
        "ADMIN_TOKEN:",
        "REGISTRATIONS_PER_IP_DAY:100",
    ]

    async def checks(server: DevServer) -> dict[str, Any]:
        args = parse_args(
            [f"http://127.0.0.1:{server.port}", "--instances", "2", "--duration", "6"]
            + ["--rate", "4", "--idle-seconds", "12"]
        )
        out = await run_load(args)
        bad = {k: v for k, v in out["statuses"].items() if k != "200"}
        if out["requests"] < 8 or bad or out["bytes"] <= 0:
            raise Failed(f"load self-test: {out['requests']} requests, not 200: {bad}")
        if not out["wake"] or out["wake"]["statuses"] != {"200": 2}:
            raise Failed(f"load self-test: wake requests {out['wake']}")
        return out

    out, failure = run_phase("load", env_vars, checks, SELF_TEST_SECONDS)
    if failure or out is None:
        print(f"Load self-test failed:\n  - {failure}")
        return 1
    print(format_table(out))
    print("load self-test passed against a local Worker")
    return 0


def main(argv: list[str]) -> int:
    args = parse_args(argv[1:])
    if args.self_test:
        return self_test()
    if not is_local(args.base_url):
        expected = int(args.duration * args.rate) + args.instances
        print(
            f"about {expected} listener requests and {args.instances} registrations "
            f"against {urlsplit(args.base_url).scheme}://relay (daily free caps apply)",
            file=sys.stderr,
        )
    try:
        out = asyncio.run(run_load(args))
    except Failed as exc:
        print(f"load run failed: {scrub(str(exc))}", file=sys.stderr)
        return 1
    report(out)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))

"""Run the Worker locally under `pywrangler dev` with a stand-in instance and check the relay end to end."""

import argparse
import asyncio
import gzip
import hashlib
import json
import socket
import sys
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from check_deploy_health import source_version
from load_instance import self_test as load_self_test
from smoke_kit import (
    ALLOW_ROTATION_SQL,
    BLOCK_ROTATION_SQL,
    CHECK_SECONDS,
    CLIENT_IP,
    CLIENTS,
    D1_NAME,
    ENCODED_FEED,
    FORWARDED,
    HEAD_TIMEOUT_S,
    HEARTBEAT_INTERVAL_S,
    HEARTBEAT_STALE_AFTER_S,
    KEY,
    LISTENER_RCVBUF,
    MAX_STREAMS,
    MIB,
    MIGRATE_SECONDS,
    NEW_SECRET,
    OPERATIONS_SECONDS,
    OTHER_SECRET,
    SECRET,
    STALL_TIMEOUT_S,
    TOKEN,
    TOMBSTONE_SQL,
    DevServer,
    Failed,
    StandIn,
    connect_instance,
    contract_version,
    eventually,
    expect,
    expect_secured,
    listener,
    partial_get,
    pattern,
    refused,
    request,
    run_cli,
    run_phase,
)
from smoke_operations import IP_SECRET, Receiver, operations_vars, phases, run_operations


async def check_worker_answers(port: int, version: str, contract: str) -> None:
    status, headers, body = await request(port, "GET", "/v1/health")
    health = json.loads(body)
    expect("/v1/health status", status, 200)
    expect("/v1/health body", (health["status"], health["version"]), ("ok", version))
    status, _, body = await request(port, "GET", "/v1/contract")
    doc = json.loads(body)
    expect("/v1/contract status", status, 200)
    expect("/v1/contract versions", (doc["contract"], doc["version"]), (contract, version))
    for path in ("/add", "/add?x=1"):
        status, headers, body = await request(port, "GET", path)
        expect(f"GET {path} status", status, 200)
        expect(f"GET {path} headers", (
            headers.get("content-type"), headers.get("cache-control"), headers.get("referrer-policy"),
            "default-src 'none'" in headers.get("content-security-policy", ""),
            "script-src 'sha256-" in headers.get("content-security-policy", ""),
        ), ("text/html; charset=utf-8", "no-store", "no-referrer", True, True))  # fmt: skip
        expect(f"GET {path} body", b"<h1>Add this podcast</h1>" in body, True)
    for path in ("/", "/nothing", "/r/zzz/x", f"/r/{TOKEN[:-1]}/x", f"/r/{TOKEN}", f"/r/{TOKEN}/"):
        status, headers, _ = await request(port, "GET", path)
        expect(f"GET {path[:20]}", (status, "x-culvert" in headers), (404, False))
    status, headers, _ = await request(port, "GET", listener("/feed"))
    expect("unknown token", (status, headers.get("x-culvert")), (404, "unknown_token"))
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
        "heartbeat": {"intervalSeconds": HEARTBEAT_INTERVAL_S},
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

    before = len(stand_in.requests)
    status, headers, body = await request(
        port, "GET", listener("/feed"), {"user-agent": "x" * 65536}
    )
    expect("oversized request", (status, body, len(stand_in.requests)), (400, b"", before))
    expect("oversized request cache", headers.get("cache-control"), "no-store")

    status, headers, body = await request(
        port, "GET", listener("/encoded"), {"accept-encoding": "gzip"}
    )
    expect("encoded status", (status, headers.get("content-encoding")), (200, "gzip"))
    expect("encoded body gunzips once", gzip.decompress(body), ENCODED_FEED)
    expect("encoded req", stand_in.requests[-1]["headers"].get("accept-encoding"), "gzip")

    status, headers, body = await request(port, "GET", listener("/encoded"))
    expect("plain feed", (status, headers.get("content-encoding"), body), (200, None, ENCODED_FEED))
    # the http.client listener always sends identity when it sets nothing, and the app sees that
    expect("plain req", stand_in.requests[-1]["headers"].get("accept-encoding"), "identity")

    started = time.monotonic()
    status, headers, body = await request(port, "GET", listener("/audio"))
    elapsed = time.monotonic() - started
    expect("audio status", (status, len(body)), (200, len(audio)))
    expect("audio sha256", hashlib.sha256(body).hexdigest(), sha)
    expect("audio headers", headers.get("content-length"), str(len(audio)))

    # A watched body is piped by the Worker: the gzip bytes and the length must pass through as sent.
    packed = gzip.compress(audio[: 2 * MIB], mtime=0)
    status, headers, body = await request(
        port, "GET", listener("/encoded-large"), {"accept-encoding": "gzip"}
    )
    expect("watched gzip status", (status, headers.get("content-encoding")), (200, "gzip"))
    expect("watched gzip length", headers.get("content-length"), str(len(packed)))
    expect("watched gzip bytes", body == packed, True)
    if "x-culvert-stream" in headers:
        raise Failed("the internal stream header reached the listener")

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

    status, headers, body = await request(port, "GET", listener("/redirect"))
    expect(
        "redirect",
        (status, body, headers.get("location")),
        (302, b"", "https://example.com/moved?k=1"),
    )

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
    held_ids = {r["id"] for r in stand_in.requests[-MAX_STREAMS:]}

    async def all_cancelled() -> bool:
        return held_ids <= stand_in.cancelled

    await eventually("cancel for every idle stream", all_cancelled, 4 * STALL_TIMEOUT_S + 10)
    for reply_ in await asyncio.gather(*held, return_exceptions=True):
        if not isinstance(reply_, Exception):
            raise Failed("a stream the app left idle ended cleanly instead of being aborted")
    stand_in.release.set()
    status, _, body = await request(port, "GET", listener("/feed"))
    expect("stream after the idle streams ended", (status, body), (200, b"<rss></rss>"))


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
    silent = asyncio.create_task(request(port, "GET", listener("/silent")))
    seen = len(stand_in.requests)

    async def silent_open() -> bool:
        return len(stand_in.requests) > seen

    await eventually("request waiting for a response", silent_open)
    await stand_in.ws.close()
    status, headers, _ = await silent
    expect("socket dropped before res", (status, headers.get("x-culvert")), (503, "offline"))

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


async def check_heartbeat(
    port: int, stand_in: StandIn, audio: bytes
) -> tuple[StandIn, asyncio.Task[None]]:
    """A client that never pinged is not judged, a pinging one is, and a silent one is dropped at once."""
    expect("heartbeat in ready", stand_in.heartbeat, {"intervalSeconds": HEARTBEAT_INTERVAL_S})
    await asyncio.sleep(HEARTBEAT_STALE_AFTER_S + 1)
    status, _, body = await request(port, "GET", listener("/feed"))
    expect("never pinged, older than the stale limit", (status, body), (200, b"<rss></rss>"))
    await stand_in.ws.send("ping")

    async def ponged() -> bool:
        return stand_in.pongs == 1

    await eventually("pong for a ping", ponged)
    seen = len(stand_in.requests)
    await asyncio.sleep(HEARTBEAT_STALE_AFTER_S + 1)
    started = time.monotonic()
    status, headers, _ = await request(port, "GET", listener("/feed"))
    waited = time.monotonic() - started
    expect("silent socket", (status, headers.get("x-culvert")), (503, "offline"))
    expect("silent socket retry-after", headers.get("retry-after"), "300")
    expect_secured("silent socket", headers)
    if waited >= HEAD_TIMEOUT_S:
        raise Failed(f"silent socket answered after {waited:.1f} s, not at once")
    expect("no req frame for the silent socket", len(stand_in.requests), seen)

    async def closed() -> bool:
        return stand_in.ws.protocol.close_rcvd is not None

    await eventually("close frame on the silent socket", closed, 10.0)
    close = stand_in.ws.protocol.close_rcvd
    expect("silent socket close code", close.code if close else None, 4005)
    status, headers, _ = await request(port, "GET", listener("/feed"))
    expect("second request", (status, headers.get("x-culvert")), (503, "offline"))
    fresh = StandIn(await connect_instance(port), audio)
    await fresh.ready()
    serving = asyncio.create_task(fresh.serve())
    status, _, body = await request(port, "GET", listener("/feed"))
    expect("reconnected socket", (status, body), (200, b"<rss></rss>"))
    return fresh, serving


@dataclass
class RawListener:
    """A listener on a raw socket with a small receive buffer, so the Worker feels backpressure."""

    reader: asyncio.StreamReader
    writer: asyncio.StreamWriter
    status: int
    headers: dict[str, str]
    first: bytes

    async def read_to_end(self, seconds: float = 30.0) -> bytes:
        """Everything until the connection ends. A reset ends it like a close does."""
        chunks = [self.first]
        try:
            while chunk := await asyncio.wait_for(self.reader.read(256 * 1024), seconds):
                chunks.append(chunk)
        except ConnectionError:
            pass
        return b"".join(chunks)

    def close(self) -> None:
        self.writer.close()


async def open_listener(port: int, path: str) -> RawListener:
    sock = socket.socket()
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, LISTENER_RCVBUF)
    sock.setblocking(False)
    await asyncio.get_running_loop().sock_connect(sock, ("127.0.0.1", port))
    reader, writer = await asyncio.open_connection(sock=sock, limit=64 * 1024)
    writer.write(f"GET {path} HTTP/1.1\r\nHost: culvert\r\nConnection: close\r\n\r\n".encode())
    head, _, first = (await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 30)).partition(
        b"\r\n\r\n"
    )
    lines = head.decode("latin-1").split("\r\n")
    headers = {k.lower(): v.strip() for k, _, v in (line.partition(":") for line in lines[1:])}
    return RawListener(reader, writer, int(lines[0].split()[1]), headers, first)


async def check_window_enforced(port: int, stand_in: StandIn) -> None:
    listener_ = await open_listener(port, listener("/overrun"))
    expect("overrun status", listener_.status, 200)
    sid = stand_in.requests[-1]["id"]

    async def exceeded() -> bool:
        return any(e.get("id") == sid and e["code"] == "window_exceeded" for e in stand_in.errors)

    await eventually("err window_exceeded", exceeded)
    await asyncio.sleep(1.0)  # the rest of the burst lands and must be dropped silently
    codes = [e["code"] for e in stand_in.errors if e.get("id") == sid]
    expect("errors for the overrunning stream", codes, ["window_exceeded"])
    received = await listener_.read_to_end()
    if received.endswith(b"0\r\n\r\n"):
        raise Failed("the overrun response ended cleanly instead of being aborted")
    listener_.close()
    status, _, body = await request(port, "GET", listener("/feed"))
    expect("stream after the overrun", (status, body), (200, b"<rss></rss>"))


async def check_slow_listener(port: int, stand_in: StandIn, audio: bytes) -> float:
    listener_ = await open_listener(port, listener("/audio"))
    sid = stand_in.requests[-1]["id"]
    digest = hashlib.sha256(listener_.first)
    got = len(listener_.first)
    for turn in range(40):  # pauses stay under the stall timeout, so progress however slow is kept
        chunk = await asyncio.wait_for(listener_.reader.read(256 * 1024), 30)
        digest.update(chunk)
        got += len(chunk)
        await asyncio.sleep(STALL_TIMEOUT_S / 2 if turn % 10 == 0 else 0.05)
    rest = await listener_.read_to_end()
    digest.update(rest)
    got += len(rest)
    listener_.close()
    expect("slow listener bytes", got, len(audio))
    expect("slow listener sha256", digest.hexdigest(), hashlib.sha256(audio).hexdigest())
    expect("slow listener was not cancelled", sid in stand_in.cancelled, False)
    peak = stand_in.peak_unacked[sid]
    if not 0 < peak <= stand_in.window:
        raise Failed(f"unacknowledged bytes peaked at {peak}, window is {stand_in.window}")
    return peak / MIB


async def check_stalled_listeners(port: int, stand_in: StandIn) -> float:
    started = time.monotonic()
    held = [await open_listener(port, listener("/endless")) for _ in range(MAX_STREAMS)]
    sids = {r["id"] for r in stand_in.requests[-MAX_STREAMS:]}

    async def all_cancelled() -> bool:
        return sids <= stand_in.cancelled

    await eventually("cancel for every stalled stream", all_cancelled, 4 * STALL_TIMEOUT_S + 10)
    elapsed = time.monotonic() - started
    if elapsed < STALL_TIMEOUT_S:
        raise Failed(f"streams were cancelled after {elapsed:.1f} s, before the stall timeout")
    for one in held:
        if (await one.read_to_end(10.0)).endswith(b"0\r\n\r\n"):
            raise Failed("a stalled response ended cleanly instead of being aborted")
        one.close()
    status, _, body = await request(port, "GET", listener("/feed"))
    expect("slot after the stalled streams ended", (status, body), (200, b"<rss></rss>"))
    return elapsed


async def check_stalled_large_body(port: int, stand_in: StandIn) -> None:
    """A listener that stops reading a large sized body: the stream is cancelled and the body cut."""
    stalled = await open_listener(port, listener("/large"))
    expect("large body status", stalled.status, 200)
    expect("large body length", stalled.headers.get("content-length"), str(32 * MIB))
    sid = stand_in.requests[-1]["id"]

    async def cancelled() -> bool:
        return sid in stand_in.cancelled

    await eventually("cancel for the stalled large body", cancelled, 4 * STALL_TIMEOUT_S + 10)
    status, _, body = await request(port, "GET", listener("/feed"))
    expect("request while the large body is stalled", (status, body), (200, b"<rss></rss>"))
    received = await stalled.read_to_end(10.0)
    if len(received) >= 32 * MIB:
        raise Failed("a stalled large body was delivered in full instead of being cut")
    stalled.close()


async def check_failed_unsized_body(port: int, stand_in: StandIn) -> None:
    """An unsized body that fails right after its head is never delivered as a clean complete body."""
    failing = await open_listener(port, listener("/fails"))
    expect("failing body status", failing.status, 200)
    received = await failing.read_to_end(10.0)
    if received.endswith(b"0\r\n\r\n"):
        raise Failed("a body that failed after its head ended cleanly")
    failing.close()
    status, _, body = await request(port, "GET", listener("/feed"))
    expect("request after the failed body", (status, body), (200, b"<rss></rss>"))


async def rotate_on(stand_in: StandIn, secret: str) -> dict[str, Any]:
    await stand_in.ws.send(json.dumps({"type": "rotate", "secret": secret}))
    return await asyncio.wait_for(stand_in.control.get(), 20)


async def takeover(
    port: int, audio: bytes, secret: str, old: StandIn
) -> tuple[StandIn, asyncio.Task[None]]:
    """Connect again, which closes the old socket with 4001, and serve on the new one."""
    fresh = StandIn(await connect_instance(port, secret), audio)
    await fresh.ready()

    async def replaced() -> bool:
        return old.ws.protocol.close_rcvd is not None

    await eventually("the old socket is closed", replaced, 10.0)
    close = old.ws.protocol.close_rcvd
    expect("replaced socket close code", close.code if close else None, 4001)
    return fresh, asyncio.create_task(fresh.serve())


async def check_rotation(
    port: int, stand_in: StandIn, audio: bytes, sql: Callable[[str], None]
) -> tuple[StandIn, asyncio.Task[None]]:
    await asyncio.to_thread(sql, BLOCK_ROTATION_SQL)
    failed = await rotate_on(stand_in, NEW_SECRET)
    expect("rotation with D1 refusing the write", failed, {"type": "err", "code": "rotate_failed"})
    await asyncio.wait_for(await stand_in.ws.ping(), 10)  # the socket stays open
    base = {"X-Culvert-Protocol": "1", "X-Culvert-Token": TOKEN}
    status, _ = await refused(port, {**base, "X-Culvert-Secret": NEW_SECRET})
    expect("new secret after a failed rotation", status, 401)
    await asyncio.to_thread(sql, ALLOW_ROTATION_SQL)

    silent_before = sum(r["path"] == "/silent" for r in stand_in.requests)
    silent = asyncio.create_task(request(port, "GET", listener("/silent")))

    async def silent_open() -> bool:
        return sum(r["path"] == "/silent" for r in stand_in.requests) > silent_before

    await eventually("request waiting for a response", silent_open)
    expect("rotation", await rotate_on(stand_in, NEW_SECRET), {"type": "rotated"})
    status, headers = await refused(port, {**base, "X-Culvert-Secret": SECRET})
    expect(
        "old secret after rotation", (status, headers.get("x-culvert")), (401, "secret_rejected")
    )
    renewed, serving = await takeover(port, audio, NEW_SECRET, stand_in)
    status, headers, _ = await silent
    expect("replaced before res", (status, headers.get("x-culvert")), (503, "offline"))
    expect("rotate back", await rotate_on(renewed, SECRET), {"type": "rotated"})
    serving.cancel()
    return await takeover(port, audio, SECRET, renewed)


async def check_malformed_frames(port: int, chunk: int) -> None:
    cases: list[tuple[str, str | bytes]] = [
        ("not json", "not json"),
        ("wrong type", json.dumps({"type": "res", "id": "1", "status": 200, "headers": {}})),
        ("missing field", json.dumps({"type": "end"})),
        ("rotate without a secret", json.dumps({"type": "rotate"})),
        ("empty binary", b""),
        ("binary with one byte", b"\x00"),
        ("binary with a partial id", b"\x00\x00\x00"),
        ("binary under five bytes", b"\x00\x00\x00\x01"),
        ("binary over the chunk", b"\x00\x00\x00\x01" + bytes(chunk + 1)),
    ]
    for label, message in cases:
        ws = await connect_instance(port)
        await asyncio.wait_for(ws.recv(), 10)
        await ws.send(message)
        reply = json.loads(await asyncio.wait_for(ws.recv(), 10))
        expect(f"{label}: reply", reply, {"type": "err", "code": "bad_frame"})
        await asyncio.wait_for(ws.wait_closed(), 10)
        expect(f"{label}: close code", ws.close_code, 4003)
    ws = await connect_instance(port)
    await asyncio.wait_for(ws.recv(), 10)
    await ws.send(json.dumps({"type": "future", "id": 1, "extra": [1]}))
    await ws.send(json.dumps({"type": "end", "id": 99, "extra": 1}))
    reply = json.loads(await asyncio.wait_for(ws.recv(), 10))
    expect(
        "unknown type ignored, unknown id answered",
        reply,
        {"type": "err", "code": "unknown_id", "id": 99},
    )
    await ws.send(b"\x00\x00\x00\x4d" + b"x")
    reply = json.loads(await asyncio.wait_for(ws.recv(), 10))
    expect("binary for an unknown id", reply, {"type": "err", "code": "unknown_id", "id": 77})
    await ws.close()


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

    def sql(statement: str) -> None:
        done = run_cli(
            ["uv", "run", "pywrangler", "d1", "execute", D1_NAME, "--local", "--command", statement]
            + ["--persist-to", str(state)],
            MIGRATE_SECONDS,
        )
        if done.returncode:
            raise Failed(
                f"could not run {statement[:40]!r}:\n{(done.stdout + done.stderr)[-1500:]}"
            )

    try:
        measured = await step("relay", check_relay(port, stand_in, audio))
        await step("stream cap", check_stream_cap(port, stand_in))
        await step("window enforcement", check_window_enforced(port, stand_in))
        measured["peak_mib"] = await step(
            "slow listener", check_slow_listener(port, stand_in, audio)
        )
        measured["stall_s"] = await step(
            "stalled listeners", check_stalled_listeners(port, stand_in)
        )
        await step("stalled large body", check_stalled_large_body(port, stand_in))
        await step("failed unsized body", check_failed_unsized_body(port, stand_in))
        await step("cancel", check_cancel(port, stand_in))
        reconnect = check_reconnect_during_stream(port, stand_in, audio)
        stand_in, serving = await step("reconnect during stream", reconnect)
        stand_in, serving = await step("rotation", check_rotation(port, stand_in, audio, sql))
        await step("malformed frames", check_malformed_frames(port, stand_in.chunk))
        stand_in, serving = await step("takeover", takeover(port, audio, SECRET, stand_in))
        stand_in, serving = await step("heartbeat", check_heartbeat(port, stand_in, audio))
        offline = check_offline_and_tombstone(port, stand_in, lambda: sql(TOMBSTONE_SQL))
        await step("offline and tombstone", offline)
    finally:
        serving.cancel()
    return measured


def smoke(size_mib: int) -> int:
    started = time.monotonic()
    main_vars = [
        f"RESPONSE_HEAD_TIMEOUT_S:{HEAD_TIMEOUT_S}",
        f"STALL_TIMEOUT_S:{STALL_TIMEOUT_S}",
        f"HEARTBEAT_INTERVAL_S:{HEARTBEAT_INTERVAL_S}",
        f"HEARTBEAT_STALE_AFTER_S:{HEARTBEAT_STALE_AFTER_S}",
        "ENVIRONMENT:smoke",
        f"IP_HASH_SECRET:{IP_SECRET}",
        "ADMIN_TOKEN:",
    ]

    async def relay(server: DevServer) -> dict[str, float]:
        return await run_checks(server.port, server.state, size_mib)

    measured, failure = run_phase("relay", main_vars, relay, CHECK_SECONDS)
    if failure or measured is None:
        print(f"Worker smoke test failed:\n  - {failure}")
        return 1
    with Receiver() as receiver:

        async def operations(server: DevServer) -> None:
            await run_operations(server, receiver)

        _, failure = run_phase(
            "operations",
            operations_vars(receiver.port),
            operations,
            OPERATIONS_SECONDS,
            ["--test-scheduled"],
        )
    for name, env_vars, checks, seconds in phases():
        if failure:
            break
        _, failure = run_phase(name, env_vars, checks, seconds)
    if failure:
        print(f"Worker smoke test failed:\n  - {failure}")
        return 1
    if load_self_test():
        print("Worker smoke test failed: the load script self-test did not pass")
        return 1
    rate = measured["mib"] / measured["seconds"]
    print(
        f"slow listener: peak {measured['peak_mib']:.2f} MiB unacknowledged of a 4 MiB window; "
        f"stalled streams cancelled after {measured['stall_s']:.1f} s (timeout {STALL_TIMEOUT_S} s)"
    )
    print(
        f"relayed {measured['mib']:.0f} MiB byte-identical in {measured['seconds']:.2f} s "
        f"({rate:.1f} MiB/s) through the local Worker"
    )
    print(
        "operations: limits, bans, expiry, self-heal, admin and webhooks checked on a local Worker"
    )
    print(
        f"Worker smoke test passed at version {source_version()} in {time.monotonic() - started:.0f} s"
    )
    return 0


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--size-mib", type=int, default=16, help="size of the relayed audio body")
    args = parser.parse_args(argv[1:])
    return smoke(args.size_mib)


if __name__ == "__main__":
    sys.exit(main(sys.argv))

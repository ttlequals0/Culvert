"""Statistics, argument handling and output of scripts/load_instance.py."""

import asyncio
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any

import pytest

import load_instance as li


def sample(
    seconds: float = 0.1,
    status: int = 200,
    marker: str = "",
    ttfb: float = 0.05,
    size: int = 11,
    error: str = "",
) -> li.Sample:
    return li.Sample(status, marker, seconds, ttfb, size, error)


def test_percentile_interpolates_between_ranks() -> None:
    values = [1.0, 2.0, 3.0, 4.0]
    assert li.percentile(values, 0) == 1.0
    assert li.percentile(values, 50) == 2.5
    assert li.percentile(values, 100) == 4.0
    assert li.percentile([7.0], 99) == 7.0
    assert li.percentile([], 50) == 0.0


def test_summary_counts_statuses_markers_and_errors() -> None:
    samples = [
        sample(0.1),
        sample(0.3),
        sample(0.0, status=503, marker="offline", size=0),
        sample(0.0, status=429, marker="limited", size=0),
        sample(0.0, status=0, error="TimeoutError", size=0),
    ]
    out = li.summarize(samples, [], {4001: 1}, duration=2.0, instances=1)
    assert out["requests"] == 5
    assert out["statuses"] == {"200": 2, "429": 1, "503": 1, "transport": 1}
    assert out["markers"] == {"limited": 1, "offline": 1}
    assert out["transportErrors"] == {"TimeoutError": 1}
    assert out["closeCodes"] == {"4001": 1}
    assert out["latencySeconds"]["p50"] == pytest.approx(0.2)
    assert out["bytes"] == 22
    assert out["throughputMiBPerSecond"] == pytest.approx(22 / 2.0 / 1024 / 1024)
    assert out["requestsPerSecond"] == pytest.approx(2.5)


def test_latency_percentiles_use_successful_requests_only() -> None:
    samples = [sample(1.0 + i) for i in range(10)] + [sample(0.0, status=503, marker="offline")]
    out = li.summarize(samples, [], {}, duration=1.0, instances=1)
    assert out["latencySeconds"]["p50"] == pytest.approx(5.5)
    assert out["latencySeconds"]["p99"] == pytest.approx(9.91)
    assert out["ttfbSeconds"]["p50"] == pytest.approx(0.05)


def test_wake_samples_are_reported_apart_from_the_load() -> None:
    wake = [sample(0.9, ttfb=0.8), sample(0.5, ttfb=0.4)]
    out = li.summarize([sample()], wake, {}, duration=1.0, instances=2)
    assert out["wake"]["count"] == 2
    assert out["wake"]["ttfbSeconds"]["max"] == pytest.approx(0.8)
    assert out["requests"] == 1
    assert li.summarize([sample()], [], {}, duration=1.0, instances=1)["wake"] is None


def test_the_text_table_has_the_headline_numbers_and_the_json_parses() -> None:
    out = li.summarize([sample(), sample(0.2)], [sample(0.6, ttfb=0.5)], {}, 1.0, 1)
    table = li.format_table(out)
    for word in ("p50", "p95", "p99", "first byte", "wake", "MiB/s"):
        assert word in table
    assert json.loads(json.dumps(out)) == out


def test_local_hosts_are_recognised() -> None:
    assert li.is_local("http://127.0.0.1:8787")
    assert li.is_local("http://localhost:8787/")
    assert li.is_local("http://[::1]:8787")
    assert not li.is_local("https://relay.example.com")
    assert not li.is_local("http://127.0.0.1.example.com")
    assert not li.is_local("http://localhost@evil.example")
    assert not li.is_local("http://localhost.:8787")
    assert not li.is_local("http://127.0.0.1.:8787")
    assert not li.is_local("http://[::2]:8787")


@pytest.mark.parametrize(
    "url", ["http://", "http://127.0.0.1:port", "ftp://127.0.0.1", "127.0.0.1"]
)
def test_a_malformed_base_url_is_refused(url: str) -> None:
    with pytest.raises(SystemExit):
        li.parse_args([url])


def test_the_scheme_is_normalised_so_the_socket_url_is_valid() -> None:
    assert li.parse_args(["HTTP://127.0.0.1:8787"]).base_url == "http://127.0.0.1:8787"


def test_defaults_are_conservative() -> None:
    args = li.parse_args(["http://127.0.0.1:8787"])
    assert (args.instances, args.listeners) == (1, 2)
    assert args.size_mib == 1 and args.duration == 10 and args.rate == 2.0
    assert args.idle_seconds == 20


def test_a_remote_relay_needs_the_ownership_flag() -> None:
    with pytest.raises(SystemExit):
        li.parse_args(["https://relay.example.com"])
    args = li.parse_args(["https://relay.example.com", "--i-own-this-relay"])
    assert args.base_url == "https://relay.example.com"


def test_a_base_url_or_self_test_is_required_and_not_both() -> None:
    with pytest.raises(SystemExit):
        li.parse_args([])
    with pytest.raises(SystemExit):
        li.parse_args(["http://127.0.0.1:1", "--self-test"])
    assert li.parse_args(["--self-test"]).self_test


@pytest.mark.parametrize(
    "flags",
    [["--instances", "0"], ["--listeners", "0"], ["--rate", "0"], ["--duration", "0"]],
)
def test_nonsense_numbers_are_refused(flags: list[str]) -> None:
    with pytest.raises(SystemExit):
        li.parse_args(["http://127.0.0.1:1", *flags])


def test_a_remote_run_is_held_to_the_registration_limit() -> None:
    with pytest.raises(SystemExit):
        li.parse_args(["https://relay.example.com", "--i-own-this-relay", "--instances", "6"])


def test_the_pacer_bounds_the_rate_across_all_tasks() -> None:
    async def work() -> float:
        pacer = li.Pacer(rate=50.0)
        started = time.monotonic()
        await asyncio.gather(*(pacer.wait() for _ in range(10)))
        return time.monotonic() - started

    assert asyncio.run(work()) >= 9 / 50.0 - 0.005


class Origin(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        if "/busy" in self.path:
            self.send_response(503)
            self.send_header("x-culvert", "offline")
            self.send_header("content-length", "0")
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("content-length", "5")
        self.end_headers()
        self.wfile.write(b"12345")

    def log_message(self, *args: Any) -> None:
        return


def test_fetch_reads_status_marker_size_and_flags_a_short_body() -> None:
    server = HTTPServer(("127.0.0.1", 0), Origin)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        ok = li.fetch(base, "/x/feed", 5)
        assert (ok.status, ok.size, ok.error) == (200, 5, "")
        assert 0 < ok.ttfb <= ok.seconds
        assert li.fetch(base, "/x/feed", 9).error == "short_body"
        busy = li.fetch(base, "/x/busy", 0)
        assert (busy.status, busy.marker) == (503, "offline")
    finally:
        server.shutdown()
        server.server_close()
    gone = li.fetch(base, "/x/feed", 5)
    assert gone.status == 0 and gone.error

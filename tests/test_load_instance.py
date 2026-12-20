"""Statistics, argument handling and output of scripts/load_instance.py."""

import json
import threading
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
    return li.Sample("/feed", status, marker, seconds, ttfb, size, error)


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


def test_an_error_message_never_carries_an_identity() -> None:
    token, secret = "ab" * 32, "cd" * 32
    text = li.clean(f"failed {token} {secret} /r/{token}/feed", [token, secret])
    assert token not in text and secret not in text


def test_the_pacer_spaces_requests() -> None:
    pacer = li.Pacer(rate=4.0)
    assert pacer.interval == 0.25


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
        assert (ok.status, ok.size, ok.error, ok.path) == (200, 5, "", "/feed")
        assert 0 < ok.ttfb <= ok.seconds
        assert li.fetch(base, "/x/feed", 9).error == "short_body"
        busy = li.fetch(base, "/x/busy", 0)
        assert (busy.status, busy.marker) == (503, "offline")
    finally:
        server.shutdown()
        server.server_close()
    gone = li.fetch(base, "/x/feed", 5)
    assert gone.status == 0 and gone.error

import base64
import json
import re
from pathlib import Path
from typing import Any

import pytest

from app.contract import (
    CONNECT_HEADERS,
    CONTRACT_VERSION,
    FORWARDED_HEADERS,
    HEX64,
    RETURNED_HEADERS,
    UPGRADE_STATUSES,
    CloseCode,
    ErrorCode,
    FrameType,
    XCulvert,
    validate_frame,
    validate_transcript,
)

ROOT = Path(__file__).resolve().parent.parent
CONTRACT = ROOT / "contract"
FIXTURES = CONTRACT / "fixtures"

Doc = dict[str, Any]

UPGRADE_X_CULVERT = {
    101: None,
    400: None,
    401: "secret_rejected",
    410: "expired",
    426: "protocol",
    429: "limited",
}

REQUIRED_FIXTURES = {
    "connect_first",
    "connect_known",
    "connect_bad_secret",
    "connect_expired",
    "connect_protocol",
    "connect_limited",
    "connect_replaced",
    "get_feed",
    "head_feed",
    "get_range",
    "get_not_modified",
    "get_origin_503",
    "get_redirect",
    "cancel",
    "rotate_ok",
    "rotate_failed",
    "two_streams",
    "window",
    "err_unknown_id",
    "origin_error",
    "listener_unknown_token",
    "listener_expired",
    "listener_offline",
    "listener_limited",
    "listener_unavailable",
    "listener_timeout",
    "listener_method",
}


def load(path: Path) -> Doc:
    doc: Doc = json.loads(path.read_text())
    return doc


def index_entries() -> list[Doc]:
    entries: list[Doc] = load(FIXTURES / "index.json")["fixtures"]
    return entries


def all_fixtures() -> dict[str, Doc]:
    return {e["name"]: load(FIXTURES / e["file"]) for e in index_entries()}


FIXTURE_NAMES = [e["name"] for e in index_entries()]


def test_versions_agree() -> None:
    readme = (CONTRACT / "README.md").read_text()
    stated = re.findall(r"^Current contract version: (\S+)$", readme, re.MULTILINE)
    assert stated == [CONTRACT_VERSION]
    assert load(CONTRACT / "openapi.json")["info"]["version"] == CONTRACT_VERSION
    assert load(FIXTURES / "index.json")["contract"] == CONTRACT_VERSION
    for name, doc in all_fixtures().items():
        assert doc["contract"] == CONTRACT_VERSION, name


def test_index_matches_files() -> None:
    entries = index_entries()
    assert len({e["name"] for e in entries}) == len(entries)
    assert REQUIRED_FIXTURES <= {e["name"] for e in entries}
    listed = {e["file"] for e in entries}
    on_disk = {p.name for p in FIXTURES.glob("*.json")} - {"index.json"}
    assert listed == on_disk
    for e in entries:
        assert set(e) == {"name", "file", "description"}
        assert e["file"] == f"{e['name']}.json"
        assert e["description"]
        assert load(FIXTURES / e["file"])["name"] == e["name"]


@pytest.mark.parametrize("name", FIXTURE_NAMES)
def test_fixture_format(name: str) -> None:
    doc = load(FIXTURES / f"{name}.json")
    assert validate_transcript(doc) == []
    assert (
        doc["description"] == next(e for e in index_entries() if e["name"] == name)["description"]
    )


def test_validators_reject_bad_input() -> None:
    assert validate_frame({"type": "nope"})
    assert validate_frame({"type": "ack", "id": True, "bytes": 1})
    assert validate_frame({"type": "ack", "id": 0, "bytes": 1})
    assert validate_frame({"type": "err", "code": "made_up"})
    assert validate_frame({"type": "rotate", "secret": "ABC"})
    assert validate_frame({"type": "end", "id": 1, "extra": "ignored"}) == []
    bad = {"name": "x", "contract": "0.1.0", "description": "d", "steps": [{"kind": "text"}]}
    assert validate_transcript(bad)


def used_frames(docs: dict[str, Doc]) -> list[Doc]:
    return [s["frame"] for d in docs.values() for s in d["steps"] if s["kind"] == "text"]


def test_vocabulary_covered() -> None:
    protocol = (CONTRACT / "protocol.md").read_text()
    openapi = (CONTRACT / "openapi.json").read_text()
    docs = all_fixtures()
    frames = used_frames(docs)
    closes = {s["code"] for d in docs.values() for s in d["steps"] if s["kind"] == "close"}
    xc: set[str] = set()
    for d in docs.values():
        for s in d["steps"]:
            if s["kind"] in ("upgrade", "http_response") and "x-culvert" in s["headers"]:
                xc.add(s["headers"]["x-culvert"])
    for ft in FrameType:
        assert f"`{ft.value}`" in protocol, ft
        assert any(f["type"] == ft.value for f in frames), ft
    for ec in ErrorCode:
        assert f"`{ec.value}`" in protocol, ec
        assert any(f["type"] == "err" and f["code"] == ec.value for f in frames), ec
    for cc in CloseCode:
        assert f"| {cc.value} |" in protocol, cc
        assert cc.value in closes, cc
    for x in XCulvert:
        assert f"`{x.value}`" in protocol, x
        assert x.value in xc or f'"{x.value}"' in openapi, x
    assert {f["type"] for f in frames} <= {ft.value for ft in FrameType}


def b64(value: str) -> bytes:
    return base64.b64decode(value, validate=True)


def check_headers(headers: Doc, allowed: frozenset[str], extra: set[str] | None = None) -> None:
    for name in headers:
        assert name == name.lower(), name
        assert name in allowed | (extra or set()), name


class Stream:
    def __init__(self, req: Doc) -> None:
        self.req = req
        self.res: Doc | None = None
        self.ended = False
        self.sent = 0
        self.acked = 0
        self.payload = b""


def expect_next(
    steps: list[Doc], i: int, frame: Doc | None = None, close: int | None = None
) -> None:
    assert i + 1 < len(steps), "transcript ends early"
    nxt = steps[i + 1]
    assert nxt["actor"] == "relay"
    if frame is not None:
        assert nxt["kind"] == "text"
        assert {k: nxt["frame"].get(k) for k in frame} == frame
    if close is not None:
        assert nxt["kind"] == "close" and nxt["code"] == close


@pytest.mark.parametrize("name", FIXTURE_NAMES)
def test_fixture_semantics(name: str) -> None:
    steps: list[Doc] = load(FIXTURES / f"{name}.json")["steps"]
    token = next(
        (s["headers"]["x-culvert-token"] for s in steps if s["kind"] == "connect"), None
    ) or next(s["path"].split("/")[2] for s in steps if s["kind"] == "http_request")
    requests = {s["stream"]: s for s in steps if s["kind"] == "http_request" and "stream" in s}
    limits: Doc = {}
    streams: dict[int, Stream] = {}
    cancelled: set[int] = set()
    next_id = 1

    for i, step in enumerate(steps):
        kind, actor = step["kind"], step["actor"]
        if kind == "connect":
            assert set(step["headers"]) == set(CONNECT_HEADERS)
            assert step["headers"]["x-culvert-protocol"].isdigit()
            assert HEX64.fullmatch(step["headers"]["x-culvert-token"])
            assert HEX64.fullmatch(step["headers"]["x-culvert-secret"])
        elif kind == "upgrade":
            status = step["status"]
            assert status in UPGRADE_STATUSES
            assert step["headers"].get("x-culvert") == UPGRADE_X_CULVERT[status]
            assert ("retry-after" in step["headers"]) == (status == 429)
            if status == 101:
                expect_next(steps, i, {"type": "ready"})
        elif kind == "http_request":
            assert step["method"] in ("GET", "HEAD", "POST")
            assert step["path"].startswith("/r/")
        elif kind == "binary":
            sid = step["id"]
            if sid in cancelled:
                continue
            stream = streams.get(sid)
            if stream is None or stream.ended or stream.res is None:
                expect_next(steps, i, {"type": "err", "code": "unknown_id", "id": sid})
                continue
            data = b64(step["payload_b64"])
            assert 1 <= len(data) <= limits["chunkBytes"]
            if stream.sent + len(data) - stream.acked > limits["windowBytes"]:
                expect_next(steps, i, {"type": "err", "code": "window_exceeded", "id": sid})
                continue
            stream.sent += len(data)
            stream.payload += data
        elif kind == "listener_disconnect":
            assert not streams[step["stream"]].ended
            expect_next(steps, i, {"type": "cancel", "id": step["stream"]})
        elif kind == "http_response":
            check_headers(step["headers"], RETURNED_HEADERS, {"x-culvert"})
            body = b64(step["body_b64"])
            if "stream" not in step:
                assert body == b""
                continue
            stream = streams[step["stream"]]
            if stream.res is not None:
                assert stream.ended
                assert step["status"] == stream.res["status"]
                assert step["headers"] == stream.res["headers"]
                assert "x-culvert" not in step["headers"]
                assert body == stream.payload
            else:
                assert step["status"] in (502, 504)
                assert step["headers"] == {"x-culvert": XCulvert.ORIGIN_ERROR.value} or step[
                    "headers"
                ] == {"x-culvert": XCulvert.TIMEOUT.value}
                assert body == b""
            sent = requests[step["stream"]]
            if stream.res is not None and sent["method"] != "HEAD" and step["status"] != 304:
                if "content-length" in step["headers"]:
                    assert int(step["headers"]["content-length"]) == len(body)
        elif kind == "text":
            frame = step["frame"]
            ftype = frame["type"]
            if ftype == "ready":
                assert actor == "relay"
                assert frame["protocol"] == 1
                assert frame["contract"] == CONTRACT_VERSION
                limits = frame
            elif ftype == "req":
                assert actor == "relay"
                assert frame["id"] == next_id
                next_id += 1
                assert token not in frame["path"]
                check_headers(frame["headers"], FORWARDED_HEADERS)
                request = requests[frame["id"]]
                assert request["path"] == f"/r/{token}{frame['path']}"
                assert request["query"] == frame["query"]
                assert request["method"] == frame["method"]
                assert request["ip"] == frame["clientIp"]
                assert frame["headers"] == {
                    k: v for k, v in request["headers"].items() if k in FORWARDED_HEADERS
                }
                streams[frame["id"]] = Stream(frame)
            elif ftype == "res":
                assert actor == "app"
                stream = streams[frame["id"]]
                assert stream.res is None and not stream.ended
                check_headers(frame["headers"], RETURNED_HEADERS)
                stream.res = frame
            elif ftype == "end":
                sid = frame["id"]
                if sid in cancelled:
                    continue
                stream = streams.get(sid)
                if stream is None or stream.ended or stream.res is None:
                    expect_next(steps, i, {"type": "err", "code": "unknown_id", "id": sid})
                    continue
                stream.ended = True
            elif ftype == "ack":
                assert actor == "relay"
                stream = streams[frame["id"]]
                assert 0 < frame["bytes"] <= stream.sent - stream.acked
                stream.acked += frame["bytes"]
            elif ftype == "cancel":
                assert actor == "relay"
                assert not streams[frame["id"]].ended
                streams[frame["id"]].ended = True
                cancelled.add(frame["id"])
            elif ftype == "err":
                sid = frame.get("id")
                if sid is None:
                    if frame["code"] != "rotate_failed":
                        expect_next(steps, i, close=CloseCode.PROTOCOL_ERROR)
                    else:
                        assert actor == "relay"
                elif frame["code"] != "unknown_id":
                    assert not streams[sid].ended
                    streams[sid].ended = True
            elif ftype == "rotate":
                assert actor == "app"
                expect_next(steps, i)
                assert steps[i + 1]["frame"]["type"] in ("rotated", "err")

    for sid, stream in streams.items():
        assert stream.ended, f"stream {sid} never ended"


def test_openapi() -> None:
    doc = load(CONTRACT / "openapi.json")
    assert doc["openapi"].startswith("3.1")
    assert doc["info"]["version"] == CONTRACT_VERSION
    assert [s["url"] for s in doc["servers"]] == ["https://culvert.minuspod.app"]
    paths = doc["paths"]
    assert set(paths) == {
        "/v1/connect",
        "/r/{token}/{path}",
        "/v1/contract",
        "/v1/health",
        "/add",
    }
    assert set(paths["/r/{token}/{path}"]) == {"get", "head"}
    connect_statuses = set(paths["/v1/connect"]["get"]["responses"])
    assert {str(s) for s in UPGRADE_STATUSES} | {"308", "404", "500"} == connect_statuses
    for method in ("get", "head"):
        responses = paths["/r/{token}/{path}"][method]["responses"]
        assert {"200", "206", "302", "304", "404", "405", "410", "429", "502", "503", "504"} <= set(
            responses
        )
        assert "default" in responses
    for op in (paths["/v1/connect"]["get"], paths["/r/{token}/{path}"]["get"]):
        for status, response in op["responses"].items():
            header = response.get("headers", {}).get("X-Culvert")
            if header:
                assert set(header["schema"]["enum"]) == {x.value for x in XCulvert}, status
    connect = paths["/v1/connect"]["get"]["responses"]
    assert "Retry-After" in connect["429"]["headers"]
    for status in ("401", "410", "426", "429"):
        assert "X-Culvert" in connect[status]["headers"]
    for method in ("get", "head"):
        listener = paths["/r/{token}/{path}"][method]["responses"]
        for status in ("410", "429", "502", "503", "504"):
            assert "X-Culvert" in listener[status]["headers"]
    assert "200" in paths["/v1/contract"]["get"]["responses"]
    assert "200" in paths["/v1/health"]["get"]["responses"]

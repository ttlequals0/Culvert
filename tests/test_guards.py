"""Guards on what the relay may import, call and log."""

import ast
import inspect
import json
import re
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

from app.utils import log

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "backend"
APP = BACKEND / "app"
FORBIDDEN_LOG_WORDS = ("path", "query", "token", "hash", "ip", "agent", "range", "secret", "header")

IMPORT_PROBE = """
import importlib, json, sys
sys.path.insert(0, {backend!r})
before = set(sys.modules)
for name in {modules!r}:
    importlib.import_module(name)
own = {{m.split('.')[0] for m in set(sys.modules) - before}} - set(sys.stdlib_module_names) - {{'app', '__main__'}}
print(json.dumps(sorted(own)))
"""

LISTENER_AND_OBJECT_MODULES = [
    "app.api.router",
    "app.api.listener",
    "app.api.health",
    "app.api.contract",
    "app.config",
    "app.contract",
    "app.core.relay_object",
    "app.core.connect",
    "app.core.frames",
    "app.core.streams",
    "app.core.pending",
    "app.core.storage",
    "app.core.instances",
    "app.core.database",
    "app.core.failures",
    "app.core.identity",
    "app.utils.log",
]


def test_listener_path_and_object_import_only_the_standard_library() -> None:
    probe = IMPORT_PROBE.format(modules=LISTENER_AND_OBJECT_MODULES, backend=str(BACKEND))
    done = subprocess.run(
        [sys.executable, "-I", "-c", probe],
        capture_output=True,
        text=True,
        check=True,
    )
    assert json.loads(done.stdout) == []


def test_the_import_probe_would_catch_a_third_party_module() -> None:
    probe = IMPORT_PROBE.format(modules=["yaml"], backend=str(BACKEND))
    done = subprocess.run([sys.executable, "-I", "-c", probe], capture_output=True, text=True)
    assert "yaml" in json.loads(done.stdout)


def test_every_module_under_app_is_covered_by_the_import_probe_or_listed_as_an_exception() -> None:
    found = {
        ".".join(p.relative_to(BACKEND).with_suffix("").parts)
        for p in APP.rglob("*.py")
        if p.name != "__init__.py"
    }
    assert found - set(LISTENER_AND_OBJECT_MODULES) == {"app.version", "app.core.migrations"}


def test_nothing_in_backend_imports_fastapi_or_third_party_packages() -> None:
    allowed = set(sys.stdlib_module_names) | {"app", "js", "pyodide", "workers"}
    for path in BACKEND.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            names: list[str] = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                names = [node.module]
            for name in names:
                assert name.split(".")[0] in allowed, f"{path}: imports {name}"


def test_only_entry_imports_the_workers_runtime() -> None:
    runtime = {"js", "pyodide", "workers"}
    for path in BACKEND.rglob("*.py"):
        if path == BACKEND / "entry.py":
            continue
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Import):
                assert not runtime & {a.name.split(".")[0] for a in node.names}, path
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert node.module.split(".")[0] not in runtime, path


def test_nothing_in_backend_references_the_cache_api() -> None:
    pattern = re.compile(r"caches\.default|cache\.put|cache\.match|\bcaches\b")
    for path in BACKEND.rglob("*.py"):
        assert not pattern.search(path.read_text()), f"{path} references the Cache API"


def test_the_log_function_takes_only_the_allowed_fields() -> None:
    assert list(inspect.signature(log.log_event).parameters) == [
        "route_class",
        "status",
        "nbytes",
        "error_class",
    ]


def test_log_lines_hold_an_hour_rounded_time_and_the_four_fields() -> None:
    line = log.format_event(datetime(2026, 12, 19, 14, 37, 52, tzinfo=UTC), "listener", 200, 99, "")
    assert json.loads(line) == {
        "ts": "2026-12-19T14:00Z",
        "route": "listener",
        "status": 200,
        "bytes": 99,
        "error": "",
    }


def log_calls() -> list[tuple[Path, ast.Call]]:
    calls = []
    for path in BACKEND.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Call):
                calls.append((path, node))
    return calls


def call_name(node: ast.Call) -> str:
    func = node.func
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return ""


def test_every_log_write_goes_through_log_event() -> None:
    for path, node in log_calls():
        name = call_name(node)
        if name in {"print", "warning", "error", "info", "debug", "exception", "critical"}:
            assert path == APP / "utils" / "log.py", f"{path}:{node.lineno} writes a log directly"
        if isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name):
            assert node.func.value.id not in {"logging", "logger", "console"}, path


def test_no_log_call_includes_a_request_detail() -> None:
    seen = 0
    for path, node in log_calls():
        if call_name(node) != "log_event":
            continue
        seen += 1
        argument_text = " ".join(
            ast.unparse(a) for a in [*node.args, *[k.value for k in node.keywords]]
        )
        names = {k.arg for k in node.keywords}
        assert names <= {"route_class", "status", "nbytes", "error_class"}, path
        for word in FORBIDDEN_LOG_WORDS:
            assert not re.search(
                rf"\b\w*{word}\w*\b", argument_text, re.IGNORECASE
            ), f"{path}:{node.lineno} logs something named like {word}: {argument_text}"
    assert seen >= 1


def test_no_text_keepalive_pair_is_registered() -> None:
    # Keepalive is the WebSocket control-frame ping, which the runtime answers itself.
    assert "setWebSocketAutoResponse" not in (BACKEND / "entry.py").read_text()

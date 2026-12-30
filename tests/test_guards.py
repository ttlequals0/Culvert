"""Guards on what the relay may import, call and log."""

import ast
import inspect
import json
import re
import subprocess
import sys
import tomllib
from datetime import UTC, datetime
from pathlib import Path

from app.utils import log

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "backend"
APP = BACKEND / "app"
FORBIDDEN_LOG_WORDS = (
    "path",
    "query",
    "token",
    "hash",
    "ip",
    "agent",
    "range",
    "secret",
    "header",
    "url",
    "uri",
    "host",
)

IMPORT_PROBE = """
import importlib, json, sys
sys.path.insert(0, {backend!r})
before = set(sys.modules)
for name in {modules!r}:
    importlib.import_module(name)
own = {{m.split('.')[0] for m in set(sys.modules) - before}} - set(sys.stdlib_module_names) - {{'app', '__main__'}}
print(json.dumps(sorted(own)))
"""

# Modules on the listener path, the connect path or inside the Durable Object.
LISTENER_AND_OBJECT_MODULES = [
    "app.api.router",
    "app.api.listener",
    "app.api.health",
    "app.api.contract",
    "app.api.add_page",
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
    "app.core.registry",
    "app.core.counters",
    "app.core.scheduler",
    "app.core.usage",
    "app.core.bans",
    "app.utils.log",
    "app.utils.clock",
    "app.utils.security",
    "app.services.limits",
]

# Modules that only the hourly trigger or an admin request reaches. Standard library only too,
# except the FastAPI layer under app/api/admin, which only the entry point imports.
OPERATOR_MODULES = [
    "app.services.admin",
    "app.services.maintenance",
    "app.services.notifications",
]
FASTAPI_PACKAGE = APP / "api" / "admin"
THIRD_PARTY_IN_ADMIN = {"fastapi", "pydantic", "starlette"}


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
    covered = set(LISTENER_AND_OBJECT_MODULES) | set(OPERATOR_MODULES)
    uncovered = {name for name in found - covered if not name.startswith("app.api.admin.")}
    assert uncovered == {"app.version", "app.core.migrations"}


def imported_names(tree: ast.AST) -> list[str]:
    names: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names += [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            names.append(node.module)
    return names


def test_nothing_in_backend_imports_third_party_packages_outside_the_admin_layer() -> None:
    allowed = set(sys.stdlib_module_names) | {"app", "js", "pyodide", "workers"}
    for path in BACKEND.rglob("*.py"):
        extra = THIRD_PARTY_IN_ADMIN if FASTAPI_PACKAGE in path.parents else set()
        for name in imported_names(ast.parse(path.read_text())):
            assert name.split(".")[0] in allowed | extra, f"{path}: imports {name}"


def test_operator_modules_import_only_the_standard_library() -> None:
    probe = IMPORT_PROBE.format(modules=OPERATOR_MODULES, backend=str(BACKEND))
    done = subprocess.run(
        [sys.executable, "-I", "-c", probe], capture_output=True, text=True, check=True
    )
    assert json.loads(done.stdout) == []


def test_only_the_entry_point_imports_the_admin_layer() -> None:
    for path in BACKEND.rglob("*.py"):
        if FASTAPI_PACKAGE in path.parents or path == BACKEND / "entry.py":
            continue
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.ImportFrom) and (node.module or "").startswith("app.api.admin"):
                raise AssertionError(f"{path} imports the admin layer")


def test_the_entry_point_imports_the_admin_app_at_module_level() -> None:
    # A lazy import is charged to the first admin request's CPU; a top-level one is in the deploy snapshot.
    tree = ast.parse((BACKEND / "entry.py").read_text())
    top = [
        n for n in tree.body if isinstance(n, ast.ImportFrom) and n.module == "app.api.admin.app"
    ]
    assert top, "entry.py must import the admin app at module level"
    for fn in ast.walk(tree):
        if isinstance(fn, ast.AsyncFunctionDef | ast.FunctionDef):
            for node in ast.walk(fn):
                if isinstance(node, ast.ImportFrom | ast.Import):
                    assert not (getattr(node, "module", "") or "").startswith("app.api.admin")
                    assert not any(a.name in ("fastapi", "asgi") for a in node.names)


def test_importing_the_admin_app_builds_its_middleware_stack() -> None:
    probe = (
        f"import sys; sys.path.insert(0, {str(BACKEND)!r});\n"
        "from app.api.admin.app import app; print(app.middleware_stack is not None)"
    )
    done = subprocess.run(
        [sys.executable, "-I", "-c", probe], capture_output=True, text=True, check=True
    )
    assert done.stdout.strip() == "True"


def test_importing_the_listener_modules_does_not_load_fastapi() -> None:
    probe = (
        f"import sys; sys.path.insert(0, {str(BACKEND)!r});\n"
        "import app.api.router, app.api.listener, app.core.relay_object, app.services.maintenance;\n"
        "print(sorted(m for m in sys.modules if m.split('.')[0] in ('fastapi','pydantic','starlette')))"
    )
    done = subprocess.run(
        [sys.executable, "-I", "-c", probe], capture_output=True, text=True, check=True
    )
    assert done.stdout.strip() == "[]"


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


def test_nothing_in_backend_uses_an_asyncio_timer() -> None:
    # Pyodide leaves the JS timer pending after a cancel, which blocks hibernation.
    module_calls = {"sleep", "wait_for", "timeout"}
    loop_calls = {"call_later", "call_at"}
    for path in BACKEND.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.ImportFrom) and node.module == "asyncio":
                names = {alias.name for alias in node.names} & module_calls
                assert not names, f"{path}:{node.lineno} imports an asyncio timer"
    entry = ast.parse((BACKEND / "entry.py").read_text())
    timer_fn = next(
        n for n in ast.walk(entry) if isinstance(n, ast.FunctionDef) and n.name == "start_timer"
    )
    allowed = range(timer_fn.lineno, (timer_fn.end_lineno or 0) + 1)
    for path, node in backend_calls():
        name = call_name(node)
        if name == "setTimeout":
            in_start_timer = path == BACKEND / "entry.py" and node.lineno in allowed
            assert in_start_timer, f"{path}:{node.lineno} calls setTimeout outside start_timer"
        if not isinstance(node.func, ast.Attribute):
            continue
        owner = node.func.value
        on_asyncio = isinstance(owner, ast.Name) and owner.id == "asyncio"
        timed_wait = name == "wait" and any(k.arg == "timeout" for k in node.keywords)
        bad = name in loop_calls or (on_asyncio and (name in module_calls or timed_wait))
        assert not bad, f"{path}:{node.lineno} uses an asyncio timer"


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


def backend_calls() -> list[tuple[Path, ast.Call]]:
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
    for path, node in backend_calls():
        name = call_name(node)
        if name in {"print", "warning", "error", "info", "debug", "exception", "critical"}:
            assert path == APP / "utils" / "log.py", f"{path}:{node.lineno} writes a log directly"
        if isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name):
            assert node.func.value.id not in {"logging", "logger", "console"}, path


def test_no_log_call_includes_a_request_detail() -> None:
    seen = 0
    for path, node in backend_calls():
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


def test_the_only_auto_response_pair_is_ping_and_pong() -> None:
    # Any other pair would answer a client frame without the object, and without a count.
    text = (BACKEND / "entry.py").read_text()
    assert text.count("setWebSocketAutoResponse") == 1
    assert "WebSocketRequestResponsePair.new(PING_TEXT, PONG_TEXT)" in text


def test_only_the_entry_point_writes_log_lines() -> None:
    # Admin routes, alarms, the hourly trigger and webhooks are plain modules that cannot log.
    callers = {path for path, node in backend_calls() if call_name(node) == "log_event"}
    assert callers == {BACKEND / "entry.py"}


def test_an_exception_is_logged_by_class_name_only() -> None:
    allowed = {"type(exc).__name__", "f'signal_{type(exc).__name__}'"}
    seen = 0
    for path, node in backend_calls():
        if call_name(node) != "log_event":
            continue
        for argument in [*node.args, *[k.value for k in node.keywords]]:
            text = ast.unparse(argument)
            if "exc" in text:
                seen += 1
                assert text in allowed, f"{path}:{node.lineno} logs {text}"
    assert seen >= 3


def test_no_module_prints_a_request_value_through_an_error_message() -> None:
    for path in APP.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Raise) and isinstance(node.exc, ast.Call):
                for argument in node.exc.args:
                    text = ast.unparse(argument)
                    assert not re.search(r"\b(url|token|secret|ip)\b", text), f"{path}: {text}"


def test_a_caught_exception_on_the_listener_and_connect_path_is_used_only_for_its_class() -> None:
    seen = 0
    for path in (APP / "api" / "listener.py", APP / "core" / "relay_object.py"):
        for handler in ast.walk(ast.parse(path.read_text())):
            if not isinstance(handler, ast.ExceptHandler) or handler.name is None:
                continue
            seen += 1
            text = "\n".join(ast.unparse(statement) for statement in handler.body)
            uses = len(re.findall(rf"\b{handler.name}\b", text))
            assert uses == text.count(f"type({handler.name}).__name__"), f"{path}:{handler.lineno}"
    assert seen >= 2


def test_wrangler_toml_keeps_invocation_logs_and_traces_off_and_has_no_log_consumer() -> None:
    config = tomllib.loads((ROOT / "wrangler.toml").read_text())
    observability = config["observability"]
    assert observability["logs"]["invocation_logs"] is False
    assert observability["redact_query_string"] is True
    assert observability["traces"]["enabled"] is False
    assert (
        "destinations" not in observability["logs"]
        and "destinations" not in observability["traces"]
    )
    assert config.get("logpush", False) is False
    assert "tail_consumers" not in config
    assert "env" not in config  # an environment block could switch any of the above back on

"""The admin layer's third-party packages: pinned, locked, compared in CI, and its contract current."""

import json
import tomllib
from pathlib import Path

import pytest

import compare_lock as cl
import generate_openapi

ROOT = Path(__file__).resolve().parent.parent


def lock(**versions: str) -> str:
    header = 'lock-version = "1.0"\ncreated-by = "uv"\n'
    return header + "".join(
        f'\n[[packages]]\nname = "{n}"\nversion = "{v}"\n' for n, v in versions.items()
    )


def write(tmp_path: Path, name: str, text: str) -> Path:
    path = tmp_path / name
    path.write_text(text)
    return path


def test_identical_locks_match(tmp_path: Path) -> None:
    text = lock(fastapi="0.165.0")
    assert cl.compare(write(tmp_path, "a", text), write(tmp_path, "b", text)) == []


def test_a_changed_added_and_removed_package_are_each_named(tmp_path: Path) -> None:
    a = write(tmp_path, "a", lock(fastapi="0.165.0", anyio="4.16.0"))
    b = write(tmp_path, "b", lock(fastapi="0.166.0", idna="3.21"))
    assert cl.compare(a, b) == [
        "missing from the new lock: anyio==4.16.0",
        "added by the new lock: idna==3.21",
        "changed: fastapi 0.165.0 -> 0.166.0",
    ]


def test_same_packages_with_different_bytes_show_the_differing_lines(tmp_path: Path) -> None:
    a = write(tmp_path, "a", lock(fastapi="0.165.0"))
    b = write(tmp_path, "b", lock(fastapi="0.165.0") + "# extra\n")
    problems = cl.compare(a, b)
    assert problems[0].startswith("same packages and versions")
    assert any("+# extra" in line for line in problems)


def test_a_missing_or_empty_lock_is_reported(tmp_path: Path) -> None:
    good = write(tmp_path, "good", lock(fastapi="1"))
    assert "missing or empty" in cl.compare(tmp_path / "none", good)[0]
    assert "missing or empty" in cl.compare(write(tmp_path, "empty", ""), good)[0]


def test_main_exit_codes_and_an_unreadable_lock(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    a = write(tmp_path, "a", lock(fastapi="1"))
    b = write(tmp_path, "b", lock(fastapi="2"))
    assert cl.main(["x", str(a), str(a)]) == 0
    assert cl.main(["x", str(a), str(b)]) == 1
    assert "changed: fastapi 1 -> 2" in capsys.readouterr().out
    assert cl.main(["x"]) == 2
    broken = write(tmp_path, "broken", "[[packages]\nname = ")
    assert cl.main(["x", str(a), str(broken)]) == 1
    assert "Traceback" not in capsys.readouterr().out


def test_the_worker_bundle_pins_what_uv_lock_names() -> None:
    """The bundle resolves from pyproject.toml, not uv.lock, so an unpinned package can drift."""
    deps = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["dependencies"]
    pins = dict(item.split("==") for item in deps)
    locked = {
        p["name"]: p["version"] for p in tomllib.loads((ROOT / "uv.lock").read_text())["package"]
    }
    assert {"fastapi", "opentelemetry-api"} <= set(pins)
    assert all(locked[name] == version for name, version in pins.items())


def test_the_committed_admin_contract_is_current() -> None:
    assert generate_openapi.TARGET.read_text(encoding="ascii") == generate_openapi.document()


def test_every_admin_route_is_documented_and_needs_the_token() -> None:

    spec = json.loads(generate_openapi.TARGET.read_text())
    paths = spec["paths"]
    assert all(path.startswith("/admin/v1/") for path in paths)
    for path, methods in paths.items():
        for method, op in methods.items():
            assert "401" in op["responses"], (method, path)
            assert op["operationId"].startswith("admin_")
    assert "/admin/v1/bans/from-url" in paths

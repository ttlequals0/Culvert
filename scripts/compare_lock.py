"""Check that a freshly synced pylock.toml is byte-identical to the one the smoke test used."""

import difflib
import sys
import tomllib
from pathlib import Path

DIFF_LINES = 20


def packages(text: str) -> dict[str, str]:
    """Package name to version from a pylock.toml."""
    found = tomllib.loads(text).get("packages", [])
    return {p["name"]: str(p.get("version", "")) for p in found}


def describe(expected: str, actual: str) -> list[str]:
    """One line per package that differs, or the first differing lines when the package sets match."""
    before, after = packages(expected), packages(actual)
    lines = [f"missing from the new lock: {n}=={before[n]}" for n in sorted(before.keys() - after)]
    lines += [f"added by the new lock: {n}=={after[n]}" for n in sorted(after.keys() - before)]
    lines += [
        f"changed: {n} {before[n]} -> {after[n]}"
        for n in sorted(before.keys() & after.keys())
        if before[n] != after[n]
    ]
    if lines:
        return lines
    diff = difflib.unified_diff(
        expected.splitlines(), actual.splitlines(), "tested", "synced", lineterm="", n=0
    )
    return ["same packages and versions, different file content:", *list(diff)[:DIFF_LINES]]


def compare(expected_path: Path, actual_path: Path) -> list[str]:
    """Return the reasons the two locks differ, or an empty list when they match byte for byte."""
    if not expected_path.is_file() or expected_path.stat().st_size == 0:
        return [f"the tested lock {expected_path} is missing or empty"]
    if not actual_path.is_file() or actual_path.stat().st_size == 0:
        return [f"the synced lock {actual_path} is missing or empty"]
    if expected_path.read_bytes() == actual_path.read_bytes():
        return []
    return describe(expected_path.read_text(), actual_path.read_text())


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        print("usage: compare_lock.py <tested-lock> <synced-lock>", file=sys.stderr)
        return 2
    try:
        problems = compare(Path(argv[1]), Path(argv[2]))
    except (tomllib.TOMLDecodeError, UnicodeDecodeError, KeyError, TypeError) as exc:
        print(f"::error::A Worker lock file could not be read: {type(exc).__name__}: {exc}")
        return 1
    if problems:
        print("::error::The Worker lock a fresh sync produces is not the one the smoke test ran")
        print("\n".join(problems))
        return 1
    print("The synced lock is byte-identical to the tested lock")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))

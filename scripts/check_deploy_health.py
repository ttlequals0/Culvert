"""Poll /v1/health after a deploy until it reports ok and the version in backend/app/version.py."""

import json
import re
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path

from redaction import scrub

VERSION_FILE = Path(__file__).resolve().parent.parent / "backend" / "app" / "version.py"
ATTEMPTS = 12
DELAY_SECONDS = 10.0
USER_AGENT = "culvert-deploy-check"


def source_version(path: Path = VERSION_FILE) -> str:
    match = re.search(r'__version__\s*=\s*"([^"]+)"', path.read_text())
    if match is None:
        raise ValueError(f"no __version__ in {path}")
    return match.group(1)


def fetch_health(url: str) -> dict[str, object]:
    # The edge answers 403 to the default Python-urllib user agent.
    headers = {"Cache-Control": "no-cache", "User-Agent": USER_AGENT}
    request = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(request, timeout=15) as response:
        body = json.load(response)
    if not isinstance(body, dict):
        raise ValueError("health body is not a JSON object")
    return body


def wait_for_deploy(
    base_url: str,
    expected: str,
    fetch: Callable[[str], dict[str, object]] = fetch_health,
    sleep: Callable[[float], None] = time.sleep,
    attempts: int = ATTEMPTS,
    delay: float = DELAY_SECONDS,
) -> str | None:
    """Return None once ok at the expected version, else the last failure reason."""
    url = base_url.rstrip("/") + "/v1/health"
    reason = "no attempt made"
    for attempt in range(attempts):
        if attempt:
            sleep(delay)
        try:
            body = fetch(url)
        except (OSError, ValueError) as exc:
            reason = f"{type(exc).__name__}: {exc}"
            continue
        if body.get("status") != "ok":
            reason = f"status is {body.get('status')!r}"
        elif body.get("version") != expected:
            reason = f"version is {body.get('version')!r}, expected {expected!r}"
        else:
            return None
    return reason


def main(argv: list[str]) -> int:
    if len(argv) != 2 or not argv[1].startswith("https://"):
        print("usage: check_deploy_health.py https://<host>", file=sys.stderr)
        return 2
    expected = source_version()
    reason = wait_for_deploy(argv[1], expected)
    if reason is not None:
        print(f"deploy health check failed: {scrub(reason)}", file=sys.stderr)
        return 1
    print(f"ok at version {expected}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))

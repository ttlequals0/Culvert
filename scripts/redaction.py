"""Hide account, database and host identifiers in Cloudflare tool output before it reaches a public log."""

import os
import re
from collections.abc import Iterable, Mapping
from urllib.parse import urlsplit

HEX32 = re.compile(r"(?<![0-9a-fA-F])[0-9a-fA-F]{32}(?![0-9a-fA-F])")
UUID = re.compile(r"\b[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}\b")
WORKERS_HOST = re.compile(r"[\w.-]*\.workers\.dev\b", re.IGNORECASE)
ENV_PREFIXES = ("CLOUDFLARE_",)
ENV_NAMES = ("D1_DATABASE_ID",)
URL_NAME = "CULVERT_URL"
MIN_SECRET_LENGTH = 8
MASK = "<redacted>"


def env_values(env: Mapping[str, str] | None = None) -> tuple[str, ...]:
    """Values of the CLOUDFLARE_* variables, the database id and the host of CULVERT_URL, longest first."""
    env = os.environ if env is None else env
    found = {
        value
        for name, value in env.items()
        if (name.startswith(ENV_PREFIXES) or name in ENV_NAMES) and len(value) >= MIN_SECRET_LENGTH
    }
    host = urlsplit(env.get(URL_NAME, "")).hostname or ""
    if len(host) >= MIN_SECRET_LENGTH:
        found.add(host)
    return tuple(sorted(found, key=len, reverse=True))


def scrub(
    text: str,
    keep: Iterable[str] = (),
    env: Mapping[str, str] | None = None,
    literals: Iterable[str] = (),
) -> str:
    """Mask configured values, `literals`, 32-character hex ids, UUIDs and workers.dev hosts, except the ids in `keep`."""
    for value in sorted({v for v in literals if v}, key=len, reverse=True):
        text = text.replace(value, MASK)
    for value in env_values(env):
        text = text.replace(value, MASK)
    kept = {k.lower() for k in keep if k}
    text = WORKERS_HOST.sub(MASK, text)
    text = UUID.sub(lambda m: m.group(0) if m.group(0).lower() in kept else MASK, text)
    return HEX32.sub(MASK, text)

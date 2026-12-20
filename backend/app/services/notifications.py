"""Operator webhooks in the payload shape and HMAC signature MinusPod and AdSieve use.

A payload holds counts and percentages only, never an instance, a token hash or an address.
Delivery runs on the hourly trigger, so it can never delay or fail a relayed request.
"""

import hashlib
import hmac
import json
from typing import Any, Protocol

from app.config import Secrets
from app.core.database import Database
from app.utils.clock import iso

EVENT_CAP_WARNING = "Relay Cap Warning"
EVENT_CAP_REACHED = "Relay Cap Reached"
EVENT_REGISTRATION_SPIKE = "Relay Registration Spike"
EVENT_INSTANCES_OVER_LIMIT = "Relay Instances Over Limit"
EVENT_SUPPRESSED = "Notifications Suppressed"
SIGNATURE_HEADER = "X-MinusPod-Signature"
# At most this many webhooks per event name per UTC hour. The first one over sends a single
# "Notifications Suppressed" notice and the rest are dropped.
MAX_PER_EVENT_PER_HOUR = 5
MAX_ATTEMPTS = 2

BUMP_SQL = (
    "INSERT INTO relay_counters (window, name, value) VALUES (?, ?, 1) "
    "ON CONFLICT (window, name) DO UPDATE SET value = value + 1 RETURNING value"
)
ONCE_SQL = (
    "INSERT INTO relay_counters (window, name, value) VALUES (?, ?, 1) "
    "ON CONFLICT (window, name) DO NOTHING RETURNING value"
)
RAISED_SQL = (
    "INSERT INTO relay_counters (window, name, value) VALUES (?, ?, ?) "
    "ON CONFLICT (window, name) DO UPDATE SET value = excluded.value "
    "WHERE excluded.value > relay_counters.value RETURNING value"
)


class Sender(Protocol):
    async def post(self, url: str, body: bytes, headers: dict[str, str]) -> int:
        """POST the body and return the HTTP status."""
        ...


def enabled(secrets: Secrets) -> bool:
    """A relay with no webhook URL sends nothing. The secret only signs."""
    url = secrets.webhook_url
    return url is not None and url.startswith(("https://", "http://"))


def build(
    event: str, fields: dict[str, Any], now: float, secret: str | None
) -> tuple[bytes, dict[str, str]]:
    """The signed request body and headers for one event."""
    body = json.dumps({"event": event, "timestamp": iso(now), **fields}).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if secret:
        digest = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
        headers[SIGNATURE_HEADER] = f"sha256={digest}"
    return body, headers


async def deliver(
    sender: Sender, secrets: Secrets, event: str, fields: dict[str, Any], now: float
) -> bool:
    """Post one event. Two attempts, and a failure is swallowed. True when the receiver took it."""
    if not enabled(secrets) or secrets.webhook_url is None:
        return False
    body, headers = build(event, fields, now, secrets.webhook_secret)
    for _ in range(MAX_ATTEMPTS):
        try:
            status = await sender.post(secrets.webhook_url, body, headers)
            if 300 <= status < 400:
                return False  # a redirect would resend the signed body elsewhere
            if status < 500:
                return True
        except Exception:
            continue
    return False


async def once(db: Database, window: str, name: str) -> bool:
    """True the first time a (window, name) is seen, so an event goes out once per window."""
    return await db.fetch_one(ONCE_SQL, [window, name]) is not None


async def raised(db: Database, window: str, name: str, value: int) -> bool:
    """True when `value` is higher than the last one recorded for the window."""
    return await db.fetch_one(RAISED_SQL, [window, name, value]) is not None


async def send_limited(
    db: Database,
    sender: Sender,
    secrets: Secrets,
    event: str,
    fields: dict[str, Any],
    hour: str,
    now: float,
) -> None:
    """Send an event under the per-hour cap, with one notice when the cap is passed."""
    row = await db.fetch_one(BUMP_SQL, [hour, f"notice:{event}"])
    count = int(row["value"]) if row else 1
    if count <= MAX_PER_EVENT_PER_HOUR:
        await deliver(sender, secrets, event, fields, now)
    elif count == MAX_PER_EVENT_PER_HOUR + 1:
        suppressed = {"suppressed_event": event, "per_hour": count - 1}
        await deliver(sender, secrets, EVENT_SUPPRESSED, suppressed, now)

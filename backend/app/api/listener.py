"""The Worker's decision for a listener request before any Durable Object is involved."""

import time
from collections.abc import Callable
from urllib.parse import urlsplit

from app.config import WATCH_MIN_BYTES, Settings
from app.core import failures, instances
from app.core.database import Database
from app.core.identity import sha256_hex
from app.services.limits import kill_switch_answer, limited_answer

# The Worker hands a listener request to its object under this fixed URL, so the object's fetch event
# never records the public path. The real path and query travel in TARGET_HEADER.
OBJECT_LISTEN_URL = "https://relay.internal/listen"
TARGET_HEADER = "x-culvert-target"
# The Worker asks the object under this fixed URL when a watched stream has ended.
OBJECT_ENDED_URL = "https://relay.internal/ended"
# Internal response header naming a watched stream. The Worker strips it; it never reaches a listener.
STREAM_HEADER = "x-culvert-stream"
# Carries a watched body's Content-Encoding, so the Worker reads the bytes as sent instead of decoding them.
ENCODING_HEADER = "x-culvert-encoding"


def mark_watched(headers: dict[str, str], identity: str) -> dict[str, str]:
    """The headers of a watched response as the object sends them to the Worker."""
    marked = {**headers, STREAM_HEADER: identity}
    if encoding := marked.pop("content-encoding", ""):
        marked[ENCODING_HEADER] = encoding
    return marked


def declared_length(value: str) -> int | None:
    """The length a Content-Length value declares, or None when it is not plain ASCII digits."""
    return int(value) if value.isascii() and value.isdigit() else None


def is_watched(has_body: bool, content_length: str) -> bool:
    """True for a body of unknown size or above WATCH_MIN_BYTES, which the Worker holds for the listener."""
    if not has_body:
        return False
    size = declared_length(content_length)
    return size is None or size > WATCH_MIN_BYTES


def target_of(url: str) -> str:
    """The path and query of a public URL, exactly as received, for TARGET_HEADER."""
    parts = urlsplit(url)
    return f"{parts.path}?{parts.query}" if parts.query else parts.path


def split_target(value: str) -> tuple[str, str]:
    """The path and the query held in TARGET_HEADER."""
    path, _, query = value.partition("?")
    return path, query


def insecure_redirect(url: str, settings: Settings) -> failures.Answer | None:
    """The 308 owed to a plain http request in production, else None."""
    if settings.production and not settings.allow_http and urlsplit(url).scheme == "http":
        return failures.https_required(url)
    return None


async def resolve(
    db: Database, token: str, now: float | None = None, settings: Settings | None = None
) -> str | failures.Answer:
    """Return the token hash to hand off to, or the answer: 404 `unknown_token` for no row, 410 for a tombstone.

    The runtime kill switch comes first, so an unknown token learns nothing while it is on.
    """
    token_hash = sha256_hex(token)
    row, switched = await instances.lookup_with_switch(db, token_hash)
    if switched:
        return kill_switch_answer(settings or Settings())
    if row is None:
        return failures.UNKNOWN_TOKEN
    if row.tombstone:
        return failures.EXPIRED
    if row.banned:
        return limited_answer(time.time() if now is None else now)
    return token_hash


async def handoff_for(
    db: Database, token: str, now: float | None = None, settings: Settings | None = None
) -> tuple[str | failures.Answer, str]:
    """`resolve` plus the class to log. A database error is answered 503, never raised."""
    try:
        handoff = await resolve(db, token, now, settings)
    except Exception as exc:
        return failures.DATABASE_UNAVAILABLE, type(exc).__name__
    return handoff, failures.error_class(handoff) if isinstance(handoff, failures.Answer) else ""


async def connect_refusal(db: Database, settings: Settings) -> failures.Answer | None:
    """The 429 owed to a connect while the runtime kill switch is on, else None."""
    try:
        switched = await instances.kill_switch_on(db)
    except Exception:
        return None  # fail open: a known instance may still reconnect during a database outage
    return kill_switch_answer(settings) if switched else None


def client_accept_encoding(cf: object, header_value: object) -> str | None:
    """The client's own accept-encoding. With `cf` present the edge rewrote the header, so only `cf` counts."""
    if cf is not None:
        value = getattr(cf, "clientAcceptEncoding", None)
        return value if isinstance(value, str) and value else None
    return header_value if isinstance(header_value, str) and header_value else None


def forwarding_getter(
    get: Callable[[str], object], accept_encoding: str | None
) -> Callable[[str], object]:
    """`get` with `accept-encoding` replaced by the client's own value, or none when it sent none."""
    return lambda name: accept_encoding if name == "accept-encoding" else get(name)

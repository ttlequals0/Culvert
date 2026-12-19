"""Hashing and comparison of the route token and instance secret. Standard library only."""

import hashlib
import hmac

from app.contract import HEX64


def sha256_hex(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def is_hex64(value: str) -> bool:
    return HEX64.fullmatch(value) is not None


def hashes_equal(left: str, right: str) -> bool:
    """Constant-time comparison of two hex digests."""
    return hmac.compare_digest(left.encode("ascii", "replace"), right.encode("ascii", "replace"))

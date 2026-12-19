"""IP hashing and the admin token check. Standard library only; no raw value is logged or kept."""

import hashlib
import hmac
import ipaddress

MIN_SECRET_CHARS = 32
IPV6_NETWORK_BITS = 48  # one network: the /48 an ISP typically hands a site


def reduce_ip(ip: str) -> str | None:
    """IPv4 as is, IPv4-mapped IPv6 as IPv4, other IPv6 as its /48 network. None if not an address."""
    try:
        address = ipaddress.ip_address(ip.strip())
    except ValueError:
        return None
    if isinstance(address, ipaddress.IPv6Address):
        if address.ipv4_mapped is not None:
            return str(address.ipv4_mapped)
        return str(
            ipaddress.IPv6Network((address, IPV6_NETWORK_BITS), strict=False).network_address
        )
    return str(address)


def secret_usable(secret: str | None) -> bool:
    return secret is not None and len(secret) >= MIN_SECRET_CHARS


def ip_hash(ip: str, secret: str | None) -> str | None:
    """HMAC-SHA256 hex of the reduced address, or None for a bad address or an unusable secret."""
    reduced = reduce_ip(ip)
    if reduced is None or secret is None or not secret_usable(secret):
        return None
    return hmac.new(secret.encode("utf-8"), reduced.encode("ascii"), hashlib.sha256).hexdigest()


def admin_token_ok(authorization: str | None, expected: str | None) -> bool:
    """True for `Authorization: Bearer <token>` matching the configured token, in constant time."""
    if not authorization or not secret_usable(expected) or expected is None:
        return False
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token:
        return False
    # Hash both sides so the comparison length does not depend on the input.
    return hmac.compare_digest(
        hashlib.sha256(token.strip().encode("utf-8")).digest(),
        hashlib.sha256(expected.encode("utf-8")).digest(),
    )

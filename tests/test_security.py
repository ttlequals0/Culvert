"""IP hashing and the admin token check. The vectors come from AdSieve's own functions."""

import hashlib
import hmac

import pytest

from app.utils.security import admin_token_ok, ip_hash, reduce_ip

SECRET = "test-ip-secret-0123456789-abcdefghijklmnop"
# Produced by AdSieve's backend/app/core/security.py with this secret.
VECTORS = [
    (
        "203.0.113.7",
        "203.0.113.7",
        "d90546f4a8a5c663f27d967d08562c1e24f6fe6cc98653e6c8c9501718fa0182",
    ),
    (
        "2001:db8::1",
        "2001:db8::",
        "813fbc1d8ed0f4bee71475cc124f44408bdc971e717eaa7f32cc5a3c716c66ea",
    ),
    (
        "2001:db8:0:1::5",
        "2001:db8::",
        "813fbc1d8ed0f4bee71475cc124f44408bdc971e717eaa7f32cc5a3c716c66ea",
    ),
    (
        "2001:db8:0:ffff:1:2:3:4",
        "2001:db8::",
        "813fbc1d8ed0f4bee71475cc124f44408bdc971e717eaa7f32cc5a3c716c66ea",
    ),
    (
        "::ffff:203.0.113.7",
        "203.0.113.7",
        "d90546f4a8a5c663f27d967d08562c1e24f6fe6cc98653e6c8c9501718fa0182",
    ),
    (
        "2001:db8:1:2::1",
        "2001:db8:1::",
        "afcf433271ca826b5347424ab3ca3ba713bb3a64dbf3c086f94bc8af24c859d4",
    ),
    (
        " 203.0.113.7 ",
        "203.0.113.7",
        "d90546f4a8a5c663f27d967d08562c1e24f6fe6cc98653e6c8c9501718fa0182",
    ),
]


@pytest.mark.parametrize(("ip", "reduced", "digest"), VECTORS)
def test_ip_hash_matches_adsieve(ip: str, reduced: str, digest: str) -> None:
    assert reduce_ip(ip) == reduced
    assert ip_hash(ip, SECRET) == digest


def test_one_ipv6_network_hashes_once() -> None:
    assert ip_hash("2001:db8::1", SECRET) == ip_hash("2001:db8:0:ffff::9", SECRET)
    assert ip_hash("2001:db8::1", SECRET) != ip_hash("2001:db8:1::1", SECRET)


def test_the_hash_is_hmac_sha256_of_the_reduced_address() -> None:
    expected = hmac.new(SECRET.encode(), b"203.0.113.7", hashlib.sha256).hexdigest()
    assert ip_hash("203.0.113.7", SECRET) == expected


@pytest.mark.parametrize("ip", ["nope", "", "999.1.1.1"])
def test_a_bad_address_has_no_hash(ip: str) -> None:
    assert ip_hash(ip, SECRET) is None


@pytest.mark.parametrize("secret", [None, "", "short"])
def test_an_unusable_secret_gives_no_hash(secret: str | None) -> None:
    assert ip_hash("203.0.113.7", secret) is None


TOKEN = "t" * 40


def test_admin_token_accepts_only_the_exact_bearer() -> None:
    assert admin_token_ok(f"Bearer {TOKEN}", TOKEN)
    assert admin_token_ok(f"bearer {TOKEN}", TOKEN)
    assert not admin_token_ok(f"Bearer {TOKEN}x", TOKEN)
    assert not admin_token_ok(f"Basic {TOKEN}", TOKEN)
    assert not admin_token_ok(TOKEN, TOKEN)
    assert not admin_token_ok(None, TOKEN)
    assert not admin_token_ok("Bearer ", TOKEN)


def test_admin_is_off_without_a_usable_secret() -> None:
    assert not admin_token_ok("Bearer short", "short")
    assert not admin_token_ok(f"Bearer {TOKEN}", None)
    assert not admin_token_ok(f"Bearer {TOKEN}", "")

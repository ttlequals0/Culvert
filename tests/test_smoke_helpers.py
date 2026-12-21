"""Pure helpers of scripts/smoke_kit.py and smoke_worker.py."""

import asyncio

import pytest

import smoke_kit as sw
from app.contract import CONTRACT_VERSION


def test_contract_version_is_read_from_contract_py() -> None:
    assert sw.contract_version() == CONTRACT_VERSION


def test_the_audio_pattern_is_deterministic_and_the_requested_size() -> None:
    assert sw.pattern(1000) == sw.pattern(1000)
    assert len(sw.pattern(1000)) == 1000
    assert sw.pattern(10) == sw.pattern(20)[:10]


def test_child_env_drops_cloudflare_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", "placeholder")
    env = sw.child_env()
    assert not any(k.startswith("CLOUDFLARE_") for k in env)
    assert env["WRANGLER_SEND_METRICS"] == "false"


def test_the_smoke_identity_values_are_placeholders_of_the_right_shape() -> None:
    for value in (sw.TOKEN, sw.SECRET, sw.OTHER_SECRET, sw.UNKNOWN_TOKEN):
        assert len(value) == 64 and set(value) <= set("0123456789abcdef")


@pytest.mark.parametrize(
    ("base", "sent"), [("ws://127.0.0.1:8787", True), ("wss://relay.example.com", False)]
)
def test_connect_relay_sends_cf_connecting_ip_only_to_a_local_relay(
    monkeypatch: pytest.MonkeyPatch, base: str, sent: bool
) -> None:
    seen: dict[str, str] = {}

    async def fake_connect(_url: str, additional_headers: dict[str, str], **_kw: object) -> None:
        seen.update(additional_headers)

    monkeypatch.setattr(sw, "connect", fake_connect)
    asyncio.run(sw.connect_relay(base))
    assert ("cf-connecting-ip" in seen) is sent

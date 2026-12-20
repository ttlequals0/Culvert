from types import SimpleNamespace

from app.api.listener import client_accept_encoding, forwarding_getter
from app.contract import FORWARDED_HEADERS
from app.core import frames


def test_cf_value_wins_over_the_rewritten_header() -> None:
    cf = SimpleNamespace(clientAcceptEncoding="gzip")
    assert client_accept_encoding(cf, "br, gzip") == "gzip"


def test_cf_without_a_client_value_forwards_none() -> None:
    assert client_accept_encoding(SimpleNamespace(), "br, gzip") is None
    assert client_accept_encoding(SimpleNamespace(clientAcceptEncoding=""), "br, gzip") is None
    assert client_accept_encoding(SimpleNamespace(clientAcceptEncoding=None), "br, gzip") is None


def test_no_cf_uses_the_request_header() -> None:
    assert client_accept_encoding(None, "identity") == "identity"
    assert client_accept_encoding(None, "") is None
    assert client_accept_encoding(None, None) is None


def test_forwarding_getter_replaces_only_accept_encoding() -> None:
    headers = {"accept-encoding": "br, gzip", "user-agent": "ExampleApp/1.0"}
    get = forwarding_getter(headers.get, "gzip")
    assert get("accept-encoding") == "gzip"
    assert get("user-agent") == "ExampleApp/1.0"
    assert get("range") is None


def test_no_client_value_leaves_no_accept_encoding_in_the_frame() -> None:
    headers = {"accept-encoding": "br, gzip", "user-agent": "ExampleApp/1.0"}
    get = forwarding_getter(headers.get, None)
    assert frames.forwarded_headers(get, FORWARDED_HEADERS) == {"user-agent": "ExampleApp/1.0"}

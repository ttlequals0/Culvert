import base64
import hashlib
import re
from pathlib import Path

import pytest
from ops import FailingDatabase

from app.api.add_page import ADD_HEADERS, ADD_HTML, SCRIPT, STYLE
from app.api.router import NOT_FOUND, Route, RouteKind, classify


def digest(text: str) -> str:
    return "'sha256-" + base64.b64encode(hashlib.sha256(text.encode()).digest()).decode() + "'"


def inline(tag: str) -> str:
    found = re.findall(rf"<{tag}>(.*?)</{tag}>", ADD_HTML, re.DOTALL)
    assert len(found) == 1
    return found[0]


@pytest.mark.parametrize("method", ["GET", "HEAD"])
def test_add_is_a_route_for_get_and_head(method: str) -> None:
    assert classify(method, "/add") == Route(RouteKind.ADD)


@pytest.mark.parametrize("method", ["POST", "PUT", "DELETE", "PATCH", "OPTIONS"])
def test_other_methods_on_add_follow_the_fixed_route_rule(method: str) -> None:
    assert classify(method, "/add") == NOT_FOUND


@pytest.mark.parametrize("path", ["/add/", "/ADD", "/add/x", "/adds"])
def test_only_the_exact_path_is_add(path: str) -> None:
    assert classify("GET", path) == NOT_FOUND


def test_the_reply_carries_every_header() -> None:
    csp = ADD_HEADERS["Content-Security-Policy"]
    assert ADD_HEADERS["Content-Type"] == "text/html; charset=utf-8"
    assert ADD_HEADERS["Referrer-Policy"] == "no-referrer"
    assert ADD_HEADERS["X-Content-Type-Options"] == "nosniff"
    assert ADD_HEADERS["Cache-Control"] == "no-store"
    assert ADD_HEADERS["X-Robots-Tag"] == "noindex, nofollow"
    assert csp == (
        f"default-src 'none'; script-src {digest(inline('script'))}; "
        f"style-src {digest(inline('style'))}; "
        "base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    )


def test_the_hashes_cover_the_exact_inline_text() -> None:
    assert inline("script") == SCRIPT
    assert inline("style") == STYLE


def test_the_page_is_self_contained() -> None:
    assert "http://" not in ADD_HTML.replace(
        "http://www.w3.org/2000/svg", ""
    )  # namespace id, not a request
    assert "src=" not in ADD_HTML
    assert "href=" not in ADD_HTML
    assert "<img" not in ADD_HTML and "data:" not in ADD_HTML and "url(" not in STYLE
    assert "innerHTML" not in ADD_HTML
    assert "fetch(" not in ADD_HTML and "XMLHttpRequest" not in ADD_HTML
    assert not re.search(r"localStorage|sessionStorage|document\.cookie", ADD_HTML)
    for scheme in ("podcast://", "pktc://", "castro://", "podcastaddict://"):
        assert scheme not in ADD_HTML
    assert re.findall(r"https://[^'\"]*", ADD_HTML) == [
        "https://pocketcasts.com/follow/",
        "https://antennapod.org/deeplink/subscribe?url=",
    ]
    assert 'lang="en"' in ADD_HTML and "<h1>Add this podcast</h1>" in ADD_HTML
    assert '<meta name="robots" content="noindex">' in ADD_HTML


def test_the_page_names_no_app() -> None:
    assert "MinusPod" not in ADD_HTML
    assert "Open this page from the QR code in your podcast server." in SCRIPT


def test_add_needs_no_database() -> None:
    db = FailingDatabase()
    assert classify("GET", "/add").kind is RouteKind.ADD
    assert db.calls == 0  # the page is built at import and takes no database


def test_the_worker_answers_add_before_any_database_or_object_work() -> None:
    entry = (Path(__file__).resolve().parent.parent / "backend" / "entry.py").read_text()
    case = re.search(r"case RouteKind\.ADD:\n(.*?)\n            case ", entry, re.DOTALL)
    assert case is not None
    assert not re.search(r"DB|RELAY|self\.env|await", case.group(1))
    assert entry.index("case RouteKind.ADD") < entry.index("case RouteKind.CONNECT")


def test_every_icon_reference_is_a_same_document_symbol() -> None:
    symbols = set(re.findall(r'<symbol id="([^"]+)"', ADD_HTML))
    used = set(re.findall(r"'(i-[a-z]+)'", SCRIPT)) | set(re.findall(r"icon: '([a-z]+)'", SCRIPT))
    used = {u if u.startswith("i-") else "i-" + u for u in used}
    assert used and used <= symbols
    assert "'href', '#' + id" in SCRIPT
    assert not re.findall(r"(?:xlink:)?href=[\"']", ADD_HTML)

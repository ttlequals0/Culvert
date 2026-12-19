"""scripts/zone_setup.py against a fake Cloudflare API: request shapes and idempotence."""

import copy
from typing import Any

import pytest

import zone_setup as zs

ZONE = "0123456789abcdef" * 2
HOST = "culvert.example.com"
OTHER_RULE = {
    "id": "r-other",
    "description": "someone else's rule",
    "expression": '(http.host eq "other.example.com")',
    "action": "set_cache_settings",
    "action_parameters": {"cache": True},
    "enabled": True,
}


class FakeCloudflare:
    """Just enough of the API: one zone, its cache ruleset and the always_use_https setting."""

    def __init__(self, rules: list[dict[str, Any]] | None, https: str = "off") -> None:
        self.ruleset: dict[str, Any] | None = (
            None if rules is None else {"id": "rs1", "rules": rules}
        )
        self.https = https
        self.calls: list[tuple[str, str, Any]] = []
        self.next_id = 1

    @property
    def writes(self) -> list[tuple[str, str, Any]]:
        return [c for c in self.calls if c[0] != "GET"]

    def __call__(self, method: str, path: str, body: Any) -> tuple[int, dict[str, Any]]:
        self.calls.append((method, path, copy.deepcopy(body)))
        entry = f"/zones/{ZONE}/rulesets/phases/{zs.CACHE_PHASE}/entrypoint"
        if (method, path) == ("GET", "/zones?name=example.com"):
            return 200, {"result": [{"id": ZONE}]}
        if (method, path) == ("GET", entry):
            if self.ruleset is None:
                return 404, {"success": False, "errors": [{"message": "not found"}]}
            return 200, {"result": copy.deepcopy(self.ruleset)}
        if (method, path) == ("PUT", entry):
            self.ruleset = {"id": "rs1", "rules": [self.new_rule(r) for r in body["rules"]]}
            return 200, {"success": True}
        if method == "POST" and path == f"/zones/{ZONE}/rulesets/rs1/rules":
            assert self.ruleset is not None
            self.ruleset["rules"].append(self.new_rule(body))
            return 200, {"success": True}
        if method == "PATCH" and path.startswith(f"/zones/{ZONE}/rulesets/rs1/rules/"):
            assert self.ruleset is not None
            rule_id = path.rsplit("/", 1)[1]
            for rule in self.ruleset["rules"]:
                if rule["id"] == rule_id:
                    rule.update(body)
            return 200, {"success": True}
        if path == f"/zones/{ZONE}/settings/always_use_https":
            if method == "PATCH":
                self.https = body["value"]
            return 200, {"success": True, "result": {"id": "always_use_https", "value": self.https}}
        return 500, {"errors": [{"message": f"unexpected {method} {path}"}]}

    def new_rule(self, rule: dict[str, Any]) -> dict[str, Any]:
        self.next_id += 1
        return {**rule, "id": f"r{self.next_id}"}


def run(api: FakeCloudflare, dry_run: bool = False, check: bool = False) -> tuple[int, list[str]]:
    lines: list[str] = []
    code = zs.run(api, ZONE, HOST, dry_run, check, lines.append)
    return code, lines


def test_fresh_zone_gets_the_rule_and_https() -> None:
    api = FakeCloudflare(None)
    code, _ = run(api)
    assert code == 0
    methods = [(m, p.removeprefix(f"/zones/{ZONE}")) for m, p, _ in api.writes]
    assert methods == [
        ("PUT", f"/rulesets/phases/{zs.CACHE_PHASE}/entrypoint"),
        ("PATCH", "/settings/always_use_https"),
    ]
    assert api.writes[0][2] == {"rules": [zs.desired_rule(HOST)]}
    assert api.writes[1][2] == {"value": "on"}
    assert api.https == "on"


def test_the_desired_rule_bypasses_the_cache_for_the_host_only() -> None:
    rule = zs.desired_rule(HOST)
    assert rule["action"] == "set_cache_settings"
    assert rule["action_parameters"] == {"cache": False}
    assert rule["expression"] == f'(http.host eq "{HOST}")'


def test_a_second_run_changes_nothing() -> None:
    api = FakeCloudflare(None)
    run(api)
    before = len(api.writes)
    code, lines = run(api)
    assert code == 0 and len(api.writes) == before
    assert "already set" in lines[0]


def test_other_rules_are_kept_and_the_new_one_is_appended() -> None:
    api = FakeCloudflare([copy.deepcopy(OTHER_RULE)], https="on")
    run(api)
    assert [m for m, _, _ in api.writes] == ["POST"]
    assert api.ruleset is not None
    assert api.ruleset["rules"][0] == OTHER_RULE
    assert api.ruleset["rules"][1]["description"] == zs.RULE_DESCRIPTION


def test_a_rule_that_caches_is_patched_not_duplicated() -> None:
    wrong = {**zs.desired_rule(HOST), "id": "r-ours", "action_parameters": {"cache": True}}
    api = FakeCloudflare([wrong], https="on")
    run(api)
    assert [m for m, _, _ in api.writes] == ["PATCH"]
    assert api.writes[0][1].endswith("/rules/r-ours")
    assert api.ruleset is not None and len(api.ruleset["rules"]) == 1
    assert api.ruleset["rules"][0]["action_parameters"] == {"cache": False}


def test_a_disabled_rule_is_enabled() -> None:
    off = {**zs.desired_rule(HOST), "id": "r-ours", "enabled": False}
    api = FakeCloudflare([off], https="on")
    run(api)
    assert api.ruleset is not None and api.ruleset["rules"][0]["enabled"] is True


def test_a_matching_manual_rule_counts_as_set() -> None:
    manual = {**zs.desired_rule(HOST), "id": "r1", "description": "made by hand"}
    api = FakeCloudflare([manual], https="on")
    code, _ = run(api)
    assert code == 0 and api.writes == []


def test_dry_run_reads_and_prints_but_never_writes() -> None:
    api = FakeCloudflare(None)
    code, lines = run(api, dry_run=True)
    assert code == 0 and api.writes == []
    assert all(m == "GET" for m, _, _ in api.calls)
    assert any(line.startswith("would run: PUT") for line in lines)
    assert any(line.startswith("would run: PATCH") for line in lines)
    assert api.https == "off"


def test_check_fails_when_the_zone_differs_and_writes_nothing() -> None:
    api = FakeCloudflare(None)
    code, _ = run(api, check=True)
    assert code == 1 and api.writes == []


def test_check_passes_on_a_compliant_zone() -> None:
    api = FakeCloudflare(None)
    run(api)
    assert run(api, check=True)[0] == 0


def test_printed_lines_hide_the_zone_id() -> None:
    api = FakeCloudflare(None)
    _, lines = run(api, dry_run=True)
    assert all(ZONE not in line for line in lines)


def test_a_zone_name_is_resolved_to_its_id() -> None:
    api = FakeCloudflare(None)
    assert zs.resolve_zone(api, "example.com") == ZONE
    assert zs.resolve_zone(api, ZONE) == ZONE
    assert api.calls == [("GET", "/zones?name=example.com", None)]


def test_an_unknown_zone_is_an_error() -> None:
    def nothing(method: str, path: str, body: Any) -> tuple[int, dict[str, Any]]:
        return 200, {"result": []}

    with pytest.raises(zs.ZoneError):
        zs.resolve_zone(nothing, "missing.example.com")


def test_an_api_refusal_names_the_call_and_hides_the_zone() -> None:
    def refuse(method: str, path: str, body: Any) -> tuple[int, dict[str, Any]]:
        return 403, {"success": False, "errors": [{"message": "forbidden"}]}

    plan = zs.Plan(["x"], [("PATCH", f"/zones/{ZONE}/settings/always_use_https", {})])
    with pytest.raises(zs.ZoneError) as info:
        zs.apply_plan(refuse, plan)
    assert "forbidden" in str(info.value) and ZONE not in str(info.value)


def test_main_needs_a_token_and_a_valid_hostname(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CLOUDFLARE_API_TOKEN", raising=False)
    assert zs.main(["zone_setup.py", "example.com", HOST]) == 2
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", "placeholder-token")
    assert zs.main(["zone_setup.py", "example.com", "not a host"]) == 2


def test_the_real_transport_builds_a_bearer_request(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    class Response:
        status = 200

        def __enter__(self) -> Response:
            return self

        def __exit__(self, *exc: object) -> None:
            return None

        def read(self) -> bytes:
            return b'{"success": true}'

    def fake_urlopen(request: Any, timeout: float) -> Response:
        seen.update(
            url=request.full_url,
            method=request.get_method(),
            auth=request.get_header("Authorization"),
            body=request.data,
        )
        return Response()

    monkeypatch.setattr(zs.urllib.request, "urlopen", fake_urlopen)
    status, doc = zs.urllib_transport("placeholder-token")(
        "PATCH", "/zones/z/settings/x", {"value": "on"}
    )
    assert (status, doc) == (200, {"success": True})
    assert seen == {
        "url": "https://api.cloudflare.com/client/v4/zones/z/settings/x",
        "method": "PATCH",
        "auth": "Bearer placeholder-token",
        "body": b'{"value": "on"}',
    }

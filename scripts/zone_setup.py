"""Ensure the zone settings the relay needs: a Cache Rule that bypasses cache for the hostname, and Always Use HTTPS.

The token comes from CLOUDFLARE_API_TOKEN. It needs Zone Read, Cache Rules Edit and Zone Settings Edit.
Existing rules in the zone are never removed or reordered.
"""

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote

API = "https://api.cloudflare.com/client/v4"
CACHE_PHASE = "http_request_cache_settings"
RULE_DESCRIPTION = "Culvert: bypass cache"
ZONE_ID = re.compile(r"[0-9a-f]{32}")
HOSTNAME = re.compile(r"[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+")
USER_AGENT = "culvert-zone-setup"

Json = dict[str, Any]
Transport = Callable[[str, str, Json | None], tuple[int, Json]]


class ZoneError(Exception):
    """The Cloudflare API refused a call, or the arguments are not usable."""


def rule_expression(hostname: str) -> str:
    return f'(http.host eq "{hostname}")'


def desired_rule(hostname: str) -> Json:
    return {
        "description": RULE_DESCRIPTION,
        "expression": rule_expression(hostname),
        "action": "set_cache_settings",
        "action_parameters": {"cache": False},
        "enabled": True,
    }


def urllib_transport(token: str) -> Transport:
    def send(method: str, path: str, body: Json | None) -> tuple[int, Json]:
        data = None if body is None else json.dumps(body).encode()
        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "User-Agent": USER_AGENT,
        }
        request = urllib.request.Request(API + path, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                return response.status, _json(response.read())
        except urllib.error.HTTPError as exc:
            return exc.code, _json(exc.read())

    return send


def _json(raw: bytes) -> Json:
    try:
        parsed = json.loads(raw)
    except ValueError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _errors(doc: Json) -> str:
    messages = [str(e.get("message", e)) for e in doc.get("errors", []) if isinstance(e, dict)]
    return "; ".join(messages) or "no error message"


@dataclass
class Plan:
    """What differs from the wanted state, as steps. Each step is a method, path and body."""

    problems: list[str] = field(default_factory=list)
    writes: list[tuple[str, str, Json]] = field(default_factory=list)

    @property
    def compliant(self) -> bool:
        return not self.problems


def resolve_zone(call: Transport, zone: str) -> str:
    """The zone id for a zone id or a zone name."""
    if ZONE_ID.fullmatch(zone):
        return zone
    status, doc = call("GET", f"/zones?name={quote(zone)}", None)
    found = doc.get("result") or []
    if status != 200 or not found:
        raise ZoneError(f"zone lookup for {zone!r} failed: HTTP {status}, {_errors(doc)}")
    return str(found[0]["id"])


def plan_cache_rule(call: Transport, zone_id: str, hostname: str) -> Plan:
    plan = Plan()
    wanted = desired_rule(hostname)
    status, doc = call("GET", f"/zones/{zone_id}/rulesets/phases/{CACHE_PHASE}/entrypoint", None)
    if status == 404:
        plan.problems.append("no cache rule for the hostname (the zone has no cache rules yet)")
        plan.writes.append(
            (
                "PUT",
                f"/zones/{zone_id}/rulesets/phases/{CACHE_PHASE}/entrypoint",
                {"rules": [wanted]},
            )
        )
        return plan
    if status != 200:
        raise ZoneError(f"reading the cache rules failed: HTTP {status}, {_errors(doc)}")
    ruleset = doc.get("result", {})
    rules = ruleset.get("rules") or []
    for rule in rules:
        same_target = rule.get("expression") == wanted["expression"]
        ours = rule.get("description") == RULE_DESCRIPTION
        if not (same_target or ours):
            continue
        if _rule_matches(rule, wanted):
            return plan
        plan.problems.append("the cache rule for the hostname does not bypass the cache")
        path = f"/zones/{zone_id}/rulesets/{ruleset['id']}/rules/{rule['id']}"
        plan.writes.append(("PATCH", path, wanted))
        return plan
    plan.problems.append("no cache rule bypasses the cache for the hostname")
    plan.writes.append(("POST", f"/zones/{zone_id}/rulesets/{ruleset['id']}/rules", wanted))
    return plan


def _rule_matches(rule: Json, wanted: Json) -> bool:
    return (
        rule.get("action") == wanted["action"]
        and rule.get("action_parameters") == wanted["action_parameters"]
        and rule.get("expression") == wanted["expression"]
        and rule.get("enabled", True) is True
    )


def plan_https(call: Transport, zone_id: str) -> Plan:
    plan = Plan()
    status, doc = call("GET", f"/zones/{zone_id}/settings/always_use_https", None)
    if status != 200:
        raise ZoneError(f"reading Always Use HTTPS failed: HTTP {status}, {_errors(doc)}")
    if doc.get("result", {}).get("value") != "on":
        plan.problems.append("Always Use HTTPS is off")
        plan.writes.append(
            ("PATCH", f"/zones/{zone_id}/settings/always_use_https", {"value": "on"})
        )
    return plan


def build_plan(call: Transport, zone: str, hostname: str) -> Plan:
    """Read the zone and return what has to change. Makes no write call."""
    zone_id = resolve_zone(call, zone)
    cache = plan_cache_rule(call, zone_id, hostname)
    https = plan_https(call, zone_id)
    return Plan(cache.problems + https.problems, cache.writes + https.writes)


def apply_plan(call: Transport, plan: Plan) -> None:
    for method, path, body in plan.writes:
        status, doc = call(method, path, body)
        if status not in (200, 201) or doc.get("success") is False:
            raise ZoneError(f"{method} {_redact_zone(path)} failed: HTTP {status}, {_errors(doc)}")


def _redact_zone(path: str) -> str:
    return re.sub(r"/zones/[0-9a-f]{32}", "/zones/<zone>", path)


def run(
    call: Transport,
    zone: str,
    hostname: str,
    dry_run: bool,
    check: bool,
    out: Callable[[str], None],
) -> int:
    plan = build_plan(call, zone, hostname)
    if plan.compliant:
        out(f"{hostname}: cache bypass and Always Use HTTPS are already set")
        return 0
    for problem in plan.problems:
        out(f"{hostname}: {problem}")
    if check:
        return 1
    for method, path, body in plan.writes:
        out(
            f"{'would run' if dry_run else 'running'}: {method} {_redact_zone(path)} {json.dumps(body)}"
        )
    if dry_run:
        return 0
    apply_plan(call, plan)
    again = build_plan(call, zone, hostname)
    if not again.compliant:
        raise ZoneError("the zone still differs after the changes: " + "; ".join(again.problems))
    out(f"{hostname}: changed and verified")
    return 0


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("zone", help="zone name or zone id")
    parser.add_argument("hostname", help="the relay hostname")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="print the changes, make none")
    mode.add_argument("--check", action="store_true", help="only verify; exit 1 when it differs")
    args = parser.parse_args(argv[1:])
    token = os.environ.get("CLOUDFLARE_API_TOKEN", "")
    if not token:
        print("CLOUDFLARE_API_TOKEN is not set", file=sys.stderr)
        return 2
    if not HOSTNAME.fullmatch(args.hostname):
        print("the hostname is not a valid DNS name", file=sys.stderr)
        return 2
    try:
        return run(
            urllib_transport(token), args.zone, args.hostname, args.dry_run, args.check, print
        )
    except ZoneError as exc:
        print(f"zone setup failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))

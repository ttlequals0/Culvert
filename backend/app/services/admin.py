"""What the admin routes do, with no web framework: bans, limits, health and metrics.

A ban or a limit change is written to D1 first and then pushed to the instance's Durable Object,
which closes its socket at once. If the push fails the D1 change still holds and the object
picks it up at its next connect or daily check.
"""

import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from app.config import Secrets, Settings
from app.core import bans, instances
from app.core.bans import BanKind
from app.core.database import Database
from app.core.identity import is_hex64, sha256_hex
from app.services import limits, maintenance
from app.utils.clock import day_of

Signal = Callable[[str], Awaitable[bool]]

TOKEN_IN_URL = re.compile(r"/r/([0-9a-fA-F]{64})(?=[/?#]|$)")
SECRET_SHAPED = re.compile(r"[0-9a-fA-F]{32,}|://")
DEFAULT_REASON = "takedown"
REASON_MAX = 200
TOP_INSTANCES = 20
OFFLINE_CLASSES = ("offline", "limited")


@dataclass(frozen=True)
class AdminContext:
    """What a request needs: the database, the settings, a way to reach an object and the clock."""

    db: Database
    settings: Settings
    secrets: Secrets
    signal: Signal
    now: float


@dataclass(frozen=True)
class BanResult:
    kind: BanKind
    hash: str
    banned: bool
    notified: int  # instances whose object was told, and answered


def token_hash_from_url(url: str) -> str | None:
    """The SHA-256 of the route token inside a pasted feed address, or None when it holds none."""
    found = TOKEN_IN_URL.search(url)
    return None if found is None else sha256_hex(found.group(1).lower())


def reason_ok(reason: str) -> bool:
    """A reason is free text, but never an address or a long hex value."""
    return 0 < len(reason) <= REASON_MAX and SECRET_SHAPED.search(reason) is None


async def _notify(ctx: AdminContext, token_hashes: list[str]) -> int:
    done = 0
    for token_hash in token_hashes:
        try:
            done += int(await ctx.signal(token_hash))
        except Exception:
            continue
    return done


async def _instances_on_network(ctx: AdminContext, ip_hash: str) -> list[str]:
    rows = await ctx.db.fetch_all(
        "SELECT token_hash FROM instances WHERE last_ip_hash = ? AND tombstone = 0 LIMIT 500",
        [ip_hash],
    )
    return [row["token_hash"] for row in rows]


async def _targets(ctx: AdminContext, kind: BanKind, value: str, banned: bool) -> list[str]:
    """The registered instances whose objects must hear of a ban change. Mirrors it in D1."""
    if kind is BanKind.IP:
        await ctx.db.execute(
            "UPDATE instances SET banned = EXISTS ("
            "SELECT 1 FROM bans WHERE (kind = 'token' AND hash = instances.token_hash) "
            "OR (kind = 'ip' AND hash = instances.last_ip_hash)) "
            "WHERE last_ip_hash = ? AND tombstone = 0",
            [value],
        )
        return await _instances_on_network(ctx, value)
    row = await instances.lookup(ctx.db, value)
    if row is None or row.tombstone:
        return []
    # A lifted token ban leaves the flag set while a network ban still covers the instance.
    covered = banned or await bans.is_banned(ctx.db, value, row.last_ip_hash)
    await instances.set_banned(ctx.db, value, covered)
    return [value]


async def ban(ctx: AdminContext, kind: BanKind, value: str, reason: str) -> BanResult:
    """Ban a token hash or a network hash and close the sockets it covers."""
    await bans.add(ctx.db, kind, value, reason, day_of(ctx.now))
    return BanResult(kind, value, True, await _notify(ctx, await _targets(ctx, kind, value, True)))


async def unban(ctx: AdminContext, kind: BanKind, value: str) -> BanResult | None:
    """Lift a ban. None when there was no such ban."""
    if not await bans.remove(ctx.db, kind, value):
        return None
    return BanResult(
        kind, value, False, await _notify(ctx, await _targets(ctx, kind, value, False))
    )


async def ban_from_url(ctx: AdminContext, url: str, reason: str) -> BanResult | None:
    """Ban the instance behind a feed address. Only the token hash is kept; the address is not."""
    token_hash = token_hash_from_url(url)
    return None if token_hash is None else await ban(ctx, BanKind.TOKEN, token_hash, reason)


class NoNetwork:
    """An instance with no recorded network: it connected in development mode, or its record expired."""


async def ban_network_of_instance(
    ctx: AdminContext, token_hash: str, reason: str
) -> BanResult | NoNetwork | None:
    """Ban the network an instance last connected from. None when the instance is unknown."""
    row = await instances.lookup(ctx.db, token_hash)
    if row is None or row.tombstone:
        return None
    if row.last_ip_hash is None:
        return NoNetwork()
    return await ban(ctx, BanKind.IP, row.last_ip_hash, reason)


@dataclass(frozen=True)
class LimitsChange:
    streams: int | None
    requests: int | None
    bytes: int | None


async def set_instance_limits(
    ctx: AdminContext, token_hash: str, change: LimitsChange
) -> bool | None:
    """Replace one instance's overrides. None when it is unknown, else whether its object heard."""
    row = await instances.lookup(ctx.db, token_hash)
    if row is None or row.tombstone:
        return None
    await instances.set_overrides(ctx.db, token_hash, change.streams, change.requests, change.bytes)
    return bool(await _notify(ctx, [token_hash]))


async def kill_switch_state(ctx: AdminContext) -> dict[str, bool]:
    """The Worker var, the runtime flag and the effective value. The var forces it on."""
    runtime = await instances.kill_switch_on(ctx.db)
    var = ctx.settings.quotas.kill_switch
    return {"killSwitch": var or runtime, "killSwitchVar": var, "killSwitchRuntime": runtime}


async def set_kill_switch(ctx: AdminContext, enabled: bool) -> dict[str, bool]:
    """Set or clear the runtime flag. It takes effect on the next request, with no deploy."""
    await instances.set_kill_switch(ctx.db, enabled)
    return await kill_switch_state(ctx)


async def global_limits(ctx: AdminContext) -> dict[str, object]:
    """The defaults every instance gets and the kill switch state."""
    settings = ctx.settings
    return {
        "maxStreams": settings.limits.max_streams,
        "dailyRequests": settings.quotas.daily_requests,
        "dailyBytes": settings.quotas.daily_bytes,
        "registrationsPerIpPerDay": settings.quotas.registrations_per_ip_day,
        **await kill_switch_state(ctx),
        "provisional": True,
    }


async def instance_view(ctx: AdminContext, token_hash: str) -> dict[str, object] | None:
    row = await instances.lookup(ctx.db, token_hash)
    if row is None:
        return None
    overrides = limits.Overrides(
        row.streams_override, row.daily_requests_override, row.daily_bytes_override
    )
    eff = limits.effective(ctx.settings, overrides)
    today = await ctx.db.fetch_one(
        "SELECT requests, bytes, active_seconds, peak_streams FROM usage "
        "WHERE token_hash = ? AND day = ?",
        [token_hash, day_of(ctx.now)],
    )
    return {
        "tokenHash": row.token_hash,
        "registeredDay": row.registered_day,
        "lastConnectedDay": row.last_connected_day,
        "expired": row.tombstone,
        "banned": row.banned,
        "overrides": {
            "streams": row.streams_override,
            "dailyRequests": row.daily_requests_override,
            "dailyBytes": row.daily_bytes_override,
        },
        "effective": {
            "maxStreams": eff.max_streams,
            "dailyRequests": eff.daily_requests,
            "dailyBytes": eff.daily_bytes,
        },
        "usageToday": None if today is None else dict(today),
    }


async def health(ctx: AdminContext, version: str) -> dict[str, object]:
    """Liveness plus what the stored counts say. There is no live socket count: see the docs."""
    day = day_of(ctx.now)
    instances = await ctx.db.fetch_one(maintenance.TOTAL_AND_CONNECTED_SQL, [day])
    traffic = await ctx.db.fetch_one("SELECT COUNT(*) AS n FROM usage WHERE day = ?", [day])
    requests = await ctx.db.fetch_one(
        "SELECT COALESCE(SUM(requests), 0) AS n FROM usage WHERE day = ?", [day]
    )
    rows = await ctx.db.fetch_all(
        "SELECT name, value FROM relay_counters WHERE window = ? AND name LIKE 'error:%'", [day]
    )
    errors = {row["name"].removeprefix("error:"): int(row["value"]) for row in rows}
    reached = (int(requests["n"]) if requests else 0) + sum(
        errors.get(name, 0) for name in OFFLINE_CLASSES
    )
    return {
        "status": "ok",
        "version": version,
        "environment": ctx.settings.environment,
        "day": day,
        "instancesTotal": int(instances["total"]) if instances else 0,
        "instancesSeenToday": int(instances["connected"]) if instances else 0,
        "instancesWithTrafficToday": int(traffic["n"]) if traffic else 0,
        "listenerRequestsToday": reached,
        "errorsToday": errors,
        "errorPercentToday": {
            name: round(100 * count / reached, 2) if reached else 0.0
            for name, count in sorted(errors.items())
        },
    }


async def metrics(ctx: AdminContext) -> dict[str, object]:
    """Today's totals against the daily caps, and the busiest instances. Lags by one flush."""
    day = day_of(ctx.now)
    totals = await maintenance.todays_totals(ctx.db, ctx.settings, day)
    caps = [
        {
            "cap": name,
            "used": round(used, 1),
            "limit": cap,
            "percent": round(100 * used / cap, 1) if cap else 0.0,
        }
        for name, used, cap in maintenance.cap_figures(totals, ctx.settings.caps)
    ]
    top = await ctx.db.fetch_all(
        "SELECT token_hash, requests, bytes, active_seconds, peak_streams FROM usage "
        "WHERE day = ? ORDER BY bytes DESC, requests DESC LIMIT ?",
        [day, TOP_INSTANCES],
    )
    return {
        "day": day,
        "requests": totals.worker_requests,
        "bytes": totals.bytes,
        "activeSeconds": int(totals.do_gb_s / maintenance.GB_PER_OBJECT),
        "caps": caps,
        "instances": [
            {
                "tokenHash": row["token_hash"],
                "requests": row["requests"],
                "bytes": row["bytes"],
                "activeSeconds": row["active_seconds"],
                "peakStreams": row["peak_streams"],
            }
            for row in top
        ],
        "lagSeconds": ctx.settings.timing.flush_interval_s,
        "estimated": True,
    }


def valid_hash(value: str) -> bool:
    return is_hex64(value)

"""The admin routes. Thin: every one calls a function in app.services.admin."""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Path
from fastapi.responses import JSONResponse

from app.api.admin.auth import context, no_store, require_admin
from app.api.admin.models import (
    BanEntry,
    BanFromUrlRequest,
    BanList,
    BanRequest,
    BanResponse,
    GlobalLimits,
    Health,
    InstanceView,
    KillSwitchRequest,
    KillSwitchResponse,
    LimitsRequest,
    LimitsResponse,
    Metrics,
    Problem,
)
from app.core import bans
from app.core.bans import BanKind
from app.services import admin
from app.services.admin import AdminContext, BanResult, LimitsChange
from app.version import __version__

router = APIRouter(dependencies=[Depends(no_store), Depends(require_admin)])
Ctx = Annotated[AdminContext, Depends(context)]
Hash = Annotated[str, Path(pattern=r"^[0-9a-f]{64}$")]
UNAUTHORIZED: dict[int | str, dict[str, Any]] = {401: {"model": Problem}}
NOT_FOUND: dict[int | str, dict[str, Any]] = {**UNAUTHORIZED, 404: {"model": Problem}}
INVALID: dict[int | str, dict[str, Any]] = {**UNAUTHORIZED, 422: {"model": Problem}}


def problem(status: int, error: str) -> JSONResponse:
    return JSONResponse({"error": error}, status_code=status, headers={"Cache-Control": "no-store"})


def answered(result: BanResult) -> BanResponse:
    return BanResponse(
        kind=result.kind.value, hash=result.hash, banned=result.banned, notified=result.notified
    )


@router.get(
    "/limits",
    operation_id="admin_get_limits",
    response_model=GlobalLimits,
    responses=UNAUTHORIZED,
)
async def get_limits(ctx: Ctx) -> dict[str, object]:
    """The limits every instance gets, and the kill switch as the var, the runtime flag and the effective value."""
    return await admin.global_limits(ctx)


@router.put(
    "/limits/kill-switch",
    operation_id="admin_set_kill_switch",
    response_model=KillSwitchResponse,
    responses=INVALID,
)
async def set_kill_switch(body: KillSwitchRequest, ctx: Ctx) -> dict[str, bool]:
    """Turn the runtime kill switch on or off. The `KILL_SWITCH` var still forces it on."""
    return await admin.set_kill_switch(ctx, body.enabled)


@router.get(
    "/instances/{token_hash}",
    operation_id="admin_get_instance",
    response_model=InstanceView,
    responses=NOT_FOUND,
)
async def get_instance(token_hash: Hash, ctx: Ctx) -> Any:
    """One instance by token hash: its overrides, the limits in force and today's usage."""
    view = await admin.instance_view(ctx, token_hash)
    return view if view is not None else problem(404, "not_found")


@router.put(
    "/instances/{token_hash}/limits",
    operation_id="admin_set_instance_limits",
    response_model=LimitsResponse,
    responses={**NOT_FOUND, 422: {"model": Problem}},
)
async def set_instance_limits(token_hash: Hash, body: LimitsRequest, ctx: Ctx) -> Any:
    """Replace an instance's overrides for streams, daily requests and daily bytes."""
    change = LimitsChange(body.streams, body.dailyRequests, body.dailyBytes)
    notified = await admin.set_instance_limits(ctx, token_hash, change)
    if notified is None:
        return problem(404, "not_found")
    return LimitsResponse(tokenHash=token_hash, notified=notified)


@router.get("/bans", operation_id="admin_list_bans", response_model=BanList, responses=UNAUTHORIZED)
async def list_bans(ctx: Ctx) -> BanList:
    """Every ban, newest first."""
    rows = await bans.listing(ctx.db)
    return BanList(
        bans=[
            BanEntry(kind=r["kind"], hash=r["hash"], reason=r["reason"], bannedDay=r["banned_day"])
            for r in rows
        ]
    )


@router.post(
    "/bans/from-url",
    operation_id="admin_ban_from_url",
    response_model=BanResponse,
    responses=INVALID,
)
async def ban_from_url(body: BanFromUrlRequest, ctx: Ctx) -> Any:
    """Ban the instance behind a reported feed address. Only the token hash is stored."""
    if not admin.reason_ok(body.reason):
        return problem(422, "invalid_reason")
    result = await admin.ban_from_url(ctx, body.url, body.reason)
    return answered(result) if result is not None else problem(422, "no_token_in_url")


@router.post(
    "/bans/tokens/{token_hash}",
    operation_id="admin_ban_token",
    response_model=BanResponse,
    responses=INVALID,
)
async def ban_token(token_hash: Hash, body: BanRequest, ctx: Ctx) -> Any:
    """Ban a token hash and close that instance's socket with 4002."""
    if not admin.reason_ok(body.reason):
        return problem(422, "invalid_reason")
    return answered(await admin.ban(ctx, BanKind.TOKEN, token_hash, body.reason))


@router.delete(
    "/bans/tokens/{token_hash}",
    operation_id="admin_unban_token",
    response_model=BanResponse,
    responses=NOT_FOUND,
)
async def unban_token(token_hash: Hash, ctx: Ctx) -> Any:
    """Lift a ban on a token hash."""
    result = await admin.unban(ctx, BanKind.TOKEN, token_hash)
    return answered(result) if result is not None else problem(404, "not_found")


@router.post(
    "/bans/networks/{ip_hash}",
    operation_id="admin_ban_network",
    response_model=BanResponse,
    responses=INVALID,
)
async def ban_network(ip_hash: Hash, body: BanRequest, ctx: Ctx) -> Any:
    """Ban a network hash. It refuses new connects and closes sockets last seen on that network."""
    if not admin.reason_ok(body.reason):
        return problem(422, "invalid_reason")
    return answered(await admin.ban(ctx, BanKind.IP, ip_hash, body.reason))


@router.post(
    "/bans/networks/from-instance/{token_hash}",
    operation_id="admin_ban_network_of_instance",
    response_model=BanResponse,
    responses={**NOT_FOUND, **INVALID, 409: {"model": Problem}},
)
async def ban_network_of_instance(token_hash: Hash, body: BanRequest, ctx: Ctx) -> Any:
    """Ban the network an instance last connected from. 409 when no network is recorded for it."""
    if not admin.reason_ok(body.reason):
        return problem(422, "invalid_reason")
    result = await admin.ban_network_of_instance(ctx, token_hash, body.reason)
    if result is None:
        return problem(404, "not_found")
    if isinstance(result, admin.NoNetwork):
        return problem(409, "no_network_recorded")
    return answered(result)


@router.delete(
    "/bans/networks/{ip_hash}",
    operation_id="admin_unban_network",
    response_model=BanResponse,
    responses=NOT_FOUND,
)
async def unban_network(ip_hash: Hash, ctx: Ctx) -> Any:
    """Lift a ban on a network hash."""
    result = await admin.unban(ctx, BanKind.IP, ip_hash)
    return answered(result) if result is not None else problem(404, "not_found")


@router.get("/health", operation_id="admin_health", response_model=Health, responses=UNAUTHORIZED)
async def get_health(ctx: Ctx) -> dict[str, object]:
    """Relay liveness, instances seen today and the day's error counts by class."""
    return await admin.health(ctx, __version__)


@router.get(
    "/metrics", operation_id="admin_metrics", response_model=Metrics, responses=UNAUTHORIZED
)
async def get_metrics(ctx: Ctx) -> dict[str, object]:
    """Today's totals against the daily caps and the busiest instances. Lags by one flush."""
    return await admin.metrics(ctx)

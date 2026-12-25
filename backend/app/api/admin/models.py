"""Request and response models of the admin API."""

from typing import Annotated

from pydantic import BaseModel, Field, StrictBool, StringConstraints

Sha256Hex = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
PositiveInt = Annotated[int, Field(gt=0, le=2**53 - 1)]


class BanRequest(BaseModel):
    reason: str = Field(default="takedown", min_length=1, max_length=200)


class BanFromUrlRequest(BaseModel):
    """A feed address as a reporter pasted it, with or without the key."""

    url: str = Field(min_length=1, max_length=4096)
    reason: str = Field(default="takedown", min_length=1, max_length=200)


class BanResponse(BaseModel):
    kind: str
    hash: Sha256Hex
    banned: bool
    notified: int = Field(description="Instances whose Durable Object was told and answered.")


class BanEntry(BaseModel):
    kind: str
    hash: Sha256Hex
    reason: str
    bannedDay: str


class BanList(BaseModel):
    bans: list[BanEntry]


class LimitsRequest(BaseModel):
    """Per-instance overrides. A null field removes that override."""

    streams: PositiveInt | None = None
    dailyRequests: PositiveInt | None = None
    dailyBytes: PositiveInt | None = None


class LimitsResponse(BaseModel):
    tokenHash: Sha256Hex
    notified: bool


class GlobalLimits(BaseModel):
    maxStreams: int
    dailyRequests: int
    dailyBytes: int
    registrationsPerIpPerDay: int
    killSwitch: bool = Field(description="The effective value: the var or the runtime flag.")
    killSwitchVar: bool
    killSwitchRuntime: bool
    provisional: bool


class KillSwitchRequest(BaseModel):
    enabled: StrictBool


class KillSwitchResponse(BaseModel):
    killSwitch: bool
    killSwitchVar: bool
    killSwitchRuntime: bool


class InstanceView(BaseModel):
    tokenHash: Sha256Hex
    registeredDay: str
    lastConnectedDay: str
    expired: bool
    banned: bool
    overrides: dict[str, int | None]
    effective: dict[str, int]
    usageToday: dict[str, int] | None


class Health(BaseModel):
    status: str
    version: str
    environment: str
    day: str
    instancesTotal: int
    instancesSeenToday: int
    instancesWithTrafficToday: int
    listenerRequestsToday: int
    errorsToday: dict[str, int]
    errorPercentToday: dict[str, float]


class CapUse(BaseModel):
    cap: str
    used: float
    limit: int
    percent: float


class InstanceUsage(BaseModel):
    tokenHash: Sha256Hex
    requests: int
    bytes: int
    activeSeconds: int
    peakStreams: int


class Metrics(BaseModel):
    day: str
    requests: int
    bytes: int
    activeSeconds: int
    caps: list[CapUse]
    instances: list[InstanceUsage]
    lagSeconds: int
    estimated: bool


class Problem(BaseModel):
    error: str

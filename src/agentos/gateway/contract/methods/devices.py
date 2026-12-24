"""Contract of the methods ``agentos.gateway.rpc_devices`` registers."""

from __future__ import annotations

from agentos.gateway.contract.spec import MethodSpec, WireModel


class DeviceSessionParams(WireModel):
    rotate: bool = False


class DeviceSessionResult(WireModel):
    session: str
    expiresAt: int  # noqa: N815 - wire name
    header: str


class DeviceSessionRevokeParams(WireModel):
    deviceId: str | None = None  # noqa: N815 - wire name


class DeviceSessionRevokeResult(WireModel):
    deviceId: str  # noqa: N815 - wire name
    ended: int


SPECS: dict[str, MethodSpec] = {
    "devices.session.create": MethodSpec(params=DeviceSessionParams, result=DeviceSessionResult),
    "devices.session.revoke": MethodSpec(
        params=DeviceSessionRevokeParams, result=DeviceSessionRevokeResult
    ),
}

PENDING: frozenset[str] = frozenset(
    {
        "devices.challenge",
        "devices.enroll.complete",
        "devices.list",
        "devices.pair.mint",
        "devices.revoke",
    }
)

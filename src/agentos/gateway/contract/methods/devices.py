"""Contract of the methods ``agentos.gateway.rpc_devices`` registers."""

from __future__ import annotations

from agentos.gateway.contract.spec import MethodSpec, NoParams, WireModel


class DeviceTarget(WireModel):
    deviceId: str  # noqa: N815 - wire name


class TokenRevoked(DeviceTarget):
    epoch: int


class TokenRotated(TokenRevoked):
    device_token: str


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


class PairRequestParams(WireModel):
    pubkey: str
    label: str = ""


class RequestId(WireModel):
    requestId: str  # noqa: N815 - wire name


class PendingDevice(RequestId):
    deviceId: str  # noqa: N815 - wire name
    label: str
    expiresInMs: int  # noqa: N815 - wire name


class PendingDevices(WireModel):
    requests: list[PendingDevice]


class PairApproveParams(RequestId):
    password: str | None = None


class PairCode(WireModel):
    code: str
    expiresInMs: int  # noqa: N815 - wire name


class PairRejected(WireModel):
    rejected: str


SPECS: dict[str, MethodSpec] = {
    "devices.pair.request": MethodSpec(params=PairRequestParams, result=PendingDevice),
    "devices.pair.list": MethodSpec(params=NoParams, result=PendingDevices),
    "devices.pair.approve": MethodSpec(params=PairApproveParams, result=PairCode),
    "devices.pair.reject": MethodSpec(params=RequestId, result=PairRejected),
    "devices.token.rotate": MethodSpec(params=DeviceTarget, result=TokenRotated),
    "devices.token.revoke": MethodSpec(params=DeviceTarget, result=TokenRevoked),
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

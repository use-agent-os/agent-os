"""CLI: agentos devices -- pair machines with a gateway that requires paired devices.

On the machine that runs the gateway (your own terminal, not an agent's):

    agentos devices pair [--label NAME]   print a pairing code (asks the vault password)
    agentos devices list                  the paired devices
    agentos devices revoke DEVICE_ID      end one: its sessions and connections close
    agentos devices revoke-sessions DEVICE_ID   end HTTP sessions and keep the pairing
    agentos devices reset                 forget every device (gateway stopped; vault password)

``pair``, ``list`` and ``revoke`` also work from a machine already paired with
the gateway: ``pair`` is then sent as a request this machine's key signs, and
no vault password is asked. A paired device can revoke only itself.

On the machine being paired, with the gateway elsewhere:

    agentos devices enroll --code CODE    make this machine's key and pair it

See ``agentos.gateway.devices`` for what a paired device is, and
``docs/remote-access.md#paired-devices`` for when one is needed.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import typer

from agentos.cli.output import emit_error

app = typer.Typer(
    help="Pair this machine or another one with a gateway, and list or revoke paired devices."
)

_GATEWAY_URL = typer.Option(None, "--gateway-url", help="Gateway WebSocket URL.")
_CONFIG = typer.Option(None, "--config", help="Config file to read the gateway address from.")
_JSON = typer.Option(False, "--json", help="Print the result as JSON.")


def _target(gateway_url: str | None, config_path: Path | None) -> str:
    from agentos.cli.gateway_rpc import _target_gateway_url

    return _target_gateway_url(gateway_url=gateway_url, config_path=config_path)


def _require_owner(
    gateway_url: str | None, config_path: Path | None, *, paired_device: bool = False
) -> bool:
    """These commands are the owner's. Returns whether the gateway is on this machine.

    ``paired_device`` lets a machine paired with a gateway elsewhere through:
    the gateway then decides, on the key that signs the connection.
    """
    from agentos.cli import device_key
    from agentos.cli.gateway_client import agent_session_marker, gateway_base_is_local

    if agent_session_marker() is not None:
        emit_error("Pairing and revoking devices is the user's: this is an agent's session.")
        raise typer.Exit(1)
    if gateway_base_is_local(_target(gateway_url, config_path)):
        return True
    if paired_device and device_key.paired_gateways():
        return False
    emit_error(
        "Run this on the machine that runs the gateway (or use the desktop app there)"
        + (
            ", or from a machine paired with it (`agentos devices enroll`)."
            if paired_device
            else "."
        )
    )
    raise typer.Exit(1)


def _call(
    method: str,
    params: dict[str, Any],
    *,
    gateway_url: str | None,
    config_path: Path | None,
    json_output: bool,
) -> dict[str, Any]:
    from agentos.cli.gateway_rpc import run_gateway_sync

    async def action(client: Any) -> Any:
        return await client.call(method, params)

    payload = run_gateway_sync(
        action,
        gateway_url=gateway_url,
        config_path=config_path,
        json_output=json_output,
        pairing_code=params.get("code") if method == "devices.enroll.complete" else None,
    )
    return payload if isinstance(payload, dict) else {}


@app.command("pair")
def pair_command(
    label: str = typer.Option("", "--label", help="A name for the device being paired."),
    gateway_url: str | None = _GATEWAY_URL,
    config_path: Path | None = _CONFIG,
    json_output: bool = _JSON,
) -> None:
    """Print a single-use pairing code (about two minutes) for one new device."""
    from agentos.cli.wallet_cmd import read_password

    params: dict[str, Any] = {"label": label}
    if _require_owner(gateway_url, config_path, paired_device=True):
        params["password"] = read_password("Vault password", json_output=json_output)
    # From a paired machine the request is signed instead (see GatewayClient).
    payload = _call(
        "devices.pair.mint",
        params,
        gateway_url=gateway_url,
        config_path=config_path,
        json_output=json_output,
    )
    _show_code(payload, json_output)


def _show_code(payload: dict[str, Any], json_output: bool) -> None:
    code = payload.get("code")
    if not isinstance(code, str) or not code:
        emit_error("The gateway did not issue a pairing code.", json_output=json_output)
        raise typer.Exit(1)
    seconds = int(payload.get("expiresInMs") or 0) // 1000
    if json_output:
        typer.echo(json.dumps({"code": code, "expiresInSeconds": seconds}))
        return
    typer.echo(f"Pairing code: {code[:4]}-{code[4:]}")
    typer.echo(f"Good for one device, for {seconds} seconds. On the device being paired:")
    typer.echo(
        f"  agentos devices enroll --code {code[:4]}-{code[4:]} --gateway-url <this gateway>"
    )


@app.command("request")
def request_command(
    label: str = typer.Option("", "--label", help="A name for this machine."),
    gateway_url: str | None = _GATEWAY_URL,
    config_path: Path | None = _CONFIG,
    json_output: bool = _JSON,
) -> None:
    """Ask the gateway owner for a pairing code bound to this machine's key."""
    from agentos.cli import device_key
    from agentos.cli.gateway_client import agent_session_marker, gateway_base_is_local

    if agent_session_marker() is not None or gateway_base_is_local(
        _target(gateway_url, config_path)
    ):
        emit_error(
            "Request pairing from your own terminal on the remote machine.", json_output=json_output
        )
        raise typer.Exit(1)
    key = device_key.ensure_key()
    result = _call(
        "devices.pair.request",
        {"label": label, "pubkey": device_key.public_key_b64(key)},
        gateway_url=gateway_url,
        config_path=config_path,
        json_output=json_output,
    )
    if result.get("deviceId") != device_key.device_id(key) or not result.get("requestId"):
        emit_error("The gateway did not confirm the request.", json_output=json_output)
        raise typer.Exit(1)
    if json_output:
        typer.echo(json.dumps(result))
        return
    typer.echo(f"Request {result['requestId']} for device {result['deviceId']}.")
    typer.echo("Compare both IDs with the owner before approval. The request expires in 5 minutes.")


@app.command("pending")
def pending_command(
    gateway_url: str | None = _GATEWAY_URL,
    config_path: Path | None = _CONFIG,
    json_output: bool = _JSON,
) -> None:
    """List pending requests on the gateway host. Check both IDs with the requester."""
    _require_owner(gateway_url, config_path)
    result = _call(
        "devices.pair.list",
        {},
        gateway_url=gateway_url,
        config_path=config_path,
        json_output=json_output,
    )
    if json_output:
        typer.echo(json.dumps(result))
        return
    if not result.get("requests"):
        typer.echo("No pending pairing requests.")
    for item in result.get("requests", []):
        typer.echo(f"{item['requestId']}  {item['deviceId']}  {item['label']}")


@app.command("approve")
def approve_command(
    request_id: str,
    gateway_url: str | None = _GATEWAY_URL,
    config_path: Path | None = _CONFIG,
    json_output: bool = _JSON,
) -> None:
    """Approve a verified request on the host and print its single-use code."""
    from agentos.cli.wallet_cmd import read_password

    _require_owner(gateway_url, config_path)
    password = read_password("Vault password", json_output=json_output)
    result = _call(
        "devices.pair.approve",
        {"requestId": request_id, "password": password},
        gateway_url=gateway_url,
        config_path=config_path,
        json_output=json_output,
    )
    _show_code(result, json_output)


@app.command("reject")
def reject_command(
    request_id: str,
    gateway_url: str | None = _GATEWAY_URL,
    config_path: Path | None = _CONFIG,
    json_output: bool = _JSON,
) -> None:
    """Discard a pending request on the gateway host."""
    _require_owner(gateway_url, config_path)
    result = _call(
        "devices.pair.reject",
        {"requestId": request_id},
        gateway_url=gateway_url,
        config_path=config_path,
        json_output=json_output,
    )
    typer.echo(json.dumps(result) if json_output else f"Rejected {request_id}.")


@app.command("list")
def list_command(
    gateway_url: str | None = _GATEWAY_URL,
    config_path: Path | None = _CONFIG,
    json_output: bool = _JSON,
) -> None:
    """List the devices paired with the gateway."""
    payload = _call(
        "devices.list",
        {},
        gateway_url=gateway_url,
        config_path=config_path,
        json_output=json_output,
    )
    if json_output:
        typer.echo(json.dumps(payload))
        return
    devices = payload.get("devices") or []
    if payload.get("state") == "tampered":
        typer.echo("The paired-devices file failed its integrity check: no device is accepted.")
    if not devices:
        typer.echo("No paired devices.")
        return
    for device in devices:
        mark = "  (this machine)" if device.get("current") else ""
        typer.echo(f"{device.get('deviceId')}  {device.get('label')}{mark}")


@app.command("revoke")
def revoke_command(
    device_id: str = typer.Argument(..., help="The device id `agentos devices list` shows."),
    gateway_url: str | None = _GATEWAY_URL,
    config_path: Path | None = _CONFIG,
    json_output: bool = _JSON,
) -> None:
    """End a paired device: its sessions and open connections close at once."""
    _require_owner(gateway_url, config_path, paired_device=True)
    payload = _call(
        "devices.revoke",
        {"deviceId": device_id},
        gateway_url=gateway_url,
        config_path=config_path,
        json_output=json_output,
    )
    if json_output:
        typer.echo(json.dumps(payload))
        return
    typer.echo(f"Revoked {payload.get('revoked', device_id)}.")


@app.command("rotate-token")
def rotate_token_command(
    device_id: str = typer.Argument(...),
    gateway_url: str | None = _GATEWAY_URL,
    config_path: Path | None = _CONFIG,
    json_output: bool = _JSON,
) -> None:
    """End this device's connections and print a replacement secret. Host only."""
    _require_owner(gateway_url, config_path)
    payload = _call(
        "devices.token.rotate",
        {"deviceId": device_id},
        gateway_url=gateway_url,
        config_path=config_path,
        json_output=json_output,
    )
    typer.echo(json.dumps(payload) if json_output else payload["device_token"])


@app.command("revoke-token")
def revoke_token_command(
    device_id: str = typer.Argument(...),
    gateway_url: str | None = _GATEWAY_URL,
    config_path: Path | None = _CONFIG,
    json_output: bool = _JSON,
) -> None:
    """Suspend one device until the host rotates its token. Host only."""
    _require_owner(gateway_url, config_path)
    payload = _call(
        "devices.token.revoke",
        {"deviceId": device_id},
        gateway_url=gateway_url,
        config_path=config_path,
        json_output=json_output,
    )
    typer.echo(json.dumps(payload) if json_output else f"Suspended {device_id}.")


@app.command("revoke-sessions")
def revoke_sessions_command(
    device_id: str | None = typer.Argument(None, help="Omit only on the paired machine itself."),
    gateway_url: str | None = _GATEWAY_URL,
    config_path: Path | None = _CONFIG,
    json_output: bool = _JSON,
) -> None:
    """End HTTP sessions while keeping the device paired. A remote device can end only its own."""
    local = _require_owner(gateway_url, config_path, paired_device=True)
    if local and device_id is None:
        emit_error("Give a DEVICE_ID from agentos devices list.", json_output=json_output)
        raise typer.Exit(1)
    payload = _call(
        "devices.session.revoke",
        {"deviceId": device_id} if device_id is not None else {},
        gateway_url=gateway_url,
        config_path=config_path,
        json_output=json_output,
    )
    if json_output:
        typer.echo(json.dumps(payload))
        return
    typer.echo(
        f"Ended {payload['ended']} HTTP session(s). Device {payload['deviceId']} stays paired."
    )


@app.command("enroll")
def enroll_command(
    code: str = typer.Option(..., "--code", help="The code `agentos devices pair` printed."),
    label: str = typer.Option(
        "", "--label", help="A name for this machine, used when `pair` gave none."
    ),
    new_key: bool = typer.Option(
        False,
        "--new-key",
        help="Pair with a new key for this machine: needed after a gateway revoked the old "
        "one. The old key is replaced only once the gateway has paired the new one; other "
        "gateways paired with the old key then have to pair this machine again.",
    ),
    gateway_url: str | None = _GATEWAY_URL,
    config_path: Path | None = _CONFIG,
    json_output: bool = _JSON,
) -> None:
    """Pair this machine with a gateway on another machine."""
    from agentos.cli import device_key
    from agentos.cli.gateway_client import agent_session_marker, gateway_base_is_local

    if agent_session_marker() is not None:
        emit_error("Pairing a device is the user's: this is an agent's session.")
        raise typer.Exit(1)
    url = _target(gateway_url, config_path)
    # The gateway cannot tell (behind a proxy every client is loopback), so the
    # check is here: a key on the gateway's own machine is one an agent's shell
    # there could reach, and a paired device outranks that shell.
    if gateway_base_is_local(url):
        emit_error(
            "This gateway runs on this machine, which needs no pairing: its own terminal "
            "and app are the owner's already. Pair the machines you reach it from."
        )
        raise typer.Exit(1)
    # A new key stays in memory until the gateway has paired it: a mistyped or
    # expired code must not cost the old key and every pairing made with it.
    key = device_key.fresh_key() if new_key else device_key.ensure_key()
    params: dict[str, Any] = {
        "code": code,
        "pubkey": device_key.public_key_b64(key),
        "keyFormat": "p256-raw",
    }
    if label:
        params["label"] = label
    payload = _call(
        "devices.enroll.complete",
        params,
        gateway_url=gateway_url,
        config_path=config_path,
        json_output=json_output,
    )
    gateway_id = payload.get("gatewayId")
    if not isinstance(gateway_id, str) or not gateway_id:
        emit_error("The gateway did not confirm the pairing.", json_output=json_output)
        raise typer.Exit(1)
    forgotten = device_key.adopt(key) if new_key else 0
    device_key.remember_gateway(
        gateway_id, url=url, epoch=int(payload.get("epoch") or 0), token=payload.get("device_token")
    )
    if json_output:
        typer.echo(json.dumps({"deviceId": payload.get("deviceId"), "gatewayId": gateway_id}))
        return
    if forgotten:
        typer.echo(
            f"{forgotten} other pairing(s) used the old key and are gone: "
            "pair this machine with those gateways again.",
            err=True,
        )
    typer.echo(f"Paired as {payload.get('label')} ({payload.get('deviceId')}).")
    typer.echo(f"This machine's key is in {device_key.key_path()}; it never leaves it.")


@app.command("reset")
def reset_command(
    gateway_url: str | None = _GATEWAY_URL,
    config_path: Path | None = _CONFIG,
) -> None:
    """Forget every paired device. Only while the gateway is stopped; asks the vault password."""
    from agentos.cli.console_cmd import _gateway_listening
    from agentos.cli.wallet_cmd import read_password
    from agentos.gateway.devices import WrongVaultPasswordError, forget_all_devices_offline

    _require_owner(gateway_url, config_path)
    if _gateway_listening(gateway_url, config_path):
        emit_error(
            "Stop the gateway first (`agentos gateway stop`): it keeps the paired devices in "
            "memory and would write them back. To end one device, use `agentos devices revoke`."
        )
        raise typer.Exit(1)
    try:
        removed = forget_all_devices_offline(lambda: read_password("Vault password"))
    except WrongVaultPasswordError as exc:
        emit_error("Wrong vault password.")
        raise typer.Exit(1) from exc
    if not removed:
        typer.echo("No paired devices.")
        return
    typer.echo(
        "Removed every paired device. The gateway makes a new identity at its next start, "
        "so each machine has to be paired again."
    )

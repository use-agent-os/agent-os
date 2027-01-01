# Remote Access

The gateway controls chat, tools, sessions, channels, approvals and
configuration, all with your provider credentials. It therefore listens on
loopback (`127.0.0.1:18791`) by default, and the safest way to reach it from
another machine is to keep it there and bring the connection to it.

Use this page when you want the Web UI, the desktop app, the CLI or an MCP
client on one machine to drive a gateway running on another. For a gateway in
a container, follow [Run the gateway in a container](container-gateway.md): the
steps start from the published image and differ in a few places.

## Pick a Path

| Path | Gateway bind | Who authenticates | Good for |
| --- | --- | --- | --- |
| [SSH tunnel](#ssh-tunnel) | loopback | your SSH key | any host you can SSH into; nothing to install |
| [Tailscale Serve](#tailscale-serve) | loopback | your tailnet identity, plus the gateway token | your own devices, from anywhere, over HTTPS |
| [Reverse proxy](#reverse-proxy-with-trusted-proxy-mode) | loopback or LAN | the proxy (SSO, mTLS, basic auth) | a team entry point you already run |
| [Token on a LAN bind](#token-on-a-lan-or-public-bind) | `0.0.0.0` or a LAN IP | the gateway token | a trusted home or lab network |

Whatever you choose, run `agentos doctor` afterwards: it reports the risky
combinations (`gateway.bind_no_auth`, `gateway.allowed_origins_wildcard`,
`gateway.cors_wildcard_with_credentials`, `gateway.trusted_proxy_unset`,
`gateway.auth_rate_limit_off`,
`gateway.rate_limit_loopback_exempt_behind_proxy`, `gateway.token_short`,
`gateway.wallet_secrets_plaintext`)
with the command that fixes each. It finds the token on its own
(`AGENTOS_GATEWAY_TOKEN`, then `auth.token` in the config, or `--token`), and
when no gateway answers it checks the config file instead.

## Writing the Config

Every recipe below changes settings in the gateway's config file. Use
`agentos config set <key> <value> --config <file>`: **without `--config` the
command only prints an `export AGENTOS_GATEWAY_…` line and changes nothing**
for a gateway started anywhere else. The examples write
`~/.agentos/config.toml`, the file a gateway reads by default (under
`AGENTOS_STATE_DIR` when that is set); if your gateway was started with
`--config <file>` or from a directory with an `agentos.toml`, use that file
instead (`agentos doctor` names it). Editing the TOML by hand works just as
well. The gateway reads the file at startup, so restart it afterwards:

```sh
agentos gateway restart
```

Configure authentication **before** you expose the gateway, never after:
until the restart the old settings are live.

## SSH Tunnel

The universal path. The gateway stays on loopback on the remote host; SSH
forwards a local port to it:

```sh
ssh -N -L 18791:127.0.0.1:18791 user@host
```

Then use the gateway as if it were local:

```text
http://127.0.0.1:18791/control/
```

```sh
agentos gateway status --gateway ws://127.0.0.1:18791/ws
```

`-N` opens no shell; leave the command running for as long as you need the
tunnel. To keep it up across drops, use your SSH client's keep-alive options
or a tool such as `autossh`. If port 18791 is taken locally, forward another
one (`-L 18800:127.0.0.1:18791`) and open `http://127.0.0.1:18800/control/`.

No AgentOS configuration changes: to the gateway the browser is a loopback
peer, so the default `auth.mode = "none"` keeps working. Set a token anyway
if other people have accounts on the remote host.

The desktop app works through the tunnel as well: Settings › Gateway ›
Connection, **Run mode** External, **Protocol** HTTP, host `127.0.0.1`,
port `18791` (or the local port you forwarded), plus the token if one is
set. See [Desktop app → Using a gateway on another
machine](desktop-app.md#using-a-gateway-on-another-machine).

## Tailscale Serve

[Tailscale Serve](https://tailscale.com/kb/1312/serve) publishes a loopback
service to your tailnet over HTTPS with a `*.ts.net` certificate. The gateway
keeps its loopback bind. Serve connects to it from loopback, so the gateway
must enforce a token first; without one every device on your tailnet would be
admitted as if it sat at the keyboard.

1. Enforce a token, allow the tailnet origin, and let the rate limiter see
   the real client. On a loopback bind the gateway accepts browser requests
   only from loopback origins (the guard against cross-site WebSocket
   hijacking and DNS rebinding), so the Serve origin must be listed. Serve
   adds `X-Forwarded-For`; trusting it as a local proxy makes failed-token
   lockouts apply per tailnet device instead of exempting everything that
   arrives from 127.0.0.1:

   ```sh
   CFG=~/.agentos/config.toml
   agentos config set auth.mode token --config "$CFG"
   agentos config set auth.token "$(python3 -c 'import secrets; print(secrets.token_hex(32))')" --config "$CFG"
   agentos config set control_ui.allowed_origins '["https://<machine>.<tailnet>.ts.net"]' --config "$CFG"
   agentos config set auth.trusted_proxy 127.0.0.1 --config "$CFG"
   agentos gateway restart
   ```

   Check it took effect before going further: `agentos doctor` must not
   report `gateway.rate_limit_loopback_exempt_behind_proxy`, and
   `curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:18791/api/sessions`
   must print `401`.

2. Only now publish it:

   ```sh
   tailscale serve --bg --https=443 http://127.0.0.1:18791
   ```

Open `https://<machine>.<tailnet>.ts.net/control/`, enter the token on
the Connect screen (or in Settings › Gateway) and press Connect. The desktop app
connects the same way: **Run mode** External, **Protocol** HTTPS, host
`<machine>.<tailnet>.ts.net`, port `443`, and the token. The same settings
reach a gateway behind a [reverse proxy](#reverse-proxy-with-trusted-proxy-mode),
with that proxy's hostname; whichever path you take, the origin the app
presents is the gateway's own, so it must be declared on the gateway as
above (`control_ui.allowed_origins` or `[gateway] public_origin`).
`tailscale serve status` shows what is published; `tailscale serve --https=443
off` takes it down. Do not use Tailscale **Funnel** for the gateway: it
publishes the port to the whole internet.

If you would rather not trust the proxy's header, lock out loopback too
instead (`agentos config set auth.rate_limit.exempt_loopback false --config
"$CFG"`); a local script with a stale token is then locked out like anyone
else.

## Reverse Proxy with Trusted-Proxy Mode

When a reverse proxy already authenticates your users (SSO, mTLS, basic
auth), let it be the only thing that can reach the gateway and tell the
gateway to trust it:

```toml
host = "127.0.0.1"            # or the interface the proxy connects from

[auth]
mode = "trusted-proxy"
trusted_proxy = "127.0.0.1"   # IPs or CIDR blocks, comma-separated

[control_ui]
allowed_origins = ["https://agent.example.com"]
```

Write those keys with `agentos config set … --config <file>` or edit the
file, then restart. In this mode a request is admitted only when the
*transport peer* (the address the TCP connection comes from, never a header)
is listed in `auth.trusted_proxy`. Anything else gets `401`. The mode is accepted on a
non-loopback bind for that reason; with an empty `trusted_proxy` nothing is
admitted and `doctor` reports `gateway.trusted_proxy_unset`.

The proxy must forward WebSocket upgrades on `/ws` and should append the
client address to `X-Forwarded-For`. The origin you list in
`control_ui.allowed_origins` (or `[gateway] public_origin`) is also the
hostname the gateway answers to: a request whose `Host` names anything else
gets `400` (the DNS-rebinding guard), so a proxy that forwards the public
`Host` needs that origin declared. The gateway reads that header only from
a trusted peer and walks it right to left, skipping trusted hops, so the
first address your proxies did not add is the client used for rate limiting.
An address that names the gateway host itself (loopback or one of its own
interfaces) is treated as spoofed and ignored. List every proxy hop, for
example `trusted_proxy = "10.0.0.0/8"` behind a load balancer.
`agentos gateway run` turns uvicorn's own proxy-header handling off, so the
`FORWARDED_ALLOW_IPS` environment variable has no effect: `X-Forwarded-For`
never changes which peer admission sees.

If the proxy instead forwards to a gateway in `token` mode on the same host,
set `auth.trusted_proxy` to the proxy's address anyway: otherwise every client
it forwards looks like a loopback peer, and loopback is exempt from the
failed-token lockout (`doctor` reports
`gateway.rate_limit_loopback_exempt_behind_proxy`).

A minimal Caddy site:

```text
agent.example.com {
    forward_auth ... # your authentication
    reverse_proxy 127.0.0.1:18791
}
```

A minimal nginx location:

```nginx
location / {
    proxy_pass http://127.0.0.1:18791;
    proxy_http_version 1.1;
    proxy_set_header Upgrade $http_upgrade;
    proxy_set_header Connection "upgrade";
    proxy_set_header Host $host;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
}
```

## Token on a LAN or Public Bind

Binding beyond loopback requires an enforced auth mode; the gateway refuses
to start with `auth.mode = "none"` on `0.0.0.0` or a LAN address. Set the
mode in the file first, then start on the wider bind:

```sh
agentos config set auth.mode token --config ~/.agentos/config.toml
agentos gateway run --bind-mode lan      # same as --listen 0.0.0.0
```

`--bind-mode tailnet` listens on the machine's `tailscale ip -4` address and
on `127.0.0.1` only, and refuses to start when Tailscale is not up instead of
falling back to every interface. Browsers are admitted from the address you
opened the console at when it is a private one (`http://192.168.1.20:18791`),
from the gateway's own localhost, and from declared origins; anything else is
refused before auth. To open it under a DNS name, declare that origin:
`agentos config set gateway.public_origin https://agent.example.com --config
~/.agentos/config.toml`. See [Gateway → Browser origins](gateway.md#browser-origins).

A bind beyond loopback without TLS carries everything in the clear, so the
gateway refuses the wallet commands that send a vault password or a private
key over it (`wallet.insecure_transport`): setup, unlock, unlock mode, change
password, import, export and remove. Balances, chat and trading are not
affected. To manage the vault from another machine, use a transport that
encrypts: `--bind-mode tailnet` (WireGuard), [Tailscale Serve](#tailscale-serve)
or an [SSH tunnel](#ssh-tunnel) (the gateway sees a loopback peer), a declared
trusted proxy, or the gateway's own `[tls]`. `agentos doctor` reports a plain
bind as `gateway.wallet_secrets_plaintext`.

The gateway judges only its own socket. Naming a proxy in `auth.trusted_proxy`
is your statement that the hop from that proxy to the gateway is private (the
same host, a container network); it is not checked. Likewise a proxy on the
gateway host reaches it from loopback whatever it accepted from the network:
if it takes plain HTTP from clients, the vault password crosses that hop in
the clear. Terminate TLS at the proxy.

A token is generated at startup when none is set. Clients send it as
`Authorization: Bearer <token>` (HTTP) or in the WebSocket `connect`
request; it is never accepted in a query string. Wrong tokens are throttled
per client address: ten failures in a minute lock that address out for five
minutes (`429` with `Retry-After` over HTTP, `AUTH_RATE_LIMITED` over the
WebSocket), whatever `Origin` header the attempts carry. Tune it under
`[auth.rate_limit]`; keep it on for any non-loopback bind. An address that
already holds 128 sockets in the handshake gets `HTTP 403` for the next one
until some of them finish.

Only do this on a network you trust. The traffic is plain HTTP unless you
also set `[tls] certfile` and `keyfile`.

## Paired Devices

> Pair your machines **before** you turn it on. A browser pairs with a passkey
> and needs the console served over https at `[gateway] public_origin`; see
> [Pairing a browser](#pairing-a-browser). From a browser, every call that
> spends, reveals or reconfigures is a [signed request](#signed-requests): the
> console shows what is being signed and asks the passkey each time. A
> browser's chat asks before it changes anything until the passkey unlocks
> that chat: see [Chats from a browser](#chats-from-a-browser).

```toml
[auth.devices]
mode = "required"          # default: "off"
unlock_idle_minutes = 15   # a browser chat's unlock lapses after this long with no turn; 0: no unlock
unlock_max_hours = 8       # and after this long at most
```

With `off`, nothing changes. With `required`, the gateway token alone no
longer makes a connection from another machine yours. The connection also has
to prove a **device key**: a P-256 key that stays on the client, whose public
half the gateway paired.

- **What counts as another machine.** A connection whose socket peer is not
  loopback, or that carries a forwarding header (`X-Forwarded-Host`,
  `X-Forwarded-For`, `Forwarded`, `X-Real-IP`). Behind Tailscale Serve or a reverse proxy every
  client reaches the gateway from loopback, and the proxy's headers are what
  tell it from the CLI on the host. An SSH tunnel (`ssh -L`) is loopback with
  no such header, so it counts as the host itself.

  That makes `required` meaningful with `--bind-mode tailnet` (the peer is the
  client's own address) and with Tailscale Serve in its HTTP(S) mode, which
  puts a forwarding header (`X-Forwarded-Host`) on every request. Anything that forwards raw TCP to
  the gateway's loopback port, or proxies HTTP without a forwarding header,
  makes every remote client look like this machine: `tailscale serve --tcp`
  and `--tls-terminated-tcp`, `socat`, an nginx `stream` block, `ssh -R`, and
  nginx `proxy_pass` with no forwarding header at all. Such a
  client is not asked for a device. It still cannot turn the mode off (see
  below), and it holds the gateway token and nothing more.
- **The WebSocket.** Without a paired device a remote client can reach at
  most the enrollment surface. A valid code permits redemption. Requesting
  a new pairing approval requires the gateway token.
- **HTTP.** Every route under `/api/` (and the console's own
  `<base_path>/api/`) refuses a remote request that carries no device session
  with `401` and `code: "DEVICE_REQUIRED"`. A paired device takes a session
  on the WebSocket (`devices.session.create`) and sends it in the
  `x-agentos-device-session` header. A session ends 12 hours after its last
  use, 7 days after it was made, on a gateway restart, and when the device is
  revoked. A device that signed the WebSocket handshake can pass
  `{"rotate": true}` to `devices.session.create` to replace all its HTTP
  sessions with a fresh one. This keeps its pairing and leaves every other
  device alone. By default earlier sessions stay valid.
  Run `agentos devices revoke-sessions DEVICE_ID` on the gateway host or
  `agentos devices revoke-sessions` on the paired machine itself. The RPC
  `devices.session.revoke` ends a device's HTTP sessions without issuing a
  new one and without unpairing it. A device that signed the handshake ends
  its own sessions. On the gateway's machine you can end the sessions of any
  paired device by passing its `deviceId`. A device cannot end another
  device's sessions, and a browser session cannot call the method. A browser
  socket that came in on an ended session is closed. The device takes a new
  session the usual way afterwards.
  The session is for HTTP only: a session does not open a WebSocket, which
  must answer the challenge with the key. The health endpoints, the console
  shell, ticketed downloads, inbound hooks and channel webhooks are admitted
  as before.
- **Outside `/api/`.** `/metrics` answers the gateway token alone. So do the
  OpenAI-compatible endpoints (`/v1/models`, `/v1/chat/completions`) when
  `[gateway.http] chat_completions` is on (default off), and they answer an
  API key (`[[gateway.http.api_keys]]`) too: an API client has no
  device key, and a turn it starts runs without the owner's standing.
  `agentos doctor` warns when both are on (`gateway.devices_chat_completions`).
- **Turning it off.** `auth.devices` changes only from a connection that
  proved it is the gateway owner's: the CLI on the gateway's machine
  (`agentos config set auth.devices.mode off`), the desktop app that started
  the gateway, or a paired device. The gateway token alone, from loopback or
  not, cannot change it.
- **Per-device tokens.** In token mode the CLI, desktop and browser can pair
  with a code and keep only a device credential. A native client signs the
  nonce, gateway, device, client ID, operator role, token and platform.
  A browser presents its token alongside its own passkey session cookie.
  HTTP requests need a live session of that same device. A device token
  cannot authenticate a node or access `/metrics`. A legacy client can
  upgrade on a signed connect or passkey sign-in until the owner rotates
  or suspends its token.
- **Connections from the gateway's own machine are not affected.** The
  desktop app in Managed mode, the CLI on the host and a console on
  `localhost` connect as they do today. Do not pair the gateway host itself:
  a device ranks above an agent's exec window because its key is on a machine
  the agent's shell cannot read, and that is only true of another machine.

The paired set lives in `<state_dir>/wallets/devices.json` (mode 0600). The
gateway reads it once, at start, and seals it with a key derived from the
vault's: a process that can write the file but does not know the vault
password cannot add a device. While the vault has been locked since the
gateway started, that seal is unchecked, and a paired device ranks with the
on-disk operator secret (an agent's running shell outranks it) until you
unlock. A file that fails the check admits no device at all and raises
`trading.integrity.alert` once. It also ends what devices already hold: their
sessions end, and a connection a device opened while the vault was locked
gets nothing more from the moment the gateway sees the mismatch, however the
vault was opened (`wallet.unlock`, `agentos wallet unlock`, or auto unlock):
the gateway checks before every call such a connection makes and every frame
it would send it. The alert is that connection's last frame, so an owner who
reaches the gateway only from a paired device still learns why, and the
socket then closes with code 1008 and the reason "paired devices failed their
integrity check". A connection on the gateway's machine whose own proof is not
the device (the desktop app) stays open and gets the alert like any console.
The alert is broadcast once, when the gateway sees the mismatch. A console
that connects later, while the file still fails the check, is sent the same
alert once when it connects, so an owner who had no console open at that
moment is still told. Consoles already connected do not hear it again.
Settings › Paired devices, `devices.list` and `agentos devices list` keep
showing the failed check after the alert. No unlock, handshake or call waits
for a device's socket to finish closing. The file holds public keys and a MAC,
no secret;
on Windows its permissions are whatever the folder gives it. The list of
revoked devices is outside the seal: someone who can write the file on the
gateway's machine can put back an older copy, as they could do anything else
there.

Revoking a device ends its connections and sessions at once. The download
links it was given stop working with it, and so they do when the file fails
its integrity check or the device's token is rotated. If the file
cannot be written, the device is out only until the gateway restarts, and the
gateway says so instead of reporting a revocation that will not last.

### Requesting a key-bound pairing code

When the gateway already requires paired devices, an unpaired machine
with the gateway token can request approval first. Use this flow to
restrict a code to one machine's current P-256 key.

1. On the new machine run
   `agentos devices request --label "Work laptop" --gateway-url wss://box.example/ws`.
   The CLI creates a key if needed and prints the request and device IDs.
2. On the gateway host run `agentos devices pending`. Compare **both IDs**
   with the new machine through a trusted channel. Anyone with the gateway
   token can submit a label. Run `agentos devices reject REQUEST_ID` to
   discard a request.
3. Within five minutes, run `agentos devices approve REQUEST_ID` on the host
   and enter the vault password. This issues a single-use code for that key.
   Issuing another code cancels the previous one.
4. On the requesting machine run
   `agentos devices enroll --code ABCD-EFGH --gateway-url wss://box.example/ws`
   with the actual code within 120 seconds. Keep the same key. A browser
   or a different key cannot redeem this code.

Only enrollment grants access. The queue holds up to 32 requests in memory
and clears on restart. For a replacement key after revocation use the
regular pairing flow below with `enroll --new-key`.

### Pairing a machine

1. On the gateway's machine, in your own terminal (not an agent's):

   ```bash
   agentos devices pair --label "Work laptop"
   ```

   It asks for the vault password and prints a code: 8 characters, good for
   one device and 120 seconds. A vault that is merely not open yet (after a
   gateway restart, before anything used it) is opened with that password,
   as `agentos wallet unlock` would; one you locked on purpose
   (`agentos wallet lock`) stays locked, and the command says to unlock it. Asking again voids the previous code, and five
   failed redemption attempts void the live one. Admission checks use the
   per-address rate limiter. The label you give here
   is the name the device has in `agentos devices list`; the machine being
   paired names itself only when you gave none.

2. On the machine being paired:

   ```bash
   agentos devices enroll --code ABCD-EFGH --gateway-url wss://box.tail1234.ts.net/ws
   ```

   With devices required and no gateway token configured, the CLI uses the
   code itself to reach enrollment. It saves the issued token beside the
   key for this exact URL. Remove any old gateway token from the remote
   configuration and environment after pairing.

   The CLI makes a P-256 key in `~/.agentos/wallets/cli-device.json` (mode
   0600), sends the public half with the code, and from then on signs that
   gateway's connect challenge on every command. The private key is never
   sent. `enroll` refuses a gateway on the same machine.

   The CLI's key is not encrypted: the file is owner-only (mode 0600; on
   Windows an ACL for your user alone), so any program running as you on
   that machine can read it and be that device. Pair a machine you would
   trust with the gateway token, and revoke the device when the machine is
   lost or given away.

   The CLI signs only at the address it was paired at. If you reach the same
   gateway under another host name (its tailnet IP instead of its MagicDNS
   name, say), the key is not used and the command says so: connect at the
   paired address, or revoke the machine and pair it again at the new one.
   This is what stops a
   server you were pointed at by mistake from relaying your gateway's
   challenge and collecting a valid signature.

A key that cannot be paired (already paired, revoked, not a P-256 key, or a
list that is full at 32 devices) is refused with its own error and does not
spend the code. A machine that is already paired has to be revoked before it
can be paired again, and a revoked key is never paired again: the machine
makes a new one with `agentos devices enroll --new-key --code …`. The CLI
replaces its key file only once the gateway has paired the new key, so a
wrong or expired code costs nothing; after that, every other gateway that
paired the old key has to pair the machine again. The desktop app does the
same, and only when the gateway answered `devices.key_revoked`: the new key
is made in the main process's memory, the code is tried once more with it,
and it is written in the old key's place only once the gateway has paired
it. If that second try fails (an expired code, the network, a refusal), the
key file and its other pairings are exactly as they were. If the app quits
after the gateway paired the new key and before it was written, the new key
is lost: the gateway lists a device nothing can be (revoke it there), the
old key is still refused as revoked, and the Mac is paired again with a new
code. The app's window can also forget a pairing at any time, which costs
availability and nothing else; asking for a new key by itself changes
nothing on disk.

The desktop app does both ends without a terminal:

- **Giving a code.** On the gateway's machine, Settings › Security › Paired
  devices › "Pair a device…" shows the code, lists the paired devices and
  revokes one. This is for the app that started the gateway (Managed mode):
  it proved a secret no other process holds, so it is not asked for the vault
  password. An app that only connects to a gateway on its own machine
  (External) is refused; use `agentos devices pair` there instead. A paired
  Mac elsewhere can give a code too: it signs for it with Touch ID.
- **Entering a code.** A desktop app in External mode, pointed at a gateway
  that requires devices, can use `pair:ABCD-EFGH` in the Auth token field
  with a fresh code. Then enter the same code in
  Settings › Gateway › "Pair this Mac". Its P-256 key is made in the main
  process and sealed with the macOS keychain (`device-key.bin` in the app's
  data folder) alongside its device token. The window receives only the public
  key, signed proof and scoped token. Before the key signs a connection the app asks for
  Touch ID, once every 12 hours and once per launch. A Mac with no usable
  sensor (no Touch ID, or a laptop closed on a desk) is not asked: there the
  key is protected by the login session alone.

  Like the CLI, the app signs only at the address the gateway was paired at.
  What the pane shows depends on why the gateway is holding the connection:
  never paired, the code field; paired but Touch ID dismissed, a "Try again"
  button and no code field (a new code would change nothing); paired at
  another address, or paired and refused by the gateway (revoked there, or
  its list was reset), the code field with that explanation. A Mac whose key
  was revoked makes a new key when it is paired again; the same code is
  used, and any other gateway paired with the old key has to pair the Mac
  again. The app remembers a gateway only if the one that answers the code
  is the one whose challenge the connection was opened on.

  Pair with the installed app, not a development build (`npm run dev`): the
  keychain entry that seals the key belongs to the signed app, so a
  development build has a different one and cannot read the key the
  installed app made, or the other way round.

Both the CLI and the desktop app remember the highest epoch a paired gateway
has shown and warn when it shows a lower one: the device list there was
replaced by an older copy, which can bring back a device you revoked.

With `required`, a remote connection that holds the gateway token but no
paired key is admitted to a pairing-only surface: it can request approval
(`devices.pair.request`) or redeem a code (`devices.enroll.complete`). It
receives no events. Its hello lists just these two methods and no paths, and the connection is closed after
five minutes with nothing said. Any other `agentos` command from an unpaired
machine fails with `DEVICE_NOT_PAIRED` and the two commands to run; the same
error says so when the machine was paired and has been revoked since.

### Pairing a browser

A browser (a phone's included) pairs with a passkey: a WebAuthn credential the
browser makes for this gateway, held by the device's secure hardware and
unlocked with Face ID, Touch ID, a fingerprint or the screen lock.

It needs `[gateway] public_origin` set to the **https** address the console is
opened at (Tailscale Serve gives you one). The passkey belongs to that host
name: change the address and the browsers must pair again. Without an https
`public_origin` the pairing routes answer `409 devices.web_unavailable`.

1. Mint a code as above (`agentos devices pair`, or Settings › Security in the
   desktop app).
2. Open the console on the phone. Enter `pair:ABCD-EFGH` with your code in
   the token field, then the code itself on
   the **Pair this browser** screen. The browser asks to create a passkey.
3. Sign in with that passkey. The gateway answers with a session cookie
   (`__Host-agentos-device`: `HttpOnly`, `Secure`, `SameSite=Strict`), which
   the browser sends with the WebSocket handshake and every `/api/` request.

The name you gave the code (`agentos devices pair --label`) is the browser's
name in the list; the browser names itself only when you gave none. A passkey
that cannot be paired is refused without spending the code, so the same code
still works for the next try within its two minutes: `devices.already_paired`
(this passkey, or another key under the same credential id, is paired
already; revoke it first), `devices.full`, `devices.vault_locked`,
`devices.key_format` (neither a P-256 nor an RSA passkey), `devices.key_revoked` (delete
the passkey in the device's password manager and pair again: the browser
makes a new one). `devices.not_saved` is the one refusal that comes after the
code is spent; ask for a new code once the gateway can write its file.

The browser is asked for an ES256 (P-256) passkey, or an RS256 (RSA, 2048 to
4096 bits) one where the device has no ES256: Windows Hello on a machine
without a usable TPM, or before Windows 11 22H2.

The gateway does not check a passkey's attestation: any such key a browser
presents can be paired. What vouches for the device is the pairing code,
which only you can make, not the make of the authenticator.

A WebSocket takes a session only this way: the cookie of a passkey device, on
a handshake from the gateway's own origin. The session header a desktop app
or the CLI uses for HTTP is not accepted on a socket, in a cookie or
otherwise; those prove their key in the handshake instead.

The session ends like any device session (12 hours idle, 7 days, a gateway
restart, revocation), and then the console asks for the passkey again.
Settings › Gateway lists the paired devices, revokes one, and signs this
browser out. A passkey that syncs to your other devices (iCloud Keychain,
Google Password Manager) is listed as *Passkey (synced)*: it is as strong as
the account that syncs it.

The cookie is accepted only on a request whose `Origin` is the gateway's
`public_origin` (or, with no `Origin`, one the browser marks
`Sec-Fetch-Site: same-origin`), so another site cannot ride it. If the
console says the browser did not send the device session, open it at the
gateway's own https address rather than inside another app's embedded view,
and allow its cookies.

`agentos devices list` shows the paired devices. A machine that signed its connection can unpair
only itself (`agentos devices revoke`), and can mint a pairing code when it
signs the request: `agentos devices pair` from a paired machine does that and
asks no vault password. On the gateway's machine both are done from a
connection that came from that machine with no proxy in between: the
operator file (`operator.secret`) presented from anywhere else does neither.

### Signed requests

A paired device's connection alone does not approve anything. For the calls
that commit money or change who is trusted, the gateway wants the request
itself signed by the device key: minting a pairing code, approving an order,
approving, resuming or changing a DCA mandate, approving or resuming a trigger
or a bracket, exporting a wallet key, approving a change of the code
(`work.change.approve`), and turning `[auth.devices] mode` back to `off`.
Unsigned, these are refused with `device.signature_required`.

A paired browser is asked for more: every trading and wallet write, every
change to settings, secrets, agents, skills, schedules, MCP servers and
channels, every answer to a tool approval, unlocking a chat (see
[Chats from a browser](#chats-from-a-browser)), and asking for another version
of a change of the code (`work.change.revise`). Reading, chatting, and the
safe direction (reject, pause, stop, lock the vault or a chat, revoke a
device) need no signature.

Saving a channel is one signed request from a paired browser. Elsewhere the
console first asks the gateway to check the entry (`onboarding.channel.probe`)
and then writes it; an entry can hold the channel's token, so a paired browser
skips the separate check and sends the entry once, inside the signed write,
which runs the same check before it changes anything. The gateway refuses an
unsigned `onboarding.channel.probe` from a paired browser as it does the write.

The console signs these with the passkey. When the gateway asks, a sheet
says what the request does in words (the same wording the desktop app's
confirmation uses: the order's sides, amounts and wallet, a mandate's
schedule, which key is exported) and, under it, every value being signed as
plain text. **Confirm with passkey** then asks Face ID, Touch ID or the
screen lock. That is one prompt per request, saving a settings page included.
What is signed is exactly what the sheet lists; a vault password travels
beside the signed text, and the signature commits to it under a random salt
that is never stored, so it cannot be swapped on the way. Dismissing the prompt signs
nothing and sends nothing, and the sheet can be tapped again. The sheet has the focus when
it opens and none of its buttons does, so a key that was on its way answers nothing; a list
that is longer than its place is a stop for Tab and scrolls by key. The Trading
page does not wait to be asked: it signs each of its writes before sending
it, so a request that carries the vault password leaves the browser once,
as its signed form, and never bare.

An approval is held to its terms. Before the sheet opens the console reads
the order, mandate, trigger or bracket again from the gateway, checks that
the terms hash to the approval digest, and signs that digest with the
request. Terms that changed since the card was drawn, or that cannot be read
back, are not signed: the sheet does not open and the console says why.

An answer to a tool approval is held to what was asked in the same way. The
gateway gives every waiting prompt a digest over its tool, its command, who
asked and every other detail of the request. The console reads the prompt
again from the gateway's queue, and the sheet says whether you are allowing
or denying, the tool, the command (whole up to 1,200 characters; a longer
one by its first 800 and its last 400 characters, with the count of what
lies between, which the approval card shows), who
asked, and anything more the answer does: always allowing requests like it,
or switching the session to a mode where later commands run without asking.
The signed answer names the digest, and the gateway refuses one whose digest
is not that prompt's (`approval.terms_changed`), or whose prompt is gone
(`approval.not_found`). A prompt already answered takes no second answer
whatever it signed: the same answer is accepted and changes nothing, the other
is refused with `approval.answer_conflict`. A request that names a command and,
apart from it, a list of arguments that is not that command (only a program
calling `exec.approval.request` can send one) is shown with both and a line
in capitals saying so: which of the two runs is up to that program.

The value of an environment variable is treated like a vault password. When
a paired browser sets one (Settings, Environment, or a skill's missing key),
the request is signed before it is sent, the sheet names the variable and
not its value, and the value travels beside the signed text: it is not in
the signed text and not in the audit row, and the signature binds it only
through a salted commitment whose salt is kept nowhere. The gateway refuses a
signed `env.set` that carries its value inside what is signed
(`device.secret_in_signed_params`). Showing a variable's value
(`env.reveal`) is signed too, and the sheet names the variable. Other
settings writes that hold a key (a provider key typed into a settings page,
for one) are still signed whole, key included, but the sheet does not print
it: a value under a key the gateway treats as secret (`api_key`, `token`,
`password`, names ending in `_token`, `_secret`, `_password`, `_api_key`,
and the like) is named by its length, and an address under `rpc_urls` by
its host and the count of what follows. This holds inside lists too (a
channel's token in the list of channels), and whatever sits under a secret
key is hidden whole.

The same holds for the list of exact values under the sheet's words, and so
for requests the sheet has no words for: saving a channel (its `token`,
`app_token`, `signing_secret`, passwords) and the setup forms for a provider,
search, images, audio, memory and the router (`apiKey`, `judgeApiKey`,
`jevApiKey`; a name in camel case is read by its words). The name of a
variable that holds a key (`apiKeyEnv`) is shown.

The web console's Trading page offers a paired browser the first of these:
approving or rejecting what waits for you (orders, recurring buys, triggers,
brackets), unlocking or locking the vault, swapping, sending, bridging,
revoking an allowance, and hiding or showing a token. These have no terms
on the gateway to read back, so the sheet words each from the request
itself. A send lists the token's address, the wallet, and every recipient's
address whole with what it gets (more than 20 recipients are shown value by
value instead); a send to the zero address says in capitals that what is
sent there is destroyed, a send of a token to that token's own contract says
in capitals that a token contract does not give it back, and a send or a bridge that names its token by
symbol instead of by address is not signed. A bridge says what leaves, from which network to which, and
the least that may arrive (in the arriving token's smallest unit) with the
amount that was quoted: the page sends the figures of the price on screen,
and the gateway refuses the bridge (`trading.price_moved`) if it can no
longer keep to them. A bridge request that names no least amount says so:
the gateway then prices the bridge when it sends. A revoke names the spender and the token. A standing order set up
from the page (a recurring buy, a trigger, a bracket) starts without a
second approval, so the sheet lists every term the request carries, and
says in capitals what it does not carry: a recurring buy with no price
guard reads "Price guard: NONE (buys at any price)". A bracket that names no
size reads "SELL ALL of the balance", and an order that does not name what
it is paid in says the gateway uses the chain's USDC. Tokens are named by
address; a request that acts on an order without naming its id is not
signed. Buy now and Fire now
name the order by its id, and Fire now on a bracket also names the leg: a
signed request without one is refused, since the gateway would pick the leg
nearest the price at that moment. For a swap:
the network, the address of the token sold and of the token bought, the
wallet, the least amount that may come back (in the bought token's smallest
unit) and the slippage limit, or, when the request names none, that the
gateway's own default applies (`[trading] default_slippage_pct`). A swap
that names a token by symbol instead of by address is not signed. The form
shows the same swap by symbol before that; the addresses in the sheet are
the ones to check. Every trading request that spends from a wallet names
it by its address, in the parameter the gateway reads: `wallets` for a
swap (a list of addresses, each once, or `"all"`), `wallet` for everything
else, never both (a liquidity collect or remove names the position, whose
owner pays, and so may a deposit into a position that exists: with no wallet
named the sheet says that the position's owner pays); and a
term spelled two ways (`chainId` and `chain`, `to` and `recipients`) is
refused, so the gateway never picks a wallet or reads a value the sheet did
not show. A signed trading request also carries only parameters that its method
reads: any other (a `from` on a send, a `wallet` on a liquidity collect) is
refused with `trading.signed_params_ambiguous` and the name of the parameter,
so nothing on the sheet reads as a term that nobody keeps. A liquidity
request names the position by its number (or, for a new one, the token's
address, the pool by its id when the request pins one (the deposit then
goes into that pool or is refused; without it the sheet says the gateway
picks the pool), the fee tier, the deposit and the range as written, with what the
notation means; a fee tier is read as the gateway reads it, so `500` is
shown as 0.05% and `100` as 0.01%, and a range left empty or a bare `above`
or `below` is shown as the 20% it defaults to; a deposit into a position
that exists says the pool is the position's own, since the gateway picks
none there, and words an amount in token units as of the position's base
or other token, since the gateway and not the token named decides which
that is) and says that it only creates an order: nothing moves
until that order is approved, which is signed separately. A wallet or
vault request says what it does in a line or two: a removal names every
wallet by its whole address, in capitals (each once, however it is written;
the Wallets view removes at most 20 at a time so that all of them fit), and
says that their recurring buys, triggers and brackets end with them; an
export names the wallet and says whether it is the keystore or the PRIVATE
KEY; creating the vault and changing the unlock mode say which mode and
what it means, and a vault created with no mode named says that this is
automatic unless the gateway's `[trading] unlock_mode` is manual. A request
for more new wallets than the gateway makes at once (30) has no wording and
is shown value by value. A vault password, a private key and
a keystore are never in the signed text: the sheet lists by name what is
sent beside it, bound to the signature.

A passkey's signature says that you, on your device, confirmed the request
the page showed. It does not make the page itself trustworthy: a script
injected into the console could show one thing and ask you to sign another.
The console's Content-Security-Policy allows scripts from the gateway only,
cannot be framed, and on a gateway that requires devices connects to that
gateway only. To have every agent trade wait for you, set
`[trading] approval_threshold_usd = 0`.

Permission modes follow one rule: a browser session never runs above the mode you configured (`[permissions] mode`)
unless it signs, and at or below it the choice is its own. On a gateway set
to Auto it can pick Ask, for a chat (`POST /api/elevated-mode`) or for one
message (the `permissionMode` hint on `chat.send`); asking for Bypass
answers `403 device.signature_required` on the route, and as a hint is
ignored, so the turn runs at `[permissions] mode`. Where it may pick
Bypass (a gateway set to Bypass), doing so sets the mode but answers nothing
that is already waiting for approval: each of those is approved one by one,
with a signature. It cannot run a tool
outside a turn (`POST /api/v1/tools/invoke` answers `403`).

The session alone still does everything that is not in those lists: reading,
chatting, uploads and downloads, and also deleting a chat session
(`sessions.delete`) and sending a message out through a channel (`send`).
A passkey session cannot revoke devices.

Chatting from that session is not a way around the signature. A message sent
from it without a signature starts a turn that is not counted as one you
started yourself, and the work that turn starts (subagents, jobs, messages
to other sessions) is not counted as yours either. The same holds for a goal
it sets or resumes (`/goal`, `goal.command`): the goal's turns are not yours,
even on a session where you are chatting at the same moment. A goal it set
keeps that standing when you resume it, since its objective is still the
browser's text; set it again to run it as yours. So:

- a setup change the agent proposes waits as a card, approved with a
  signature (`setup.proposals.approve`) instead of applying at once;
- in Auto, the judge does not read the message as your request, so a
  command it would have allowed on your words asks, and you answer with
  the passkey;
- the agent cannot create, run or edit a scheduled job that runs a script,
  raises its tool policy or delegates, and its subagents and coding harnesses
  do not run as a chain you started;
- its message never joins a turn of other standing: sent with
  `queueMode: "steer"` while a turn of yours runs (from any surface, a goal or
  a wake of yours included), it waits for that turn to end
  (`steer_fallback: "operator_turn"`) instead of being read inside it. The
  same rule holds when a turn takes a message that was left waiting (the turn
  it was sent to ended first): a turn of other standing leaves it, and it runs
  afterwards as its own turn. Standing is the turn's ceiling, its operator
  origin and its agent connection. Every unsigned browser session gets the
  same ceiling, which does not name the device, so such a message steers any
  turn started unsigned from a paired browser's session, this one or another
  one's, and the turns of a goal such a session set. They all have the same
  standing, so one gains nothing by steering another;
- writing a message of any role into a transcript (`chat.inject`) is a signed
  request.

What it still does: the turn runs at `[permissions] mode` and keeps its tools,
so what that mode lets run without asking still runs, on this machine. Under
Bypass that is any command but the few every mode refuses. Under Auto (the
default) it is every command the check does not hold for a question, which
includes running a program or a script, and a program can change files and
settings or read what the gateway can read. Whoever holds only the browser's
session, without the passkey, can therefore have such programs run by asking
the agent. If you use the console from a browser on another device, set
`[permissions] mode = "ask"`: then every command and file change asks, and
the answer is signed. With an older config that has `default_mode = "off"`
and no `mode`, a mode you set earlier on that chat (`/elevated`) applies to
its turns too. Capping these turns at Ask is tracked in
[#4255](https://github.com/use-agent-os/agent-os/issues/4255). Text it writes
unsigned that your own later turns read (memory, knowledge, project notes, a
new chat's first message) and plain scheduled jobs the agent creates from
such a turn (no elevation, no delegation) are tracked in
[#4256](https://github.com/use-agent-os/agent-os/issues/4256).

A desktop app or CLI paired with its own key, and the console on this
machine, are not affected, with one exception for steering: the rule above
applies to every connection that has not proved it is the operator's (a
console tab on this machine that was never unlocked with
`agentos console --unlock` and only holds the gateway token, which an agent
process can hold too). Such a tab still steers its own turns and any other
turn without a ceiling or operator origin; a message it sends to steer a turn
of other standing (one started from an unlocked tab, the desktop app, a
paired device or a browser session, or a wake or subagent turn with a
ceiling) waits and runs after it instead. An unlocked tab steers any turn as
before.

The device asks for a nonce (`devices.challenge`), signs a statement naming
the gateway, itself, the method, the hash of the exact params, a commitment
to the passwords and keys sent beside them (`secretsHash`) and that nonce,
and sends them together. The nonce is good for one request to that method
for two minutes. Passwords and private keys travel beside the signed params,
never inside them. The commitment is a SHA-256 over them and 32 random bytes
the device draws for that request and sends beside the statement
(`secretsSalt`); the gateway checks it and keeps the salt nowhere, so a
secret cannot be swapped, added or dropped on the way, and the stored
statement is no way to test password guesses. A request with no secret
commits to that too, and a salt of one byte repeated is refused. A client
older than this commitment is refused (`device.signature_invalid`, saying
the client must be updated). The challenge names the statement form it takes
(`statementVersion`), so a client newer than the gateway says the gateway
must be updated and signs nothing. Update the CLI, the desktop app and
reload the console together with the gateway. An approval is bound to what the card
showed: the request carries the card's digest, and a change on the gateway
after the card was drawn makes the approval fail rather than apply to
something else. A password or key is refused anywhere inside the signed
params, nested or not.

Every signed request the gateway accepts is recorded in the trading ledger
(`approvals`) with its statement and signature, before the command runs. The
row says a valid signature for that request was received, not that the
command then succeeded: an approval that fails afterwards (the order expired,
the vault is locked) still has its row. Read the order, mandate or trigger
for the outcome.

Turning `[auth.devices] mode` back to `off` is the owner's alone: a paired
device with a signed request, or the gateway's own machine (the desktop app
that started the gateway, or `agentos config set` in your own terminal
there). Any other connection is refused, the gateway token alone included.

A paired `agentos` CLI signs these requests by itself, with the key file and
without asking: on that machine the key file is the whole proof, so anything
that can run `agentos` as you there can approve what a signature approves.
The gateway's own machine is not asked for a signature.

The desktop app signs in its main process and confirms every request twice,
whatever Settings › Security says: the signature is what the gateway takes as
your yes.

1. A dialog the main process draws by itself lists every term the signature
   covers, written there from the request and never from text the window
   hands over. For an approval the terms come from the exact text the digest
   covers, and only after that text hashes to the digest being signed. An
   order shows its kind, wallet, chain, both tokens, the raw amount and its
   dollar value, the slippage, the least it may receive, and the recipient,
   called out when it is not the paying wallet; a batch shows one line per
   leg. A recurring buy shows wallet, tokens, the amount per run, the cap
   (or that there is none), the period and the price guard; a trigger or a
   bracket shows wallet, tokens, the price and the size of each side.
   Addresses are shown whole, never shortened, and without symbols: the
   gateway signs addresses, not names. A bridge says in words the chain and
   token the money arrives as, the least that arrives, and through which
   bridge; a liquidity order says what is done to which position (open, add,
   remove a share or all, collect), the pool by its two token addresses, fee
   and hook (a hook contract is called out; the zero address is called the
   chain's own coin), the range in ticks with the prices the gateway worked
   out and what they are prices of (how much of the paired token one of the
   order's token costs; the full range is said in those words instead of by
   its two prices), the most
   that can be spent or the least that comes back per token, and every
   allowance the order grants. A plan with a field the dialog does not know,
   or whose chain or slippage is not its order's, is not signed. Prices, dollar amounts and percentages are shown to their
   last digit, never rounded: `$0.0149` and `$0.0051` do not both read
   `$0.01`.
   A config write lists every setting it changes, in either shape the
   gateway takes, and says so in capitals when it turns paired devices off.
   A config sent as YAML text is never signed, and the gateway refuses a
   signed `config.apply` that carries one: a console reads the text with
   `config.parse` (a read; it changes nothing) and signs the settings.
   An unsigned `config.apply` (a local console, the CLI) may still carry
   YAML text; the gateway reads it with the same bounded reader as
   `config.parse`: at most 262,144 characters and 50,000 values, and no
   anchors or aliases, so a short document cannot name millions of settings.
   A bridge whose least amount is not written as a whole number is refused.
   Cancel is the default button.
2. Then Touch ID, with a one-sentence summary.

If the terms changed on the gateway after the card was drawn, nothing is
signed. Nothing is shown shortened except an order's free-text note: a
request the app has no words for (a method it does not know, more than 8
legs or 30 lines, a term or a plan too long to show whole, a bridge plan
with a field the app does not know, an approval that carries anything
besides its subject and the digest) is refused rather than signed blind. On a Mac with no usable sensor (no Touch ID, or a laptop closed on a
desk) the dialog is the whole confirmation and is still required for every
request; only the connection itself is made there without asking. The app
signs requests only for the gateway address it last connected to as a paired
device.

### Chats from a browser

From a paired browser, the agent asks before it changes anything until you
unlock the chat with your passkey. One touch unlocks that chat; it locks
itself again when you stop using it.

A chat turn a browser's session starts unsigned is not your own turn (no
setup proposal applies by itself, no owner-rooted chain), and it runs at
**Ask** whatever `[permissions] mode` says: reading files and read-only
commands run, every edit and every other command asks. A mode set on the
chat earlier (`/permissions`, a raised session mode) does not lift it, so
its approval cards offer neither **Allow and switch to Auto** nor, with the
sandbox off, **Always allow**: the gateway would take both and change nothing
(the prompt carries `noModeSwitch` and `noAlwaysAllow`). The
work the turn starts carries the same cap: its subagents at every depth
(which have nobody to ask while the chat is locked, so what they would ask
about is refused), the wake its children send back to the chat (also once
the chat's turn has ended), a turn it sends to another
session, a goal, a scheduled job.

**Unlocking a chat.** `chat.unlock`, signed with the passkey, unlocks one
chat for this browser's sign-in. The console offers it from the chat, and on
the first approval card as **Allow and unlock this chat** (a signed
`exec.approval.resolve` with `unlock: true`: the prompt is answered and the
chat unlocked in one touch, held to the prompt's digest like any answer).
Both name the terms the console showed (the mode, the idle minutes and the
maximum hours) inside the signed request; when they are no longer what the
gateway would grant, it refuses with `chat.unlock_terms_changed` and changes
nothing, the prompt included, and the console shows the new terms. Only a
prompt raised in the chat itself unlocks it: one raised in a subagent's or a
coding harness's session, or a plugin's prompt, is answered and unlocks
nothing. An unlock grants at most the mode it was signed for, even when you
raise `[permissions] mode` while the answer is on its way.
While a chat is unlocked, the turns this browser starts in it run at your
configured mode, never above it: under Auto, what Auto asks about (a command
that cannot be undone, a secret file) still asks.

An unlock is for that one chat, that one browser, and that one sign-in: another
chat, another browser, or the same browser after it signed in again stays
locked. It ends, and the chat is locked again, when:

| It ends when | |
|---|---|
| the chat has had no turn from that browser for `[auth.devices] unlock_idle_minutes` | default 15; each turn starts the time again, tool calls do not (a single turn longer than this starts asking part way) |
| `[auth.devices] unlock_max_hours` have passed since the touch | default 8, however busy the chat |
| you lock it (`chat.lock`, unsigned) or sign out | |
| the device is revoked, the paired devices stop checking out, or the browser's session ends | |
| the chat is reset (`/new`, `/reset`, a send that starts it over), its history is cut, or it is deleted | |
| the owner sets `unlock_idle_minutes = 0` | at once, for every unlock; a lower idle time or maximum shortens the live ones the same way |
| the gateway restarts | unlocks are kept in memory only |

The gateway decides at each tool call, not when the turn starts: a turn
already running asks again at its next tool call after any of these (a
command already running is not stopped; Stop does that). Work that outlives
the sitting runs locked: a turn queued on the chat, a turn sent to
another session, a goal and a scheduled job run at Ask even while the chat
is unlocked, and nothing the gateway stores keeps an unlock. Only the turns
the browser itself starts in the chat, their subagents at every depth, and
the wake their subagents send back to the turn that spawned them (and the
subagents and wakes of that wake, down the chain) follow it, while they run,
as a chain you start at the desktop or the CLI does: such a subagent or wake
follows the chat's unlock as it is at each tool call, whether or not the chat
was unlocked when it started, and runs at Auto at most even when your mode is
Bypass. A wake never keeps the unlock alive (only a turn from the browser
does), and after a gateway restart every wake runs locked. While it does,
what it asks about (under Auto, a command that cannot be undone or a secret
file) comes to you as a prompt the browser answers, and the subagent waits
for it; locked, it runs at Ask and what it would ask about is refused.

A background process keeps the standing of the turn that started it. Input to
it (`process` write, submit or end of input) is decided like a new command at
that call: it runs unasked only for a turn of the same standing whose mode now
allows both the process's command and the input it sends (decided with
everything before it the shell has not run yet: a line written in parts, or a
command left open across lines by a quote, heredoc, `$(` or backslash
continuation), at an elevation no lower than the one the process started at;
otherwise it asks. In a shell that may expand history (bash, csh or another
shell started with `-i`, or after `set -H` / `set -o history`), input with a
history designator (`!…`, a leading `^`) asks. Input with a control character
other than tab and newline (backspace, Ctrl-U, escape, a carriage return in a
line) asks in every session: a terminal, or the shell's line editor, acts on
those before the shell reads the line, so the line that runs may not be the line
sent. A Ctrl-C written alone and a `\r\n` line end do not ask by themselves. The
input is then read in each way a pipe or a terminal may take it, and asks if one
of them would. To stop a process, `process` kill works too and does not ask.
Interactive zsh reads a `#` at
the start of a word as text, not a comment, unless `interactive_comments` is
set: in a zsh that may read its input interactively (`zsh -i`, zsh given `-o`
or a long option, `$SHELL -i` or another program filled in at run time, or a
program that gives what it runs a terminal: `script`, `tmux`, `screen`,
`expect`, `unbuffer`, `ssh`, `socat`, `byobu`, `zellij`, `tmate`, `abduco`,
`asciinema`, `mosh`, `autossh`, `slogin`), input with a comment in it asks, and so
does an alias value with one. The shell and its options are read as the shell
reads them, quotes and escapes taken out, and a command that only names one
(`which tmux`, `man ssh`) starts none. After `setopt interactive_comments` (or
`set -k`, `zsh -k`) that input is read both ways, with the `#` as a comment and
as text, and asks if either reading does, since the line that set it may have
gone to another program. Any other zsh (no option, a script, `-c`) reads input
both ways too. Setting `histchars` can make any character zsh's comment
character (a quote, a backslash, a letter), which hides the rest of the line
from a word starting with it, so in any zsh, input with a line left open at its
end and more text after it asks, whether `#` is read as a comment or as text
(once another character is the comment character, zsh reads `#` as text): a
quote or `$'…'` across lines, a backslash before the newline, a heredoc. So in
a zsh, a comment with a quote in it (`# don't`) followed by more lines asks. A
quote after a `#` keeps the input pending until it closes. A program that may
run its arguments counts as starting a zsh when a word filled in at run time
(a variable, a glob) is among them, and a terminal when one of the programs
above is (`flock x tmux`). Only a short list of programs is known to run no
argument as a program: builtins that set or test something (`cd`, `export`,
`test`), programs that only show text (`grep`, `cat`, `ls`, `echo`, `which`),
file tools (`cp`, `mv`, `rm`, `ln`, `mkdir`, `chmod`, `diff`, `du`), and `git`
with a subcommand that takes no command or program (`add`, `commit`, `diff`,
`log`, `status`, `checkout`, …), named without a directory. Everything else
counts, `npm run`, `make`, `docker run`, `ssh`, `env` and `timeout` included.
Such a name is trusted to be that program: an `alias` that names one of them
(`alias cp=…`, `alias git=…`, `alias man=…`), `set`, or a wrapper or reserved
word whose words the reader passes over (`alias timeout=…`) counts as starting
any shell, but a shell function or a script earlier on `PATH` under that name
is not followed. So does a command that may set an entry in bash's
`BASH_ALIASES`/`BASH_CMDS` or zsh's `aliases`/`commands` (`printf -v`, `read`,
`declare -n`), or that sets a name filled in at run time with `printf -v`,
`read` or `declare -n` (`printf "$A" "$B"` too, which may be `-v` and a name).
`sort`, `man`, `rg`, `ag` and `ack` show text but run a program an option names
(`--compress-program`, `-P`/`--pager`, `--pre`, `--pager`): such an option makes the
command count as starting any shell, and a word filled in at run time among
their arguments counts. Input the reader
cannot follow (it asks) may have started any shell, so input after it is read as
for an interactive zsh. Plain `sh` and bash read comments as before, unless input
to them started one of these or a one-shot terminal command (`ssh host uptime`,
`tmux ls`), or the shell may be interactive (`bash -i`, or one that may expand
history, as above): bash there takes a `#` as text once `interactive_comments` is
off, so input is read both ways and asks if either reading does. A comment whose
text opens a quote or heredoc (`# don't`) keeps the input pending until it
closes, and asks when a line after it has a `#` too. A
heredoc whose delimiter is not
a plain word (`<<$(…)`, `<< <(…)`) asks, and so does one a command never closes,
or input still holding one at end of input. In a shell that may expand history,
a command that runs a line of it or stores one without a designator asks too:
zsh's and ksh's `r`, `print -s` or `-S`, `fc` and ksh's `hist` unless they list
(`-l`). A program of your own named `r` asks there as well (`./r` does not). A complete line that cannot be
classed asks once, and the lines after it are decided on their own. Input not yet run is limited to 64 KiB;
killing and restarting the process resets it. A foreground
`exec_command` starts with its input closed. The prompt names the process (its id
and command) and the action (write, submit or end of input, with the line end
of input completes), and its approval is spent on that process and action
only. A browser's turn
neither reads nor feeds a process another standing (your own turn, another
browser session) started; stopping one is always allowed. `git_commit` and
`install_skill_deps`, which run hooks and package installs, are decided like a
command too; a `git_commit` prompt names the files it commits.

A coding harness (`sessions_spawn` with `runtime: "acp"`) that a browser
chat's work starts or drives runs under the `[acp]` mode `ask`, whatever
`[acp] permission_mode` or an `agent_permission_modes` entry says: its edits
and commands come back to you as prompts (with nobody to answer, an
unattended spawn is refused). That work is the browser's own turn, its
subagents at every depth, the wakes they send back, and everything that
outlives or leaves the turn: a goal it sets, a turn it sends to another
session, a queued turn, and their subagents. A scheduled job the chat creates
is held by the scheduled-job rules instead: it drives no harness without a
grant from you. The only exception is the browser's own turn, its subagents at
every depth and their wakes while the chat is unlocked: their harness runs
under the `[acp]` mode you set. Goals, sent turns and the rest ask even while the
chat is unlocked. This is read at every turn of the harness, never stored:
once the chat is unlocked the harness's next turn from the browser's own turn
runs under your mode, and after it locks the next one asks again.

An "Allow and unlock" answer, like `chat.unlock`, grants no more than the
mode and lasts no longer than the idle time and the hours it was signed for,
even when you raise them while the answer is taken.

An unlock lifts the cap and nothing else: the turn is still not your own,
and every request listed under [Signed requests](#signed-requests) still
needs its own signature. `unlock_idle_minutes = 0` turns unlocking off and
ends every live unlock as soon as the change is applied (no restart): every
change from a browser chat then asks. Both settings are
`[auth.devices]` keys, so only the owner can change them (an agent's or an
unproved connection's config write is refused).

The desktop app, the CLI, and a console on the gateway's own machine are not
affected: none of them is a browser's passkey session. `chat.unlock`,
`chat.lock` and `chat.unlock.status` answer `applies: false` there and change
nothing.

What remains: while a chat is unlocked, a script that got into the console
page holds the same sign-in, so it can have the agent run commands in that
chat at your mode, and its own turns keep the unlock alive, up to
`unlock_max_hours`. The idle time bounds only an unlock nobody uses any more.
Binding the unlock to the sign-in keeps other browsers, other devices and a
fresh sign-in out; it does not separate that script from you. Lock the chat,
sign out or revoke the device to end it at once; a lower `unlock_max_hours`
is the real bound, and `unlock_idle_minutes = 0` turns unlocking off.

### Changing a device token

On the gateway host, unlock the vault and use `agentos devices rotate-token DEVICE_ID`.
This ends just that device's sessions and signed sockets and prints a secret.
Transfer it privately to the device. Use it as `AGENTOS_GATEWAY_TOKEN` for one
CLI connection or enter it in the desktop or browser Auth token field. The
same private key or passkey is still required. The browser remembers its scoped token across tabs on the
gateway's HTTPS origin. If persistent storage is blocked, save the replacement
privately for a new tab.
`agentos devices revoke-token DEVICE_ID` suspends access until another rotation.
For a lost key, unpair it instead. Changing the gateway token invalidates
derived tokens for every device. See [Rotating the Token](#rotating-the-token).

### Losing a device

1. On the gateway's machine:
   `agentos devices revoke <deviceId>`. Its open
   connections close and its sessions end at once; this works while the vault
   is locked. If the command fails with `devices.revoke_not_persisted`, the
   device is cut off for now but the paired-devices file could not be
   written, so it would be paired again after a restart: fix the file's
   permissions (`<state_dir>/wallets/`) and revoke it again.
2. [Rotate the gateway token](#rotating-the-token) if the lost machine held
   it. A machine paired only by code never received it.
3. If the machine was on your tailnet, remove the node there.

`agentos devices reset` (gateway stopped, vault password) forgets every
device and gives the gateway a new identity; each machine is then paired
again.

`agentos doctor` warns (`gateway.devices_owner_dm`) when the mode is
`required` while `permissions.owner_dm_mode` is not `off`: a turn started from
your own direct message on a channel is not held to a paired device.

## Rotating the Token

Generate a new token, restart, then update every client:

```sh
agentos config set auth.token "$(python3 -c 'import secrets; print(secrets.token_hex(32))')" --config ~/.agentos/config.toml
agentos gateway restart
```

Use at least 24 random characters (`doctor` warns below that as
`gateway.token_short`). Clients holding the old token start getting
`UNAUTHORIZED`, and repeated attempts count against the failed-auth limit, so
update scripts and the desktop app's gateway settings promptly.

On a paired CLI or desktop, configure the new gateway token. If the stored
device credential is refused, the client retries once at the same endpoint
with the configured gateway token and a fresh signature. On success it saves
the new scoped token. Explicitly rotated or suspended devices cannot use
this recovery path. Use `agentos devices rotate-token DEVICE_ID` on the host
to issue a replacement for those devices or for clients kept free of the
gateway token. Default ports such as `:443` on `wss` are optional.

## What Never to Do

- Do not bind `0.0.0.0` with `auth.mode = "none"`. The startup guard refuses
  it; do not work around the guard.
- Do not forward the gateway port to the internet from your router, or
  publish it with a public tunnel, without an authenticating proxy in front.
- Do not put `"*"` in `control_ui.allowed_origins`, and do not combine
  `cors.allowed_origins = ["*"]` with `cors.allow_credentials = true` on a
  non-loopback bind.
- Do not use `trusted-proxy` mode unless the listed addresses really are
  your proxies, and the gateway port is reachable only through them.
- Do not put the token in a URL; use the header.

Read next:

- [`gateway.md`](gateway.md)
- [`http-api.md`](http-api.md)
- [`configuration.md`](configuration.md)
- [`troubleshooting.md`](troubleshooting.md)

---

[Docs index](README.md) · [Product guide](../README.product.md) · [Improve this page](contributing-docs.md) · [Report a docs issue](https://github.com/use-agent-os/agent-os/issues/new?template=docs_report.yml)

### Inspecting connected nodes

An operator on the Control surface can call `node.list` and then
`node.describe` with `{"id": "<connection id>"}`. IDs last for one connection.
The gateway reports `connectedAt` in Unix milliseconds and the node's
self-reported `caps`, `commands` and `permissions`. Each collection accepts
up to 64 names of up to 64 ASCII characters, starting with a letter or digit
and continuing with letters, digits, dots, underscores or hyphens.
These declarations grant no permissions. Listing and describing run nothing.
Running a command is [`node.invoke`](#running-a-command-on-a-node), which
checks the declaration again together with your approval and the gateway's
policy.

Each node also carries `deviceId` and `approval`. `deviceId` is the
[paired device](#paired-devices) whose own key signed the node's connection,
or `null`. `approval` holds a `state`, the approved `commands`, `caps` and
`permissions`, the `scope` they imply and `decidedAt`.

| `state` | Meaning |
|---|---|
| `none` | Nothing is recorded for this node, or it has no `deviceId`. |
| `approved` | Everything the node declares is in the recorded approval. |
| `pending` | The node declares something the approval does not hold. The approved part stays as it was recorded and the rest waits for you. |
| `rejected` | You rejected this node. |
| `locked` | The vault has not been unlocked since the gateway started, so no approval can be checked yet. |

From your own terminal, inspect the declaration before replacing a decision.
Use the current connection ID for a live node and the paired device ID to
forget a recorded decision, even offline.

```sh
agentos nodes list
agentos nodes describe NODE_ID
agentos nodes approve NODE_ID
agentos nodes approvals
agentos nodes reject NODE_ID
agentos nodes remove DEVICE_ID
agentos nodes invoke NODE_ID COMMAND
```

Repeat `--dangerous NAME` on `approve` for each dangerous command you intend
to include. In scripts, use `agentos nodes --json approve NODE_ID --yes` after
reviewing the declaration. The `--yes` flag alone never opts in to dangerous commands.

### Approving what a node declares

An approval is a record. It runs nothing. It is one of the three things
[running a node command](#running-a-command-on-a-node) requires, together with
the node's own declaration and the gateway's policy.

| Method | Params | Effect |
|---|---|---|
| `node.pair.approve` | `id`, `dangerous?` | Records the declaration of the connected node `id` as approved and returns the node. It replaces the earlier decision for that device. |
| `node.pair.reject` | `id` | Records a rejection for the connected node `id`. Nothing stays approved. |
| `node.pair.list` | none | Returns `{approvals}`: every recorded decision by `deviceId`, for nodes online or not. |
| `node.pair.remove` | `deviceId` | Forgets the decision for that device and returns `{removed}`. |

- **Dangerous commands are named one by one.** `clipboard.read`, `screen.capture`, `system.run`
  and `camera` with everything under it, in any letter case, are left out of
  an approval unless `dangerous` lists them exactly as the node declares them.
  A node that declares one you did not name stays `pending`.
- **The scope follows the approved commands.** No command is `pairing`, any
  command is `write`, and `system.run` is `admin`.
- **A node cannot widen its approval.** A decision changes only through these
  methods. When the node later declares a new command, capability or
  permission, or reports a permission as granted that was approved as not
  granted, it shows as `pending` until you approve again.
- **An approval belongs to a paired device.** A node that did not sign its
  connection with a paired device's key has no `deviceId` and cannot be
  approved or rejected (`node.identity_required`). Nodes get a `deviceId`
  only on a gateway with `[auth.devices] mode = "required"`.
- **Approving is done on the gateway's machine.** `node.pair.approve` takes
  the desktop app that started the gateway, or the operator file or a console
  proof used on that machine. A paired device or browser elsewhere can list,
  reject and remove.
- **The vault must be unlocked** to approve, reject, remove or list
  (`node.pair.locked`). The records are sealed with the vault's key in
  `wallets/node-approvals.json` under the AgentOS home. A file changed outside
  the gateway approves nothing.
- Revoking a paired device leaves its record in `node.pair.list` until you
  remove it. It applies to no other device.

### Running a command on a node

`node.invoke` runs one command on one connected node and returns what the node
answered. Nothing connects as a node from the desktop app yet. This method is
for you, on the Control surface, against a node client of your own. The agent
has its own, narrower way in: [the `node` tool](#the-agents-node-tool).

| Method | Caller | Params | Result |
|---|---|---|---|
| `node.invoke` | Operator | `id`, `command`, `params?`, `timeoutMs?` | `{id, command, ok, result?, error?, durationMs}` |
| `node.invoke.result` | The node that was asked | `invokeId`, `ok`, `result?`, `error?` | `{accepted}` |

The gateway sends the node the event `node.invoke.request` with
`{invokeId, command, params, timeoutMs}` on the node's own connection. The node
runs the command and calls `node.invoke.result` with the same `invokeId` on
that connection. With `ok: false` it sends `error: {code, message}`.

```sh
agentos nodes invoke NODE_ID notify --params '{"title": "Build finished"}'
agentos nodes invoke NODE_ID screen.capture --timeout 60
agentos nodes --json invoke NODE_ID system.run --params '{"argv": ["uptime"]}' --yes
```

The CLI prints the node's answer and exits 1 when the node reported a failure.
It asks before a dangerous command and shows the parameters for `system.run`.
Use `agentos nodes approve NODE_ID --dangerous clipboard.read` to allow a
local operator to read the clipboard. Earlier approvals may already include
this command. Review them with `agentos nodes approvals`. `--yes` skips the question in a script.

**The check.** Every call is checked when it is made. Each line below refuses
by itself, and nothing a node says about itself can pass one of them.

| Requirement | Refusal |
|---|---|
| You are the operator on the Control surface, not an agent's connection. | `node.operator_required` |
| The node is connected. | `node.unavailable` |
| A [paired device](#paired-devices)'s key signed the node's connection. | `node.identity_required` |
| The vault has been unlocked, so approvals can be checked. | `node.pair.locked` |
| The node declares the command now, spelled the same. | `node.invoke.not_declared` |
| Your recorded approval for that device holds the command. | `node.invoke.not_approved` |
| A permission the node reports for the command is granted, and was approved as granted. | `node.invoke.permission_not_granted` |
| The gateway's policy allows the command. | `node.invoke.not_allowed` |
| A dangerous command is asked for on the gateway's machine. | `node.invoke.local_operator_required` |

- **A `pending` node still runs what you approved.** A command it declared
  after your approval is refused until you approve again.
- **A permission belongs to a command by its name.** A permission named as the
  command, or as a dotted prefix of it (`camera` for `camera.snap`), has to be
  reported as granted and has to be in the approval as granted.
- **The policy is the same for every platform.** It allows `notify`,
  `clipboard.read`, `clipboard.write`, `screen.capture`, `system.run` and
  every `camera.NAME`, in lowercase as written here. The platform a node
  reports about itself is not read. A command outside this list is refused
  even when the node declares it and you approved it.
- **Dangerous commands run from the gateway's machine.** `clipboard.read`, `screen.capture`,
  `system.run` and `camera` commands take the desktop app that started the
  gateway, or the operator file or a console proof used on that machine, as
  approving does. A paired machine elsewhere and the gateway token from
  another machine can run the other commands. A browser session has to sign
  `node.invoke` like its other [signed requests](#signed-requests).

**Limits.**

| Limit | Value | Refusal |
|---|---|---|
| `timeoutMs` | 1 to 120000, default 30000 | `node.invoke.invalid` |
| `params` as JSON | 64 KiB | `node.invoke.params_too_large` |
| The node's `result` as JSON | 4 MiB | `node.invoke.result_too_large` |
| Commands waiting for an answer | 3 per calling connection, 4 per node, 32 on the gateway | `node.invoke.capacity` |

A `command` that is not a valid name, or `params` that is not an object, is
refused with `node.invoke.invalid`.

**How a command ends.** A command that is waiting ends once, with the first of
these.

| Event | Outcome |
|---|---|
| The node answers with `ok: true`. | `node.invoke` returns `ok: true` and `result`. |
| The node answers with `ok: false`. | `node.invoke` returns `ok: false` and the node's `error`. This is the node's own report, not a gateway error code. |
| The node's answer is malformed or too large. | `node.invoke.result_invalid` or `node.invoke.result_too_large`. The answer is dropped. |
| The node does not answer in time. | `node.invoke.timeout` |
| The node disconnects or its device is revoked. | `node.invoke.node_unavailable` |
| You reject the node, remove its approval or approve it again without the command. | `node.invoke.approval_changed` |
| The gateway stops. | `node.invoke.gateway_unavailable` |

After a timeout, a disconnect or a changed approval the gateway cannot tell
whether the node ran the command. A later answer is refused. The gateway
does not cancel the command on the node when the operator disconnects or
the wait times out. Check the outcome before trying again.

- **Only the node that was asked can answer.** `node.invoke.result` is accepted
  from the connection the request went to, once. Any other `invokeId` or
  connection gets `node.invoke.unknown`.
- **The answer is untrusted.** The gateway bounds `result` and `error` and
  passes them on without reading them. Treat them as data from another machine.
- **The log holds no payload.** Each call writes one `node.invoke` line with the
  node, the device, the command, the outcome and the duration. `params` and the
  answer are never logged.

### The agent's node tool

The agent has a `node` tool. It is off until you turn it on in `agentos.toml`:

```toml
[tools.node]
enabled = true   # default false
```

For the `coding`, `messaging` or `minimal` profile, add `node` to `tools.allow`.
Apply changes with `agentos config reload` without restarting the gateway.

| Action | Arguments | Result |
|---|---|---|
| `list` | none | Each node's `id`, the declared commands the tool supports, their `runnable` status and any refusal reason, plus a count of `other_commands`. Up to 32 nodes and 16,000 characters. |
| `invoke` | `node`, `command`, `params?`, `timeout_ms?` | `{action, node, command, ok, duration_ms, result or error, note}` |

`invoke` goes through the same check as `node.invoke`. The node has to declare
the command, your approval has to hold it and the gateway's policy has to allow
it. The tool is narrower than the method in these ways, and each one refuses by
itself.

- **Only a turn you typed yourself gets it.** That is a turn from the desktop
  app, the console or the CLI on a connection that proved the operator. A
  subagent, a scheduled job, a channel message (your own direct message
  included), an OpenAI-compatible API turn, `POST /api/v1/tools/invoke`, an
  agent's connection and a turn queued on your session by anything else do not
  see the tool. A call from one is refused. A browser console that holds only
  the gateway token is refused too. So is a turn that another message joined
  or followed while it ran: send the request again by itself.
- **Dangerous commands are never run.** `clipboard.read`, `screen.capture`, `system.run` and
  `camera` commands are refused under every permission mode. Run one yourself
  with `agentos nodes invoke` on the gateway's machine.
- **It runs only `notify` and `clipboard.write`.**
  A command the gateway's policy gains later is not added
  to the tool.
- **Your [permission mode](approvals-and-permissions.md) decides.** The tool
  cannot ask you, so it refuses what your mode would ask about first.

| Mode | `notify`, `clipboard.write` |
|---|---|
| Ask | Refused |
| Auto | Runs |
| Bypass | Runs |

A turn with no mode (a sandboxed console) runs nothing.

- **The answer is untrusted.** `result` and `error` come back as JSON text
  inside an `<untrusted source='node:ID/COMMAND'>` envelope, cut at 16000
  characters. A cut answer has `truncated: true` and `result_chars`.
- **A refusal names its reason** with the code of the table above, such as
  `node.invoke.not_approved`. The tool tells the agent what you have to do and
  offers no other way to run the command.
- **The log holds no payload.** A refusal writes one `node_tool.refused` line
  with the reason only.
- **The switch is yours.** `tools.node.enabled` is an owner-only setting. It
  can be turned on only in `agentos.toml`, never by a config RPC. A file edit
  is [held](configuration.md#editing-the-file-while-the-gateway-runs) until you apply it with
  `agentos config reload`.

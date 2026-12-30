import { defineNamespace } from '../registry'

/** Copy of the rebuilt web console's gateway connection surfaces. */
export const webConnection = defineNamespace('webConnection', {
  connectTitle: 'Connect to your gateway',
  connectBody: 'This gateway needs a token before the console can open.',
  connectBodyConnecting: 'The console is connecting to the gateway below.',
  connectWhere:
    'The token is the gateway’s auth.token setting (or AGENTOS_GATEWAY_TOKEN). Run “agentos config get auth.token” on the gateway host to read it.',
  connectAddress: 'Gateway: {address}',
  connectToken: 'Gateway token',
  connectUrl: 'WebSocket URL',
  connectUrlHelp: 'Change this only when the console should reach a different gateway.',
  connectSubmit: 'Connect',
  connectReaching: 'Connecting to {host}…',
  connectUnreachable:
    'Could not reach {host}. Check the WebSocket URL and that the gateway is running, then connect again.',
  connectTokenOptional: 'Leave empty if this gateway does not use a token.',
  connectRejected: 'The gateway rejected this token.',
  connectRateLimited: 'Sign-in is rate limited. Wait a moment, then reload the page to try again.',
  connectTokenStored: 'Stored for this tab only.',

  gatewayUrlTitle: 'Connect to a different gateway?',
  gatewayUrlBody: 'This link asks the console to connect to the gateway at {host}:',
  gatewayUrlNoToken:
    'Your current token is not sent there. If that gateway needs a token, the console asks you for it, and you will need your current token again to come back.',
  gatewayUrlLinkToken:
    'The token in the link is sent to {host}. Your current token is not sent there, and you will need it again to come back.',
  gatewayUrlSaved:
    '{host} becomes this browser’s gateway only after it connects. Only continue if you trust it.',
  gatewayUrlConfirm: 'Connect to {host}',
  gatewayUrlCancel: 'Stay here',

  restarting: 'Restarting gateway…',
  restartingBody: 'The console reconnects as soon as it is back.',
  protocolTitle: 'A newer console is available',
  protocolBody: 'The gateway was upgraded. Reload to load the matching console.',
  protocolReload: 'Reload',

  updateAvailable: 'Update available',
  updateNotice: 'AgentOS {version} is available.',
  updateNoticeLink: 'See Settings › Updates',
  updateDismiss: 'Dismiss',

  updateNow: 'Update now',
  updateConfirmTitle: 'Update to {version}?',
  updateConfirmBody: 'The gateway restarts to finish the update.',
  updateChecking: 'Checking what an update would interrupt…',
  updateCheckFailed: "Couldn't check running work: {message}",
  updateRunningSessions_one: '{count} running session will be interrupted:',
  updateRunningSessions_other: '{count} running sessions will be interrupted:',
  updateDueJobs_one: '{count} scheduled job is due within 10 minutes:',
  updateDueJobs_other: '{count} scheduled jobs are due within 10 minutes:',
  updateNothingRunning: 'Nothing is running right now.',
  updateApply: 'Update and restart',
  updateFailed: 'Update failed: {message}',

  deviceTitle: 'Confirm this is your device',
  deviceBody:
    'This gateway only accepts paired devices from another machine. Sign in with the passkey this browser paired.',
  deviceSignIn: 'Sign in with passkey',
  deviceSigningIn: 'Waiting for the passkey…',
  deviceNotPairedYet: 'This browser is not paired yet?',
  deviceSwitchToPair: 'Pair it with a code',
  deviceAlreadyPaired: 'Already paired?',
  deviceSwitchToSignIn: 'Sign in instead',
  devicePairTitle: 'Pair this browser',
  devicePairBody:
    'On the machine that runs the gateway, run “agentos devices pair” (or Settings › Security in the desktop app) and enter the code it shows. This browser then makes a passkey for this gateway.',
  deviceCode: 'Pairing code',
  deviceCodeHelp: 'Eight characters, good once, for two minutes.',
  deviceLabel: 'Name for this browser',
  deviceLabelDefault: 'My browser',
  devicePairSubmit: 'Create passkey and pair',
  devicePairing: 'Waiting for the passkey…',
  devicePaired: 'Paired. Sign in with the passkey you just made to open the console.',
  deviceListAltered:
    'The gateway stopped accepting paired devices because its list of them was changed outside the gateway. Once it is reset on the gateway’s machine (“agentos devices reset”), pair this browser again.',
  deviceSessionNotSent:
    'The gateway accepted the passkey, but this browser did not send the device session with the connection. Open the console at the gateway’s own https address (not through another site or an embedded view), allow its cookies, and sign in again.',
  deviceErrUnsupported:
    'This browser cannot use a passkey here. Open the console over https in a current Safari, Chrome, Edge or Firefox.',
  deviceErrCancelled: 'The passkey prompt was dismissed. Nothing was sent — tap again to retry.',
  deviceErrUnavailable:
    'This gateway cannot pair a browser yet: set [gateway] public_origin to the https address the console is opened at, then restart it.',
  deviceErrOrigin:
    'Open the console at the gateway’s public address to pair or sign in: a passkey only works on the address it was made for.',
  deviceErrCode:
    'That pairing code is wrong, used or expired. Ask for a new one on the gateway’s machine.',
  deviceErrChallenge: 'That took too long. Tap again.',
  deviceErrKeyFormat:
    'This browser’s passkey is not one the gateway can verify. Use Face ID, Touch ID, Windows Hello or a phone passkey.',
  deviceErrAlreadyPaired:
    'This passkey is already paired with the gateway. Sign in with it, or revoke it on the gateway first to pair it again.',
  deviceErrKeyRevoked:
    'This passkey was revoked and is never paired again. Delete it in this device’s password manager, then pair with the same code: the browser makes a new one.',
  deviceErrFull:
    'The gateway already has as many paired devices as it takes. Revoke one on the gateway, then pair again.',
  deviceErrNotSaved:
    'The gateway could not save the pairing, and the code is spent. Fix it on the gateway’s machine, then ask for a new code.',
  deviceErrVaultLocked:
    'The wallet vault on the gateway is locked. Unlock it on the gateway’s machine, then pair again with a new code.',
  deviceErrNotPaired:
    'That passkey is not paired with this gateway, or it did not confirm it is you. Pair this browser again if it was revoked.',
  deviceErrRateLimited: 'Too many failed attempts. Wait a few minutes, then try again.',
  deviceErrNetwork: 'Could not reach the gateway. Check the connection, then tap again.',
  deviceErrFailed: 'That did not work. Tap again; if it keeps failing, pair this browser again.',
  devicesTitle: 'Paired devices',
  devicesBody:
    'The machines and browsers this gateway accepts from the network. Revoking one ends its sessions and its open connections at once.',
  devicesEmpty: 'No device is paired with this gateway.',
  devicesUnavailable: 'The list of paired devices is not available on this connection.',
  devicesTampered:
    'The paired-devices file failed its integrity check: no device is accepted until it is reset on the gateway’s machine (“agentos devices reset”).',
  devicesThis: 'This browser',
  devicesKindPasskey: 'Passkey',
  devicesKindPasskeySynced: 'Passkey (synced)',
  devicesKindKey: 'App or CLI key',
  devicesLastUsed: 'Last used {when}',
  devicesNeverUsed: 'Never used',
  devicesRevoke: 'Revoke',
  devicesRevokeConfirm: 'Revoke {label}?',
  devicesRevoked: 'Device revoked.',
  devicesRevokeFailed: 'Could not revoke: {message}',
  devicesSignOut: 'Sign this browser out',
  devicesSignedOut: 'Signed out. Reconnecting…',

  disconnect: 'Disconnect',
  disconnected: 'Disconnected. Use Reconnect to connect again.',
  settingsTokenOptional: 'Optional: this gateway does not require a token.',
  settingsUnreachable:
    'Could not reach {host}. The previous address is kept until a gateway answers.',
} as const)

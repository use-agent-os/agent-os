import { defineNamespace } from '../registry'

/** Copy of the sheet that asks a paired browser's passkey to sign one request. */
export const webSign = defineNamespace('webSign', {
  title: 'Confirm with your passkey',
  body: 'This gateway takes this change from a browser only when your passkey signs it. Check what is below: it is exactly what gets signed.',
  request: 'Request',
  nothing: 'This request carries no values.',
  secrets: 'Sent with it, bound to the signature, not shown: {names}',
  confirm: 'Confirm with passkey',
  preparing: 'Getting ready…',
  asking: 'Waiting for the passkey…',
  cancel: 'Cancel',
  dismissed: 'The passkey prompt was dismissed. Nothing was sent — tap again to retry.',
  failed: 'The passkey did not sign. Nothing was sent — tap again to retry.',
  cancelled: 'Cancelled: nothing was sent.',
  unsupported: 'This browser cannot use a passkey here, so the change cannot be confirmed.',
  notPasskey: 'This connection has no passkey to confirm with. Sign in with your passkey again.',
  gatewayOutdated:
    'This gateway is older than this page and takes signed requests in another form. Nothing was signed: update the gateway, then reload.',
  appOutdated:
    'This gateway takes signed requests in a newer form than this page. Nothing was signed: reload the page.',
  busy: 'Another change is waiting for your passkey. Confirm or cancel it first.',
  noTerms:
    'The terms of this approval could not be read from the gateway, so it was not signed. Reload and try again.',
  changed:
    'The terms changed on the gateway since they were shown here. Nothing was signed: review them again.',
  noUnlock:
    'The terms of unlocking this chat could not be shown, so nothing was signed. Reload and try again.',
  exact: 'The exact values being signed (a key or password among them is named, not printed)',
  termsLabel: 'What gets signed, in words',
  rowsLabel: 'The values that get signed',
} as const)

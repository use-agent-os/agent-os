import { isGatewayUrl } from './api-origin'
import { DEVICE_SESSION_HEADER, readDeviceSession, readStoredToken } from './credentials'

/** Read the per-tab gateway token without letting blocked storage break a request. */
export function sessionAuthToken(): string {
  return readStoredToken()
}

/**
 * The paired-device session header for a request to `url`, when this client
 * holds one. Like the token, it goes to the connected gateway and nowhere else.
 */
export function deviceSessionHeaders(url: string): Record<string, string> {
  const session = readDeviceSession()
  return session && isGatewayUrl(url) ? { [DEVICE_SESSION_HEADER]: session } : {}
}

/**
 * Headers for a REST request to `url`, with the tab's gateway token when one
 * is set, and the device session when there is one. Both belong to the
 * gateway the console is connected to, so a request to any other origin
 * never carries them.
 */
export function authenticatedHeaders(
  url: string,
  extra: Record<string, string> = {},
): Record<string, string> {
  const headers = { ...extra, ...deviceSessionHeaders(url) }
  const token = sessionAuthToken()
  if (token && isGatewayUrl(url)) headers.Authorization = `Bearer ${token}`
  return headers
}

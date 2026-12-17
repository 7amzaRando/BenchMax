import { fetchJson } from './http'

export interface AuthStatus {
  lan_required: boolean;
  password_set: boolean;
  authenticated: boolean;
  /** Runtime LAN switch (records/.lan_enabled). Optional-compatible: older payloads omit it. */
  lan_enabled?: boolean;
}

export function authStatus() {
  return fetchJson<AuthStatus>('/auth/status');
}

/** Flip the runtime LAN access switch (loopback only). Instant, no restart. */

export function setLanAccess(enabled: boolean) {
  return fetchJson<{ status: string; enabled: boolean }>('/lan', {
    method: 'POST',
    body: JSON.stringify({ enabled }),
  });
}

export function authLogin(password: string) {
  return fetchJson<{ token: string }>('/auth/login', {
    method: 'POST',
    body: JSON.stringify({ password }),
  });
}

/** Revoke this browser's Bearer token server-side (LAN logout). */

export function logout() {
  return fetchJson<{ status: string; revoked: boolean }>('/auth/logout', {
    method: 'POST',
  });
}

export function authSetup(password: string) {
  return fetchJson<{ status: string }>('/auth/setup', {
    method: 'POST',
    body: JSON.stringify({ password }),
  });
}

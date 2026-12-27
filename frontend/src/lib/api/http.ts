export const BASE = '/api';

const LAN_TOKEN_KEY = 'bm_lan_token';

/** LAN Bearer token, tab-scoped in sessionStorage so it dies with the tab.
 *  One-time migration: older builds kept it in localStorage for 30 days, so
 *  move that value over and delete the old key. */
export function getLanToken(): string | null {
  try {
    if (typeof sessionStorage === 'undefined') return null;
    const current = sessionStorage.getItem(LAN_TOKEN_KEY);
    if (current) return current;
    const legacy = typeof localStorage !== 'undefined' ? localStorage.getItem(LAN_TOKEN_KEY) : null;
    if (legacy) {
      sessionStorage.setItem(LAN_TOKEN_KEY, legacy);
      localStorage.removeItem(LAN_TOKEN_KEY);
      return legacy;
    }
    return null;
  } catch {
    return null;
  }
}

/** Store (or clear, with null) the LAN Bearer token for this tab. */
export function setLanToken(token: string | null): void {
  try {
    if (typeof sessionStorage !== 'undefined') {
      if (token) sessionStorage.setItem(LAN_TOKEN_KEY, token);
      else sessionStorage.removeItem(LAN_TOKEN_KEY);
    }
    // Never leave a long-lived copy behind, including after a logout.
    if (typeof localStorage !== 'undefined') localStorage.removeItem(LAN_TOKEN_KEY);
  } catch {
    /* storage unavailable — the token just won't persist */
  }
}

export async function fetchJson<T>(url: string, options?: RequestInit): Promise<T> {
  const token = getLanToken();
  const res = await fetch(`${BASE}${url}`, {
    ...options,
    headers: {
      'Content-Type': 'application/json',
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
      ...options?.headers,
    },
  });
  if (!res.ok) {
    const err = await res.text().catch(() => 'Unknown error');
    let msg = err;
    try { const j = JSON.parse(err); if (j?.detail) msg = typeof j.detail === 'string' ? j.detail : JSON.stringify(j.detail); } catch { /* not JSON — keep raw text */ }
    throw new Error(`HTTP ${res.status}: ${msg}`);
  }
  return res.json();
}

/** Content-Disposition is untrusted input: a server or proxy can put path
 *  separators, quotes or control characters in the filename. Reduce it to a
 *  plain basename before handing it to `a.download`, and fall back to a safe
 *  name when nothing usable remains. */
function sanitizeDownloadFilename(value: string): string {
  const basename = value.split(/[\\/]/).pop() ?? ''
  return basename.replace(/[\\/"'\x00-\x1f\x7f]/g, '').trim()
}

/** Fetch a file from /api with the LAN Bearer token attached, then trigger a
 *  browser download. Plain `<a href>` links never carry Authorization, so
 *  they 401 on LAN-gated servers. Honours the server's Content-Disposition
 *  filename when present; otherwise uses `fallbackFilename`. */
export async function downloadAuthorized(path: string, fallbackFilename: string) {
  const token = getLanToken();
  const res = await fetch(`${BASE}${path}`, {
    headers: token ? { Authorization: `Bearer ${token}` } : {},
  });
  if (!res.ok) {
    const text = await res.text().catch(() => 'Unknown error');
    throw new Error(`HTTP ${res.status}: ${text}`);
  }
  const cd = res.headers.get('content-disposition') || '';
  const match = cd.match(/filename\s*=\s*(?:"([^"]*)"|([^;\s]+))/i);
  const serverName = sanitizeDownloadFilename(match?.[1] ?? match?.[2] ?? '');
  const filename = serverName || sanitizeDownloadFilename(fallbackFilename) || 'download';
  const blob = await res.blob();
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  // Defer the revoke: revoking synchronously can cancel the download in
  // some browsers (Firefox) before the click is processed.
  setTimeout(() => URL.revokeObjectURL(url), 0);
}

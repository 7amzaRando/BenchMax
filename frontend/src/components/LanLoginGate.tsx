import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react';
import { authLogin, authStatus } from '@/lib/api';
import { LoadingScreen } from '@/components/ui/loading-state';
import { Spinner } from '@/components/ui/spinner';

/** Broadcast a LAN logout so tabs drop secrets they keep in memory only
 *  (e.g. the leaderboard sync key). No raw secret travels with the event. */
export function clearLanHeldSecrets() {
  if (typeof window === 'undefined') return;
  window.dispatchEvent(new CustomEvent('benchmax:lan-logout'));
}

type GateState =
  | { kind: 'loading' }
  | { kind: 'open' }
  | { kind: 'no-password' }
  | { kind: 'disabled' }
  | { kind: 'login' };

export default function LanLoginGate({ children }: { children: ReactNode }) {
  const [gate, setGate] = useState<GateState>({ kind: 'loading' });
  const [password, setPassword] = useState('');
  const [error, setError] = useState('');
  const [submitting, setSubmitting] = useState(false);
  const lanTokenSeenRef = useRef(false);

  const check = useCallback(async () => {
    setGate({ kind: 'loading' });
    setError('');
    try {
      const s = await authStatus();
      try { lanTokenSeenRef.current = !!localStorage.getItem('bm_lan_token') } catch { /* storage unavailable */ }
      if (!s.lan_required || s.authenticated) {
        setGate({ kind: 'open' });
      } else {
        // Any state that withholds the app from this browser is a logout:
        // in-memory credentials must not outlive the LAN session.
        clearLanHeldSecrets();
        if (s.lan_enabled === false) {
          setGate({ kind: 'disabled' });
        } else if (!s.password_set) {
          setGate({ kind: 'no-password' });
        } else {
          setGate({ kind: 'login' });
        }
      }
    } catch {
      // If the status endpoint is unreachable (e.g. server down), do not
      // block the app — the existing ServerStatusBanner covers that case.
      setGate({ kind: 'open' });
    }
  }, []);

  useEffect(() => {
    void check();
  }, [check]);

  // Settings' "Log out of this browser" removes bm_lan_token without
  // re-rendering this gate. Detect that removal and lock + clear held secrets.
  useEffect(() => {
    const id = setInterval(() => {
      try {
        if (lanTokenSeenRef.current && !localStorage.getItem('bm_lan_token')) {
          lanTokenSeenRef.current = false;
          clearLanHeldSecrets();
          void check();
        }
      } catch { /* storage unavailable — nothing to watch */ }
    }, 1000);
    return () => clearInterval(id);
  }, [check]);

  const submit = useCallback(async () => {
    if (!password || submitting) return;
    setSubmitting(true);
    setError('');
    try {
      const res = await authLogin(password);
      try {
        localStorage.setItem('bm_lan_token', res.token);
        lanTokenSeenRef.current = true;
      } catch {
        /* storage unavailable — still unlock for this session */
      }
      setGate({ kind: 'open' });
    } catch (e) {
      setError(e instanceof Error && e.message.includes('HTTP 401') ? 'Wrong password — try again.' : 'Login failed — try again.');
    } finally {
      setSubmitting(false);
    }
  }, [password, submitting]);

  if (gate.kind === 'loading') {
    return <LoadingScreen label="Connecting to BenchMax…" />;
  }

  if (gate.kind === 'open') return <>{children}</>;

  if (gate.kind === 'disabled') {
    return (
      <div className="min-h-screen bg-background text-foreground flex items-center justify-center p-8">
        <div className="w-full max-w-md rounded-xl border border-border bg-card p-8 text-center shadow-sm space-y-4">
          <h1 className="text-xl font-bold font-display">LAN access is turned off</h1>
          <p className="text-sm text-muted-foreground">
            The owner disabled network access to this BenchMax server. Ask them to turn it back on in Settings → Access &amp; secrets.
          </p>
          <button
            type="button"
            onClick={() => void check()}
            className="px-4 py-2 bg-primary text-white rounded-lg text-sm font-medium hover:bg-[var(--primary-dark)]"
          >
            Retry
          </button>
        </div>
      </div>
    );
  }

  if (gate.kind === 'no-password') {
    return (
      <div className="min-h-screen bg-background text-foreground flex items-center justify-center p-8">
        <div className="w-full max-w-md rounded-xl border border-border bg-card p-8 text-center shadow-sm space-y-4">
          <h1 className="text-xl font-bold font-display">LAN access locked</h1>
          <p className="text-sm text-muted-foreground">
            This BenchMax server is shared on the network and has no LAN password yet. Ask the server owner to run: py cli.py set-password
          </p>
          <button
            type="button"
            onClick={() => void check()}
            className="px-4 py-2 bg-primary text-white rounded-lg text-sm font-medium hover:bg-[var(--primary-dark)]"
          >
            Retry
          </button>
        </div>
      </div>
    );
  }

  return (
    <div className="min-h-screen bg-background text-foreground flex items-center justify-center p-8">
      <div className="w-full max-w-md rounded-xl border border-border bg-card p-8 shadow-sm space-y-4">
        <h1 className="text-xl font-bold font-display text-center">BenchMax LAN Login</h1>
        <p className="text-sm text-muted-foreground text-center">
          This BenchMax server is shared on the network. Enter the LAN password to continue.
        </p>
        <input
          type="password"
          value={password}
          onChange={(e) => setPassword(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter') void submit();
          }}
          placeholder="LAN password"
          aria-label="LAN password"
          autoComplete="current-password"
          className="w-full px-3 py-2 rounded-lg border border-border bg-background text-sm focus:outline-none focus:ring-2 focus:ring-primary/50"
        />
        {error && (
          <p role="alert" className="text-sm text-red-600 dark:text-red-400 text-center">
            {error}
          </p>
        )}
        <button
          type="button"
          onClick={() => void submit()}
          disabled={!password || submitting}
          className="w-full inline-flex items-center justify-center gap-1.5 px-4 py-2 bg-primary text-white rounded-lg text-sm font-medium hover:bg-[var(--primary-dark)] disabled:opacity-50"
        >
          {submitting && <Spinner size="sm" />}
          {submitting ? 'Unlocking…' : 'Unlock'}
        </button>
      </div>
    </div>
  );
}

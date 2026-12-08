import { create } from 'zustand';

// ---------------------------------------------------------------------------
// The operator session
// ---------------------------------------------------------------------------
//
// The API key identifies a client; it does not make the client the operator.
// The operator signs in with a bootstrap credential and gets a short-lived
// session token, which every request carries in the `X-ALP-Operator` header
// (see `alp.server.operator`). The token lives in this store and in
// sessionStorage: it survives a reload, but not a new browser session, and it
// never goes to localStorage, a URL or a log.

/** The request header that carries the session token. */
export const OPERATOR_HEADER = 'X-ALP-Operator';

/** The sessionStorage key of the signed-in session. */
export const OPERATOR_SESSION_KEY = 'alp-operator-session';

export interface OperatorSession {
  /** The session token. A secret: never log it or put it in a URL. */
  token: string;
  /** The API base URL of the server that issued it; it goes to that server only. */
  server: string;
  operatorId: string;
  /** Epoch seconds. */
  createdAt: number;
  /** Epoch seconds. */
  expiresAt: number;
  /** Whether chat may use the model control tools in this session. */
  controlTools: boolean;
}

function sessionStore(): Storage | null {
  try {
    return typeof sessionStorage === 'undefined' ? null : sessionStorage;
  } catch {
    // Storage is blocked (privacy settings): keep the session in memory only.
    return null;
  }
}

/** A stored session, or null when `value` is not one. */
export function parseOperatorSession(value: unknown): OperatorSession | null {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return null;
  const v = value as Record<string, unknown>;
  if (typeof v.token !== 'string' || !v.token) return null;
  const seconds = (n: unknown) => (typeof n === 'number' && Number.isFinite(n) ? n : 0);
  return {
    token: v.token,
    server: typeof v.server === 'string' ? v.server : '',
    operatorId: typeof v.operatorId === 'string' ? v.operatorId : '',
    createdAt: seconds(v.createdAt),
    expiresAt: seconds(v.expiresAt),
    controlTools: v.controlTools === true,
  };
}

/** The session this tab signed in with, from sessionStorage. */
export function readStoredOperatorSession(): OperatorSession | null {
  const storage = sessionStore();
  if (!storage) return null;
  try {
    const raw = storage.getItem(OPERATOR_SESSION_KEY);
    return raw ? parseOperatorSession(JSON.parse(raw)) : null;
  } catch {
    return null;
  }
}

function storeOperatorSession(session: OperatorSession | null): void {
  const storage = sessionStore();
  if (!storage) return;
  try {
    if (session) storage.setItem(OPERATOR_SESSION_KEY, JSON.stringify(session));
    else storage.removeItem(OPERATOR_SESSION_KEY);
  } catch {
    // Full or blocked storage: the session still works until a reload.
  }
}

/** True once the session's expiry time has passed. */
export function operatorSessionExpired(session: OperatorSession, now: number = Date.now()): boolean {
  return session.expiresAt > 0 && session.expiresAt * 1000 <= now;
}

interface OperatorSessionState {
  session: OperatorSession | null;
  setSession: (session: OperatorSession) => void;
  clearSession: () => void;
}

export const useOperatorSession = create<OperatorSessionState>((set) => ({
  session: readStoredOperatorSession(),
  setSession: (session) => {
    storeOperatorSession(session);
    set({ session });
  },
  clearSession: () => {
    storeOperatorSession(null);
    set({ session: null });
  },
}));

/**
 * The token to send with a request to `server` (the API base URL), or null
 * when signed out, expired, or signed in to another server.
 */
export function operatorSessionToken(server: string, now: number = Date.now()): string | null {
  const { session } = useOperatorSession.getState();
  if (!session || session.server !== server || operatorSessionExpired(session, now)) return null;
  return session.token;
}

/**
 * Forget the session the server rejected. Only `token` is dropped: a session
 * signed in after the rejected request was sent stays.
 */
export function dropOperatorSession(token: string | null): void {
  const { session, clearSession } = useOperatorSession.getState();
  if (!session) return;
  if (session.token === token || operatorSessionExpired(session)) clearSession();
}

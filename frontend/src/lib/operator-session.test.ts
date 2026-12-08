import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

// The operator session token is a secret with a short life: it survives a
// reload (sessionStorage) but never a new browser session, so it must not
// reach localStorage.

class MemoryStorage {
  private store = new Map<string, string>();
  getItem(k: string): string | null {
    return this.store.has(k) ? (this.store.get(k) as string) : null;
  }
  setItem(k: string, v: string): void {
    this.store.set(k, String(v));
  }
  removeItem(k: string): void {
    this.store.delete(k);
  }
  get size(): number {
    return this.store.size;
  }
}

let local: MemoryStorage;
let session: MemoryStorage;

beforeEach(() => {
  vi.resetModules();
  local = new MemoryStorage();
  session = new MemoryStorage();
  vi.stubGlobal('localStorage', local);
  vi.stubGlobal('sessionStorage', session);
});

afterEach(() => {
  vi.unstubAllGlobals();
});

const fresh = () => import('./operator-session');

const signedIn = (extra: Record<string, unknown> = {}) => ({
  token: 'alp_op_secret',
  server: '',
  operatorId: 'op-1',
  createdAt: 1_000,
  expiresAt: 4_000_000_000,
  controlTools: false,
  ...extra,
});

describe('operator session storage', () => {
  it('keeps the session in sessionStorage and never in localStorage', async () => {
    const { useOperatorSession, OPERATOR_SESSION_KEY } = await fresh();
    useOperatorSession.getState().setSession(signedIn());

    expect(JSON.parse(session.getItem(OPERATOR_SESSION_KEY) ?? 'null')).toMatchObject({ token: 'alp_op_secret' });
    expect(local.size).toBe(0);
  });

  it('survives a reload of the page', async () => {
    (await fresh()).useOperatorSession.getState().setSession(signedIn());
    vi.resetModules();
    const { useOperatorSession, operatorSessionToken } = await fresh();
    expect(useOperatorSession.getState().session?.operatorId).toBe('op-1');
    expect(operatorSessionToken('')).toBe('alp_op_secret');
  });

  it('does not read a session someone put in localStorage', async () => {
    local.setItem('alp-operator-session', JSON.stringify(signedIn()));
    const { useOperatorSession } = await fresh();
    expect(useOperatorSession.getState().session).toBeNull();
  });

  it('forgets the session on sign-out', async () => {
    const { useOperatorSession, OPERATOR_SESSION_KEY } = await fresh();
    useOperatorSession.getState().setSession(signedIn());
    useOperatorSession.getState().clearSession();
    expect(session.getItem(OPERATOR_SESSION_KEY)).toBeNull();
    expect(useOperatorSession.getState().session).toBeNull();
  });

  it('starts signed out when the stored value is unreadable', async () => {
    session.setItem('alp-operator-session', '{not json');
    expect((await fresh()).useOperatorSession.getState().session).toBeNull();
  });

  it('works in memory when storage is blocked', async () => {
    vi.stubGlobal('sessionStorage', {
      getItem: () => { throw new Error('blocked'); },
      setItem: () => { throw new Error('blocked'); },
      removeItem: () => { throw new Error('blocked'); },
    });
    const { useOperatorSession, operatorSessionToken } = await fresh();
    useOperatorSession.getState().setSession(signedIn());
    expect(operatorSessionToken('')).toBe('alp_op_secret');
  });
});

describe('operatorSessionToken', () => {
  it('is null when signed out', async () => {
    expect((await fresh()).operatorSessionToken('')).toBeNull();
  });

  it('is null once the session has expired', async () => {
    const { useOperatorSession, operatorSessionToken } = await fresh();
    useOperatorSession.getState().setSession(signedIn({ expiresAt: 100 }));
    expect(operatorSessionToken('', 99_000)).toBe('alp_op_secret');
    expect(operatorSessionToken('', 100_000)).toBeNull();
  });

  it('goes only to the server that issued the session', async () => {
    const { useOperatorSession, operatorSessionToken } = await fresh();
    useOperatorSession.getState().setSession(signedIn({ server: 'http://127.0.0.1:8000' }));
    expect(operatorSessionToken('http://127.0.0.1:8000')).toBe('alp_op_secret');
    expect(operatorSessionToken('https://alp.example')).toBeNull();
  });
});

describe('dropOperatorSession', () => {
  it('drops the session the server rejected', async () => {
    const { useOperatorSession, dropOperatorSession } = await fresh();
    useOperatorSession.getState().setSession(signedIn());
    dropOperatorSession('alp_op_secret');
    expect(useOperatorSession.getState().session).toBeNull();
  });

  it('keeps a newer session signed in after the rejected request was sent', async () => {
    const { useOperatorSession, dropOperatorSession } = await fresh();
    useOperatorSession.getState().setSession(signedIn({ token: 'alp_op_new' }));
    dropOperatorSession('alp_op_secret');
    dropOperatorSession(null);
    expect(useOperatorSession.getState().session?.token).toBe('alp_op_new');
  });

  it('drops an expired session even when none was sent', async () => {
    const { useOperatorSession, dropOperatorSession } = await fresh();
    useOperatorSession.getState().setSession(signedIn({ expiresAt: 1 }));
    dropOperatorSession(null);
    expect(useOperatorSession.getState().session).toBeNull();
  });
});

import { afterEach, beforeEach, describe, expect, expectTypeOf, it, vi } from 'vitest';
import type { TriggerSyncResponse } from '../types/connectors';

// Every call in connectors-api.ts must go through apiFetch() (not a bare
// fetch()) so the Bearer auth header is attached when ALP_API_KEY is set.
// Direct fetch() calls silently 401 against an authenticated server (#266).

const SETTINGS_KEY = 'alp-settings';
const fetchMock = vi.fn<typeof fetch>();

// Minimal in-memory localStorage stub so the helpers can run under node
// (no jsdom dependency) -- mirrors api.auth.test.ts.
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
  clear(): void {
    this.store.clear();
  }
}

beforeEach(() => {
  vi.resetModules();
  fetchMock.mockReset();
  globalThis.fetch = fetchMock;
  // The page's language, which the sign-in pages of the server follow.
  vi.stubGlobal('document', { documentElement: { lang: 'de' } });
  (globalThis as unknown as { localStorage: MemoryStorage }).localStorage =
    new MemoryStorage();
  localStorage.setItem(
    SETTINGS_KEY,
    JSON.stringify({ apiKey: 'sk-local-123' }),
  );
});

afterEach(() => {
  (globalThis as unknown as { localStorage?: MemoryStorage }).localStorage =
    undefined;
});

async function freshConnectorsApi() {
  // Re-import to pick up the current localStorage stub.
  return await import('./connectors-api');
}

function okJson(body: unknown = {}): Response {
  return new Response(JSON.stringify(body), {
    status: 200,
    headers: { 'Content-Type': 'application/json' },
  });
}

function authHeaderSent(): string | undefined {
  const [, init] = fetchMock.mock.calls[0] as [string, RequestInit?];
  const headers = init?.headers as Record<string, string> | undefined;
  return headers?.Authorization;
}

describe('connectors-api sends the Bearer auth header', () => {
  it('listConnectors', async () => {
    fetchMock.mockResolvedValue(okJson({ connectors: [] }));
    const { listConnectors } = await freshConnectorsApi();
    await listConnectors();
    expect(authHeaderSent()).toBe('Bearer sk-local-123');
  });

  it('getConnector', async () => {
    fetchMock.mockResolvedValue(okJson({}));
    const { getConnector } = await freshConnectorsApi();
    await getConnector('gmail');
    expect(authHeaderSent()).toBe('Bearer sk-local-123');
  });

  it('connectSource', async () => {
    fetchMock.mockResolvedValue(okJson({}));
    const { connectSource } = await freshConnectorsApi();
    await connectSource('gmail', {});
    expect(authHeaderSent()).toBe('Bearer sk-local-123');
  });

  it('disconnectSource', async () => {
    fetchMock.mockResolvedValue(okJson({}));
    const { disconnectSource } = await freshConnectorsApi();
    await disconnectSource('gmail');
    expect(authHeaderSent()).toBe('Bearer sk-local-123');
  });

  it('disconnectSource surfaces a 409 with its actionable backend detail', async () => {
    fetchMock.mockResolvedValue(
      new Response(
        JSON.stringify({
          detail: "Sync for 'gmail' is still stopping; indexed content was not purged",
        }),
        {
          status: 409,
          headers: { 'Content-Type': 'application/json' },
        },
      ),
    );
    const { ConnectorApiError, disconnectSource } = await freshConnectorsApi();

    await expect(disconnectSource('gmail')).rejects.toEqual(
      expect.objectContaining({
        name: ConnectorApiError.name,
        status: 409,
        message: expect.stringContaining('still stopping'),
      }),
    );
  });

  it('keeps a pending disconnect active and retries until cleanup succeeds', async () => {
    fetchMock
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ detail: 'Sync is still stopping' }), {
          status: 409,
          headers: { 'Content-Type': 'application/json' },
        }),
      )
      .mockResolvedValueOnce(okJson({ status: 'disconnected' }));
    const onPending = vi.fn();
    const { disconnectSourceUntilComplete } = await freshConnectorsApi();

    await disconnectSourceUntilComplete('gmail', {
      retryDelayMs: 0,
      onPending,
    });

    expect(onPending).toHaveBeenCalledOnce();
    expect(onPending).toHaveBeenCalledWith('Sync is still stopping');
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it('getSyncStatus', async () => {
    fetchMock.mockResolvedValue(okJson({}));
    const { getSyncStatus } = await freshConnectorsApi();
    await getSyncStatus('gmail');
    expect(authHeaderSent()).toBe('Bearer sk-local-123');
  });

  it('triggerSync', async () => {
    fetchMock.mockResolvedValue(okJson({ connector_id: 'gmail', status: 'started' }));
    const { triggerSync } = await freshConnectorsApi();
    // POST /sync only starts the background sync: it reports no counts.
    // Regression: the type promised a `chunks_indexed` the server never sends.
    expectTypeOf(triggerSync).returns.resolves.toEqualTypeOf<TriggerSyncResponse>();
    expectTypeOf<TriggerSyncResponse>().not.toHaveProperty('chunks_indexed');
    expect(await triggerSync('gmail')).toEqual({ connector_id: 'gmail', status: 'started' });
    expect(authHeaderSent()).toBe('Bearer sk-local-123');
  });

  it('OAuth start is an authenticated POST and the popup gets the consent URL', async () => {
    vi.useFakeTimers();
    const popup = { opener: {} as unknown, location: { href: 'about:blank' }, close: vi.fn() };
    const open = vi.fn(() => popup);
    vi.stubGlobal('window', { open });
    try {
      const consent = 'https://accounts.example/auth?state=abc';
      fetchMock
        .mockResolvedValueOnce(okJson({ auth_url: consent }))
        .mockResolvedValueOnce(okJson({ connected: false }))
        .mockResolvedValueOnce(okJson({ connected: true }));
      const { startServerOAuth } = await freshConnectorsApi();

      let resolved = false;
      const flow = startServerOAuth('spotify').then(() => {
        resolved = true;
      });
      // The popup opens before the first await, inside the user's click.
      expect(open).toHaveBeenCalledWith('about:blank', '_blank', 'width=600,height=700');
      await vi.advanceTimersByTimeAsync(0);
      const [url, init] = fetchMock.mock.calls[0];
      expect(String(url)).toContain('/v1/connectors/spotify/oauth/start');
      expect(init?.method).toBe('POST');
      expect(authHeaderSent()).toBe('Bearer sk-local-123');
      expect((init?.headers as Record<string, string>)['Accept-Language']).toBe('de');
      expect(popup.location.href).toBe(consent);
      expect(popup.opener).toBeNull();

      await vi.advanceTimersByTimeAsync(2000);
      expect(resolved).toBe(false);
      await vi.advanceTimersByTimeAsync(2000);
      await flow;

      expect(resolved).toBe(true);
      expect(fetchMock).toHaveBeenCalledTimes(3);
      expect(open).toHaveBeenCalledOnce();
    } finally {
      vi.useRealTimers();
      vi.unstubAllGlobals();
    }
  });

  it('OAuth start failure closes the empty popup and reports the server detail', async () => {
    const popup = { opener: {} as unknown, location: { href: 'about:blank' }, close: vi.fn() };
    vi.stubGlobal('window', { open: vi.fn(() => popup) });
    try {
      fetchMock.mockResolvedValueOnce(
        new Response(JSON.stringify({ detail: 'No client credentials configured' }), {
          status: 400,
          headers: { 'Content-Type': 'application/json' },
        }),
      );
      const { startServerOAuth } = await freshConnectorsApi();

      await expect(startServerOAuth('gdrive')).rejects.toThrow('No client credentials configured');
      expect(popup.close).toHaveBeenCalledOnce();
      expect(popup.location.href).toBe('about:blank');
    } finally {
      vi.unstubAllGlobals();
    }
  });
});

// Apple apps, iMessage and Hacker News take no credential: Connect posts an
// empty request, and the server stores the opt-in or says what to fix.
describe('connecting a local connector', () => {
  it('posts a request with no fields', async () => {
    fetchMock.mockResolvedValueOnce(okJson({ connector_id: 'apple_notes', connected: true, status: 'connected' }));
    const { connectSource } = await freshConnectorsApi();

    await connectSource('apple_notes', {});

    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toContain('/v1/connectors/apple_notes/connect');
    expect(init.method).toBe('POST');
    expect(init.body).toBe('{}');
  });

  it('reports the server’s reason as written', async () => {
    const detail = 'ALP can’t read Notes. Give the app that runs ALP Full Disk Access, then try again.';
    fetchMock.mockResolvedValueOnce(
      new Response(JSON.stringify({ detail }), { status: 400, headers: { 'Content-Type': 'application/json' } }),
    );
    const { connectSource } = await freshConnectorsApi();

    await expect(connectSource('apple_notes', {})).rejects.toHaveProperty('message', detail);
  });
});

// Choosing a folder needs the operator session on top of the API key.
describe('connecting a folder', () => {
  it.each([
    [401, 'This action needs an operator session. Sign in as the operator in Settings.', 'signed-out'],
    [403, 'Operator sessions are not available on this server.', 'unavailable'],
    [403, 'Path is outside the allowed workspace directories.', null],
  ])('codes a %i "%s"', async (status, detail, refusal) => {
    fetchMock.mockResolvedValueOnce(
      new Response(JSON.stringify({ detail }), { status, headers: { 'Content-Type': 'application/json' } }),
    );
    const { connectSource } = await freshConnectorsApi();
    const { operatorRefusal } = await import('./operator-access');

    const error = await connectSource('obsidian', { path: '/vault' }).catch((err: unknown) => err);

    expect(error).toHaveProperty('message', detail);
    expect(operatorRefusal(error)).toBe(refusal);
  });
});

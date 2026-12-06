import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const fetchMock = vi.fn<typeof fetch>();

class MemoryStorage {
  private store = new Map<string, string>();
  getItem(key: string): string | null {
    return this.store.get(key) ?? null;
  }
  setItem(key: string, value: string): void {
    this.store.set(key, value);
  }
}

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });

beforeEach(() => {
  vi.resetModules();
  vi.stubEnv('VITE_API_URL', '');
  fetchMock.mockReset();
  globalThis.fetch = fetchMock;
  (globalThis as unknown as { localStorage: MemoryStorage }).localStorage = new MemoryStorage();
});

afterEach(() => {
  vi.unstubAllEnvs();
  (globalThis as unknown as { localStorage?: MemoryStorage }).localStorage = undefined;
});

describe('preloadModel', () => {
  it('asks the ALP server, never Ollama directly', async () => {
    fetchMock.mockResolvedValue(json({ status: 'loaded', model: 'qwen3.5:9b' }));
    const { preloadModel } = await import('./api');

    await expect(preloadModel('qwen3.5:9b')).resolves.toBe('loaded');

    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [url, init] = fetchMock.mock.calls[0];
    expect(String(url)).toMatch(/\/v1\/models\/load$/);
    expect(String(url)).not.toContain('11434');
    expect(init?.method).toBe('POST');
    expect(JSON.parse(String(init?.body))).toEqual({ model: 'qwen3.5:9b' });
  });

  it('reports a model the server has nothing to load for as skipped', async () => {
    // A hosted NIM, LiteLLM or direct cloud model: the server decides, not the UI.
    fetchMock.mockResolvedValue(json({ status: 'skipped', model: 'moonshotai/kimi-k3.1-pro' }));
    const { preloadModel } = await import('./api');

    await expect(preloadModel('moonshotai/kimi-k3.1-pro')).resolves.toBe('skipped');
  });

  it('shows the server detail when loading fails', async () => {
    fetchMock.mockResolvedValue(json({ detail: 'Ollama unreachable: refused' }, 502));
    const { preloadModel } = await import('./api');

    await expect(preloadModel('qwen3.5:9b')).rejects.toThrow('Ollama unreachable: refused');
  });
});

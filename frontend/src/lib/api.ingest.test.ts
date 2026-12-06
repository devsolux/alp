import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

// The knowledge base uploads and the trace list go through apiFetch, so they
// use the configured server and carry the local API key.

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

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

beforeEach(() => {
  vi.resetModules();
  vi.stubEnv('VITE_API_URL', '');
  vi.stubEnv('VITE_ALP_API_KEY', '');
  fetchMock.mockReset();
  globalThis.fetch = fetchMock;
  const storage = new MemoryStorage();
  storage.setItem('alp-settings', JSON.stringify({ apiUrl: 'http://127.0.0.1:8123', apiKey: 'test-key' }));
  (globalThis as unknown as { localStorage: MemoryStorage }).localStorage = storage;
});

afterEach(() => {
  vi.unstubAllEnvs();
  (globalThis as unknown as { localStorage?: MemoryStorage }).localStorage = undefined;
});

describe('ingestText', () => {
  it('posts the text to the configured server with the API key', async () => {
    fetchMock.mockResolvedValue(json({ chunks_added: 2 }));
    const { ingestText } = await import('./api');

    await expect(ingestText('Notes', 'Hello')).resolves.toEqual({ chunks_added: 2 });

    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe('http://127.0.0.1:8123/v1/connectors/upload/ingest');
    expect(init?.method).toBe('POST');
    expect(init?.headers).toMatchObject({
      Authorization: 'Bearer test-key',
      'Content-Type': 'application/json',
    });
    expect(JSON.parse(String(init?.body))).toEqual({ title: 'Notes', content: 'Hello' });
  });

  it('rejects with the server’s reason', async () => {
    fetchMock.mockResolvedValue(json({ detail: 'Memory backend is not configured.' }, 503));
    const { ingestText } = await import('./api');

    await expect(ingestText('', 'Hello')).rejects.toThrow('Memory backend is not configured.');
  });

  it('says what to do when the server gives no reason', async () => {
    fetchMock.mockResolvedValue(new Response('Bad Gateway', { status: 502 }));
    const { ingestText } = await import('./api');

    await expect(ingestText('', 'Hello')).rejects.toThrow(
      'Couldn’t add the text (HTTP 502). Check that the ALP server is running, then try again.',
    );
  });
});

describe('ingestFiles', () => {
  it('sends each file and the title as form data with the API key', async () => {
    fetchMock.mockResolvedValue(json({ chunks_added: 5 }));
    const { ingestFiles } = await import('./api');
    const files = [new File(['a'], 'a.md'), new File(['b'], 'b.txt')];

    await expect(ingestFiles(files, 'Docs')).resolves.toEqual({ chunks_added: 5 });

    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe('http://127.0.0.1:8123/v1/connectors/upload/ingest/files');
    expect(init?.method).toBe('POST');
    // The browser sets the multipart boundary, so no Content-Type is sent.
    expect(init?.headers).toEqual({ Authorization: 'Bearer test-key' });
    const body = init?.body as FormData;
    expect(body.getAll('files').map((f) => (f as File).name)).toEqual(['a.md', 'b.txt']);
    expect(body.get('title')).toBe('Docs');
  });

  it('leaves the title out when there is none', async () => {
    fetchMock.mockResolvedValue(json({ chunks_added: 1 }));
    const { ingestFiles } = await import('./api');

    await ingestFiles([new File(['a'], 'a.md')]);

    const body = fetchMock.mock.calls[0][1]?.body as FormData;
    expect(body.has('title')).toBe(false);
  });

  it('rejects with the server’s reason', async () => {
    fetchMock.mockResolvedValue(json({ detail: 'Unsupported file type: .exe' }, 400));
    const { ingestFiles } = await import('./api');

    await expect(ingestFiles([new File(['a'], 'a.exe')])).rejects.toThrow('Unsupported file type: .exe');
  });
});

describe('fetchTraces', () => {
  it('reads the trace list from the configured server with the API key', async () => {
    const trace = {
      id: 't1',
      query: 'hello',
      steps: [{ step_type: 'generate', duration_ms: 12, data: { model: 'qwen3.5:9b' } }],
      created_at: '2026-12-05T10:00:00+00:00',
    };
    fetchMock.mockResolvedValue(json({ traces: [trace] }));
    const { fetchTraces } = await import('./api');

    await expect(fetchTraces(50)).resolves.toEqual([trace]);

    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe('http://127.0.0.1:8123/v1/traces?limit=50');
    expect(init?.headers).toMatchObject({ Authorization: 'Bearer test-key' });
  });

  it('rejects when the server fails', async () => {
    fetchMock.mockResolvedValue(new Response('', { status: 500 }));
    const { fetchTraces } = await import('./api');

    await expect(fetchTraces()).rejects.toThrow('Failed: 500');
  });
});

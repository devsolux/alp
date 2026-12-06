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

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });
}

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

describe('fetchServerSettings', () => {
  it('returns the values the server holds', async () => {
    fetchMock.mockResolvedValue(json({ values: { 'speech.voice_speed': 1.2 } }));
    const { fetchServerSettings } = await import('./api');

    await expect(fetchServerSettings()).resolves.toEqual({ 'speech.voice_speed': 1.2 });
    expect(fetchMock.mock.calls[0][0]).toBe('/v1/settings');
  });

  it('says the API is unreachable when the request cannot be sent', async () => {
    fetchMock.mockRejectedValue(new TypeError('Failed to fetch'));
    const { fetchServerSettings } = await import('./api');

    await expect(fetchServerSettings()).rejects.toThrow(/Check the server status and API URL/);
  });
});

describe('saveServerSettings', () => {
  it('sends only the changed values', async () => {
    const update = { values: {}, changed: ['speech.voice_id'], restart_required: [] };
    fetchMock.mockResolvedValue(json(update));
    const { saveServerSettings } = await import('./api');

    await expect(saveServerSettings({ 'speech.voice_id': 'af_heart' })).resolves.toEqual(update);
    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe('/v1/settings');
    expect(init?.method).toBe('PATCH');
    expect(JSON.parse(String(init?.body))).toEqual({ values: { 'speech.voice_id': 'af_heart' } });
  });

  it('names each rejected key', async () => {
    fetchMock.mockResolvedValue(json({ detail: { errors: { 'speech.voice_speed': 'must be between 0.5 and 2.0' } } }, 422));
    const { saveServerSettings, SettingsError } = await import('./api');

    const error = await saveServerSettings({ 'speech.voice_speed': 9 }).catch((e: unknown) => e);
    expect(error).toBeInstanceOf(SettingsError);
    expect((error as InstanceType<typeof SettingsError>).message).toBe('speech.voice_speed must be between 0.5 and 2.0');
    expect((error as InstanceType<typeof SettingsError>).fields).toEqual({ 'speech.voice_speed': 'must be between 0.5 and 2.0' });
  });

  it('keeps a plain rejection message', async () => {
    fetchMock.mockResolvedValue(json({ detail: 'No settings to change' }, 422));
    const { saveServerSettings } = await import('./api');

    await expect(saveServerSettings({})).rejects.toThrow('No settings to change');
  });

  it('shows the HTTP status when the body has no detail', async () => {
    fetchMock.mockResolvedValue(new Response('oops', { status: 500 }));
    const { saveServerSettings } = await import('./api');

    await expect(saveServerSettings({ 'speech.language': 'de' })).rejects.toThrow('Couldn’t save the setting (HTTP 500)');
  });
});

describe('embedding re-indexing', () => {
  it('starts and stops through the reindex endpoint', async () => {
    fetchMock.mockImplementation(async () => json({ state: 'running' }, 202));
    const { startReindex, cancelReindex } = await import('./api');

    await startReindex();
    await cancelReindex();
    expect(fetchMock.mock.calls.map(([url, init]) => [url, init?.method])).toEqual([
      ['/v1/settings/embeddings/reindex', 'POST'],
      ['/v1/settings/embeddings/reindex', 'DELETE'],
    ]);
  });

  it('shows why the server refused', async () => {
    fetchMock.mockResolvedValue(json({ detail: 'Download bge-m3 before re-embedding' }, 409));
    const { startReindex } = await import('./api');

    await expect(startReindex()).rejects.toThrow('Download bge-m3 before re-embedding');
  });
});

describe('fetchVoices', () => {
  it('encodes the engine in the query', async () => {
    fetchMock.mockResolvedValue(json({ engine: 'openai_tts', missing: '', voices: [] }));
    const { fetchVoices } = await import('./api');

    await fetchVoices('openai_tts');
    expect(fetchMock.mock.calls[0][0]).toBe('/v1/settings/speech/voices?engine=openai_tts');
  });

  it('passes on the provider error', async () => {
    fetchMock.mockResolvedValue(json({ detail: 'ElevenLabs rejected the API key' }, 502));
    const { fetchVoices } = await import('./api');

    await expect(fetchVoices('elevenlabs')).rejects.toThrow('ElevenLabs rejected the API key');
  });
});

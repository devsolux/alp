import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const api = vi.hoisted(() => ({ fetchModels: vi.fn() }));

vi.mock('../lib/store', () => ({ useAppStore: vi.fn() }));
vi.mock('../lib/api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../lib/api')>()),
  fetchModels: api.fetchModels,
}));

import { LocalModelList, loadLocalModels } from './SettingsPage';

const fetchMock = vi.fn<typeof fetch>();

beforeEach(() => {
  api.fetchModels.mockReset();
  fetchMock.mockReset();
  vi.stubGlobal('fetch', fetchMock);
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('Settings local model list', () => {
  it('asks the ALP server for the models instead of calling Ollama', async () => {
    api.fetchModels.mockResolvedValue([
      { id: 'qwen3.5:9b', object: 'model', created: 0, owned_by: 'alp', location: 'local' },
      { id: 'llama3.2:3b', object: 'model', created: 0, owned_by: 'alp', location: 'local' },
    ]);

    await expect(loadLocalModels()).resolves.toEqual({ kind: 'ready', models: ['qwen3.5:9b', 'llama3.2:3b'] });
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it('leaves out models the server runs in the cloud', async () => {
    api.fetchModels.mockResolvedValue([
      { id: 'qwen3.5:9b', object: 'model', created: 0, owned_by: 'alp', location: 'local' },
      { id: 'google/gemma-3-4b-it', object: 'model', created: 0, owned_by: 'nim', location: 'cloud' },
    ]);

    await expect(loadLocalModels()).resolves.toEqual({ kind: 'ready', models: ['qwen3.5:9b'] });
  });

  it('reports a failure instead of an empty list', async () => {
    api.fetchModels.mockRejectedValue(new Error('Failed to fetch models: 401'));

    await expect(loadLocalModels()).resolves.toEqual({ kind: 'error' });
  });

  it('shows each model, the empty state, loading and the failure', () => {
    const ready = renderToStaticMarkup(<LocalModelList state={{ kind: 'ready', models: ['qwen3.5:9b'] }} />);
    const empty = renderToStaticMarkup(<LocalModelList state={{ kind: 'ready', models: [] }} />);
    const loading = renderToStaticMarkup(<LocalModelList state={{ kind: 'loading' }} />);
    const failed = renderToStaticMarkup(<LocalModelList state={{ kind: 'error' }} />);

    expect(ready).toContain('aria-label="Local models"');
    expect(ready).toContain('qwen3.5:9b');
    expect(empty).toContain('No models found');
    expect(loading).toContain('Loading models…');
    expect(failed).toContain('role="alert"');
    expect(failed).toContain('Couldn’t list the models. Check that the ALP server is running');
    expect(failed).not.toContain('No models found');
  });
});

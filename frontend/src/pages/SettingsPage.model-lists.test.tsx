import { describe, expect, it, vi } from 'vitest';
import type { CloudKeyCheck, EndpointCheck } from '@/lib/api';
import { cloudProviderOption, localServer } from '@/lib/inference-sources';
import { translator } from '@/lib/locale';

vi.mock('../lib/store', () => ({ useAppStore: vi.fn() }));

import { loadCloudModelList, loadServerModelList } from './SettingsPage';

const en = translator('en');
const openai = cloudProviderOption('openai')!;
const lmstudio = localServer('lmstudio');

describe('Settings cloud model list', () => {
  it('asks with the saved key and keeps the built-in picks first', async () => {
    const check = vi.fn(async (): Promise<CloudKeyCheck> => ({
      status: 'valid',
      models: ['gpt-new-preview', openai.models[1], openai.models[0]],
    }));

    const state = await loadCloudModelList(en, openai, check);

    expect(check).toHaveBeenCalledWith('openai');
    expect(state).toEqual({
      kind: 'ready',
      models: [openai.models[0], openai.models[1], 'gpt-new-preview'],
      live: true,
    });
  });

  it.each<[string, () => Promise<CloudKeyCheck>]>([
    ['lists nothing', async () => ({ status: 'valid', models: [] })],
    ['answers with an error', async () => ({ status: 'unverified', http_status: 503 })],
    ['cannot be reached', async () => ({ status: 'unreachable' })],
    ['cannot be asked', async () => { throw new Error('no key saved'); }],
  ])('falls back to ALP’s suggestions when the provider %s', async (_, check) => {
    await expect(loadCloudModelList(en, openai, check)).resolves.toEqual({
      kind: 'ready',
      models: [...openai.models],
      live: false,
    });
  });

  it('reports a rejected key instead of a list', async () => {
    const state = await loadCloudModelList(en, openai, async () => ({ status: 'invalid' }));

    expect(state).toEqual({
      kind: 'error',
      message: 'OpenAI rejected this API key. Check that you copied all of it, or create a new key.',
    });
  });
});

describe('Settings server model list', () => {
  it('lists what the server offers without naming a model', async () => {
    const check = vi.fn(async (): Promise<EndpointCheck> => ({ status: 'ready', models: ['qwen3.5-9b', 'gemma-4-12b'] }));

    const state = await loadServerModelList(en, lmstudio, ' http://localhost:1234/v1 ', ' ', check);

    expect(check).toHaveBeenCalledWith('http://localhost:1234/v1', null, undefined);
    expect(state).toEqual({ kind: 'ready', models: ['qwen3.5-9b', 'gemma-4-12b'], live: true });
  });

  it('checks the address before it asks', async () => {
    const check = vi.fn();

    const state = await loadServerModelList(en, lmstudio, 'http://localhost:8000/v1', '', check);

    expect(check).not.toHaveBeenCalled();
    expect(state).toEqual({ kind: 'error', message: 'Port 8000 is ALP’s own server. Start LM Studio on another port, such as 8001.' });
  });

  it.each<[EndpointCheck, string]>([
    [{ status: 'ready', models: [] }, 'The server is running, but it lists no models. Load a model in LM Studio, then try again.'],
    [{ status: 'unreachable' }, 'Couldn’t reach http://localhost:1234/v1. Make sure LM Studio is running and the URL is right.'],
    [{ status: 'unauthorized' }, 'The server rejected the API key. Check the key, or leave it blank if the server doesn’t need one.'],
  ])('explains a server that gives no list ($status)', async (result, message) => {
    const state = await loadServerModelList(en, lmstudio, 'http://localhost:1234/v1', 'key', async () => result);

    expect(state).toEqual({ kind: 'error', message });
  });

  it('passes on the shell’s own error', async () => {
    const state = await loadServerModelList(en, lmstudio, 'http://localhost:1234/v1', '', async () => {
      throw new Error('Inference source is configurable in the desktop app only.');
    });

    expect(state).toEqual({ kind: 'error', message: 'Inference source is configurable in the desktop app only.' });
  });
});

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import type { ModelInfo } from '../types';

class MemoryStorage {
  private store = new Map<string, string>();

  getItem(key: string): string | null {
    return this.store.get(key) ?? null;
  }

  setItem(key: string, value: string): void {
    this.store.set(key, String(value));
  }
}

const model = (id: string): ModelInfo => ({
  id,
  object: 'model',
  created: 0,
  owned_by: 'alp',
  location: 'local',
});

beforeEach(() => {
  vi.resetModules();
  (globalThis as unknown as { localStorage: MemoryStorage }).localStorage =
    new MemoryStorage();
});

afterEach(() => {
  (globalThis as unknown as { localStorage?: MemoryStorage }).localStorage =
    undefined;
});

describe('setModels', () => {
  it('does not select an embedding-only model', async () => {
    const { useAppStore } = await import('./store');

    useAppStore.getState().setModels([model('nomic-embed-text')]);

    expect(useAppStore.getState().selectedModel).toBe('');
  });

  it('clears a missing selection when no chat fallback exists', async () => {
    const { useAppStore } = await import('./store');
    useAppStore.getState().setSelectedModel('deleted-chat-model');

    useAppStore.getState().setModels([model('nomic-embed-text')]);

    expect(useAppStore.getState().selectedModel).toBe('');
  });

  it('replaces an embedding selection with an available chat model', async () => {
    const { useAppStore } = await import('./store');
    useAppStore.getState().setSelectedModel('all-minilm:latest');

    useAppStore.getState().setModels([
      model('all-minilm:latest'),
      model('qwen3.5:4b'),
    ]);

    expect(useAppStore.getState().selectedModel).toBe('qwen3.5:4b');
  });
});

describe('active models', () => {
  const cloud = (id: string, provider: string): ModelInfo => ({ ...model(id), location: 'cloud', provider });

  it('offers the server’s own models until models are chosen', async () => {
    const { useAppStore } = await import('./store');

    useAppStore.getState().setModels([model('qwen3.5:4b'), cloud('claude-opus-5-5', 'anthropic')]);

    expect(useAppStore.getState().settings.activeModels).toBeNull();
    expect(useAppStore.getState().selectedModel).toBe('qwen3.5:4b');
  });

  it('moves the chat to an active model when its model is turned off', async () => {
    const { useAppStore } = await import('./store');
    const store = useAppStore.getState();
    store.setModels([model('qwen3.5:4b'), cloud('claude-opus-5-5', 'anthropic')]);
    store.setSelectedModel('qwen3.5:4b');

    store.updateSettings({ activeModels: ['claude-opus-5-5'] });

    expect(useAppStore.getState().selectedModel).toBe('claude-opus-5-5');
    expect(JSON.parse(localStorage.getItem('alp-settings')!).activeModels).toEqual(['claude-opus-5-5']);
  });

  it('keeps the chat’s model while it stays active', async () => {
    const { useAppStore } = await import('./store');
    const store = useAppStore.getState();
    store.setModels([model('qwen3.5:4b'), model('qwen3.5:9b')]);
    store.setSelectedModel('qwen3.5:9b');

    store.updateSettings({ activeModels: ['qwen3.5:4b', 'qwen3.5:9b'] });
    store.updateSettings({ temperature: 0.2 });

    expect(useAppStore.getState().selectedModel).toBe('qwen3.5:9b');
  });

  it('reads only a list of model ids from storage', async () => {
    localStorage.setItem('alp-settings', JSON.stringify({ activeModels: ['a', 7, '', 'a', 'b'] }));
    const { useAppStore } = await import('./store');
    expect(useAppStore.getState().settings.activeModels).toEqual(['a', 'b']);

    vi.resetModules();
    localStorage.setItem('alp-settings', JSON.stringify({ activeModels: 'a' }));
    const fresh = await import('./store');
    expect(fresh.useAppStore.getState().settings.activeModels).toBeNull();
  });
});

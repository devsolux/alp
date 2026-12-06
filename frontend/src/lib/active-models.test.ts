import { describe, expect, it } from 'vitest';
import type { ModelInfo } from '../types';
import {
  MODEL_PREVIEW_COUNT,
  activeModelIds,
  activeModelList,
  cloudModelNote,
  mergeAvailableModels,
  visibleModels,
  withModelsActive,
  withProviderStarted,
  type CloudCatalog,
} from './active-models';
import { translator } from './locale';

const local = (id: string, engine = 'ollama'): ModelInfo => ({
  id, object: 'model', created: 0, owned_by: 'alp', location: 'local', engine,
});

const catalog = (id: string, models: string[], key_configured = true): CloudCatalog => ({
  id, name: id, key_configured, source: 'live', models,
});

describe('available models', () => {
  it('adds the catalogs of keyed providers after the server’s own models', () => {
    const merged = mergeAvailableModels(
      [local('qwen3.5:4b'), { ...local('claude-opus-5-5', 'cloud'), location: 'cloud' }],
      [
        catalog('anthropic', ['claude-opus-5-5', 'claude-sonnet-5-5']),
        catalog('openai', ['gpt-6.2-sol'], false),
      ],
    );

    expect(merged.map((m) => [m.id, m.provider])).toEqual([
      ['qwen3.5:4b', undefined],
      ['claude-opus-5-5', undefined],
      ['claude-sonnet-5-5', 'anthropic'],
    ]);
    expect(merged[2].location).toBe('cloud');
  });
});

describe('active models', () => {
  const models = mergeAvailableModels(
    [local('qwen3.5:4b'), local('nomic-embed-text'), local('qwen/qwen3-4b', 'lmstudio')],
    [catalog('anthropic', ['claude-opus-5-5', 'claude-sonnet-5-5'])],
  );

  it('turns on the server’s own models until a choice is made', () => {
    expect([...activeModelIds(models, null)]).toEqual(['qwen3.5:4b', 'nomic-embed-text', 'qwen/qwen3-4b']);
    expect(activeModelList(models, null).map((m) => m.id)).toEqual(['qwen3.5:4b', 'qwen/qwen3-4b']);
  });

  it('offers only the chosen models that are available, in the server’s order', () => {
    expect(activeModelList(models, ['claude-sonnet-5-5', 'gone-model', 'qwen3.5:4b']).map((m) => m.id))
      .toEqual(['qwen3.5:4b', 'claude-sonnet-5-5']);
    expect(activeModelList(models, [])).toEqual([]);
  });

  it('keeps the server’s models on when the first choice is made', () => {
    expect(withModelsActive(models, null, ['claude-opus-5-5'], true))
      .toEqual(['qwen3.5:4b', 'nomic-embed-text', 'qwen/qwen3-4b', 'claude-opus-5-5']);
    expect(withModelsActive(models, null, ['qwen3.5:4b'], false))
      .toEqual(['nomic-embed-text', 'qwen/qwen3-4b']);
    expect(withModelsActive(models, ['a'], ['a', 'b'], false)).toEqual([]);
  });

  it('turns on a provider’s first model when its key is saved, once', () => {
    const anthropic = catalog('anthropic', ['claude-opus-5-5', 'claude-sonnet-5-5']);

    expect(withProviderStarted(models, null, anthropic))
      .toEqual(['qwen3.5:4b', 'nomic-embed-text', 'qwen/qwen3-4b', 'claude-opus-5-5']);
    expect(withProviderStarted(models, ['qwen3.5:4b'], anthropic)).toEqual(['qwen3.5:4b', 'claude-opus-5-5']);
    // One of its models is already on: the person's choice stands.
    expect(withProviderStarted(models, ['claude-sonnet-5-5'], anthropic)).toBeNull();
    // No key, no models, or no catalog yet: nothing to turn on.
    expect(withProviderStarted(models, [], catalog('anthropic', ['claude-opus-5-5'], false))).toBeNull();
    expect(withProviderStarted(models, [], catalog('openai', []))).toBeNull();
    expect(withProviderStarted(models, [], undefined)).toBeNull();
  });
});

describe('model lists', () => {
  const ids = Array.from({ length: 12 }, (_, i) => `model-${i}`);

  it('shows the active models and the first few others', () => {
    const shown = visibleModels(ids, '', 'en', new Set(['model-11']));
    expect(shown).toHaveLength(MODEL_PREVIEW_COUNT);
    expect(shown).toContain('model-11');
    expect(shown[0]).toBe('model-0');
  });

  it('shows every match for a search, and everything when expanded', () => {
    expect(visibleModels(ids, ' MODEL-1', 'en')).toEqual(['model-1', 'model-10', 'model-11']);
    expect(visibleModels(ids, '', 'en', new Set(), true)).toHaveLength(12);
  });

  it('names the aggregator under a routed model', () => {
    const t = translator('en');
    expect(cloudModelNote(t, 'OpenRouter', 'openrouter/qwen/qwen4-max')).toBe('qwen/qwen4-max via OpenRouter');
    expect(cloudModelNote(t, 'Anthropic', 'claude-opus-5-5')).toBe('Claude Opus 5.5 — most capable');
    expect(cloudModelNote(t, 'Anthropic', 'claude-x')).toBe('');
  });
});

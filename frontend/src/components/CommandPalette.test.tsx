import { describe, expect, it } from 'vitest';
import { LANGUAGES, translator, type Locale } from '@/lib/locale';
import { CLOUD_PROVIDER_OPTIONS, QWEN_OLLAMA_MODELS } from '@/lib/inference-sources';
import { CATALOGUE_MODELS } from './CommandPalette';
import { CLOUD_MODEL_NOTES, MODEL_PREVIEW_COUNT, cloudModelNote, visibleModels } from '@/lib/active-models';
import { formatDownloadSize } from '@/lib/format';

const locales = Object.keys(LANGUAGES) as Locale[];
const builtinCloudModels = new Set(CLOUD_PROVIDER_OPTIONS.flatMap((provider) => provider.models));

describe('model picker descriptions', () => {
  it('describes catalogue and cloud models in English', () => {
    const t = translator('en');
    const catalogue = (id: string) => CATALOGUE_MODELS.find((model) => model.id === id)?.desc(t);

    expect(catalogue('qwen3.5:4b')).toBe('Qwen 3.5 4B — recommended default');
    expect(catalogue('qwen3.5:0.8b')).toBe('Qwen 3.5 0.8B — fast, lightweight');
    expect(catalogue('qwen3.5:122b')).toBe('Qwen 3.5 122B — largest');
    expect(catalogue('qwen4:35b-a3b')).toBe('Qwen 4 35B');
    expect(cloudModelNote(t, 'Anthropic', 'claude-opus-5-5')).toBe('Claude Opus 5.5 — most capable');
    expect(cloudModelNote(t, 'OpenRouter', 'openrouter/auto')).toBe('Auto — best model for the task');
    expect(cloudModelNote(t, 'Atlas Cloud', 'atlascloud/deepseek-ai/deepseek-v4-pro')).toBe('deepseek-ai/deepseek-v4-pro via Atlas Cloud');
    // A model the provider listed live, with nothing more to say about it.
    expect(cloudModelNote(t, 'OpenAI', 'gpt-6.2-sol-2026-11-01')).toBe('');
  });

  it.each(locales)('keeps model and provider names untranslated in %s', (locale) => {
    const t = translator(locale);
    const note = cloudModelNote(t, 'OpenRouter', 'openrouter/anthropic/claude-sonnet-5.5');

    expect(note).toContain('anthropic/claude-sonnet-5.5');
    expect(note).toContain('OpenRouter');
    for (const model of CATALOGUE_MODELS) expect(model.desc(t).trim()).not.toBe('');
    for (const note of Object.values(CLOUD_MODEL_NOTES)) expect(note(t).trim()).not.toBe('');
  });
});

describe('download catalogue', () => {
  it('offers every Qwen model the desktop app picks from, with its size', () => {
    for (const qwen of QWEN_OLLAMA_MODELS) {
      expect(CATALOGUE_MODELS).toContainEqual(expect.objectContaining({ id: qwen.id, sizeGb: qwen.sizeGb }));
    }
  });

  it('names exact tags rather than a moving latest', () => {
    for (const model of CATALOGUE_MODELS) expect(model.id).not.toMatch(/:latest$/);
    expect(new Set(CATALOGUE_MODELS.map((model) => model.id)).size).toBe(CATALOGUE_MODELS.length);
  });
});

describe('cloud model suggestions', () => {
  // The palette describes only models ALP suggests, so it never offers a model a provider has retired.
  it('describes only models ALP suggests', () => {
    for (const id of Object.keys(CLOUD_MODEL_NOTES)) expect(builtinCloudModels.has(id), id).toBe(true);
  });

  it('shows the first few models, or every match for a search', () => {
    const models = Array.from({ length: 20 }, (_, i) => `model-${i}`);

    expect(visibleModels(models, '', 'en')).toEqual(models.slice(0, MODEL_PREVIEW_COUNT));
    expect(visibleModels(models, '  MODEL-1', 'en')).toEqual(['model-1', ...models.slice(10, 20)]);
    expect(visibleModels(models, 'none', 'en')).toEqual([]);
  });
});

describe('formatDownloadSize', () => {
  it.each([
    ['en', '2.7 GB'],
    ['de', '2,7 GB'],
    ['fr', '2,7 Go'],
    ['ru', '2,7 ГБ'],
  ] as const)('writes the size with the number format of %s', (locale, size) => {
    // Some languages put a no-break space between the number and the unit.
    expect(formatDownloadSize(2.7, locale, translator(locale)).replace(/\s/g, ' ')).toContain(size);
  });

  it('marks the size as approximate', () => {
    expect(formatDownloadSize(2.7, 'en', translator('en'))).toBe('~2.7 GB');
    expect(formatDownloadSize(17, 'en', translator('en'))).toBe('~17 GB');
  });
});

import { describe, expect, it } from 'vitest';
import { LANGUAGES, translator, type Locale } from '@/lib/locale';
import { CATALOGUE_MODELS, CLOUD_PROVIDERS, formatDownloadSize } from './CommandPalette';

const locales = Object.keys(LANGUAGES) as Locale[];
const cloudModels = CLOUD_PROVIDERS.flatMap((provider) => provider.models);

describe('model picker descriptions', () => {
  it('describes catalogue and cloud models in English as before', () => {
    const t = translator('en');
    const descriptionOf = (id: string) =>
      [...CATALOGUE_MODELS, ...cloudModels].find((model) => model.id === id)?.desc(t);

    expect(descriptionOf('qwen3.5:4b')).toBe('Qwen 3.5 4B — recommended default');
    expect(descriptionOf('qwen3.5:2b')).toBe('Qwen 3.5 2B');
    expect(descriptionOf('claude-opus-4-6')).toBe('Claude Opus 4.6 — most capable');
    expect(descriptionOf('openrouter/auto')).toBe('Auto — best model for the task');
    expect(descriptionOf('atlascloud/deepseek-ai/deepseek-v3.2')).toBe('DeepSeek V3.2 via Atlas Cloud');
  });

  it.each(locales)('keeps model and provider names untranslated in %s', (locale) => {
    const t = translator(locale);
    const claude = cloudModels.find((model) => model.id === 'openrouter/anthropic/claude-sonnet-4.5');

    expect(claude?.desc(t)).toContain('Claude Sonnet 4.5');
    expect(claude?.desc(t)).toContain('OpenRouter');
    for (const model of [...CATALOGUE_MODELS, ...cloudModels]) expect(model.desc(t).trim()).not.toBe('');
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

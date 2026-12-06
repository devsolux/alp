import { describe, expect, it } from 'vitest';
import type { EmbeddingModelOption, SpeechEngineInfo, VoiceOption } from '@/lib/api';
import { translator } from '@/lib/locale';
import {
  coverageText,
  dictationLanguages,
  embeddingModelDescription,
  embeddingModelLabel,
  engineLabel,
  formatMegabytes,
  groupVoices,
  previewSentence,
  voiceLabel,
} from './settings-labels';

const en = translator('en');
const engine = (extra: Partial<SpeechEngineInfo>): SpeechEngineInfo => ({
  id: 'kokoro',
  name: 'Kokoro',
  local: true,
  key_name: '',
  missing: '',
  ...extra,
});
const voice = (id: string, language: string, gender: VoiceOption['gender'] = ''): VoiceOption => ({
  id,
  name: id,
  language,
  gender,
});
const model = (extra: Partial<EmbeddingModelOption>): EmbeddingModelOption => ({
  name: 'bge-m3',
  installed: true,
  recommended: true,
  dimensions: 1024,
  multilingual: true,
  size: null,
  ...extra,
});

describe('speech engine labels', () => {
  it('says what an engine still needs before it says where it runs', () => {
    expect(engineLabel(en, engine({ missing: 'package' }))).toBe('Kokoro (not installed)');
    expect(engineLabel(en, engine({ name: 'Deepgram', local: false, missing: 'key' }))).toBe('Deepgram (needs API key)');
    expect(engineLabel(en, engine({}))).toBe('Kokoro (on this device)');
    expect(engineLabel(en, engine({ name: 'Cartesia', local: false }))).toBe('Cartesia (cloud)');
  });

  it('names the voice gender only when the provider states it', () => {
    expect(voiceLabel(en, voice('Heart', 'en-US', 'female'))).toBe('Heart, female');
    expect(voiceLabel(en, voice('Adam', 'en-US', 'male'))).toBe('Adam, male');
    expect(voiceLabel(en, voice('Nova', ''))).toBe('Nova');
  });
});

describe('voice groups', () => {
  it('groups voices by language in the order they first appear', () => {
    const groups = groupVoices([voice('a', 'en-US'), voice('b', 'fr-FR'), voice('c', 'en-US'), voice('d', '')], 'en');

    expect(groups.map((group) => [group.label, group.voices.map((v) => v.id)])).toEqual([
      ['American English', ['a', 'c']],
      ['French (France)', ['b']],
      ['', ['d']],
    ]);
  });

  it('names the languages in the interface language', () => {
    expect(groupVoices([voice('a', 'de')], 'fr')[0].label).toBe('allemand');
  });
});

describe('voice preview sentence', () => {
  it('speaks the voice’s language, then the interface language, then English', () => {
    expect(previewSentence('fr-FR', 'de')).toMatch(/^Bonjour/);
    expect(previewSentence('', 'de')).toMatch(/^Hallo/);
    expect(previewSentence('xx', 'xx')).toMatch(/^Hello/);
  });
});

describe('dictation languages', () => {
  it('sorts by name in the interface language and keeps an unlisted saved language', () => {
    const languages = dictationLanguages('en', 'fi');
    const labels = languages.map((language) => language.label);

    expect(labels).toEqual([...labels].sort((a, b) => a.localeCompare(b, 'en')));
    expect(languages).toContainEqual({ code: 'fi', label: 'Finnish' });
    expect(dictationLanguages('en', 'de').filter((language) => language.code === 'de')).toHaveLength(1);
  });
});

describe('sizes', () => {
  it('switches to gigabytes from 1,000 MB', () => {
    expect(formatMegabytes(485, 'en')).toBe('485 MB');
    expect(formatMegabytes(1600, 'en')).toBe('1.6 GB');
    expect(formatMegabytes(1600, 'de')).toMatch(/^1,6\sGB$/);
  });
});

describe('embedding model labels', () => {
  it('marks a model Ollama hasn’t downloaded, but only when Ollama could say', () => {
    expect(embeddingModelLabel(en, model({}), true)).toBe('bge-m3');
    expect(embeddingModelLabel(en, model({ installed: false }), true)).toBe('bge-m3 (not downloaded)');
    expect(embeddingModelLabel(en, model({ installed: false }), false)).toBe('bge-m3');
  });

  it('describes what ALP knows about the model', () => {
    expect(embeddingModelDescription(en, model({}))).toBe('1,024 dimensions. Understands many languages.');
    expect(embeddingModelDescription(en, model({ dimensions: 768, multilingual: false }))).toBe('768 dimensions. Best with English text.');
    expect(embeddingModelDescription(en, model({ dimensions: null }))).toBe('An embedding model downloaded in Ollama.');
    expect(embeddingModelDescription(en, undefined)).toBe('An embedding model downloaded in Ollama.');
  });

  it('says how much knowledge the model has embedded', () => {
    expect(coverageText(en, { total: 0, current: 0, stale: 0, missing: 0 })).toMatch(/^Nothing indexed yet/);
    expect(coverageText(en, { total: 1, current: 1, stale: 0, missing: 0 })).toBe('The only passage uses this model.');
    expect(coverageText(en, { total: 40, current: 40, stale: 0, missing: 0 })).toBe('All 40 passages use this model.');
    expect(coverageText(en, { total: 40, current: 10, stale: 25, missing: 5 })).toMatch(/^10 of 40 passages use this model\./);
  });
});

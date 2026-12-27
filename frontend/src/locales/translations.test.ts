import { describe, expect, it } from 'vitest';
import { LANGUAGES, localeDirection, localeTag, type Locale } from '@/lib/locale';
import shell from '@/locales/shell.json';
import { translations } from '@/locales/translations';

const LOCALES = Object.keys(LANGUAGES) as Locale[];
// The order of a row in the catalog.
const ROW = ['de', 'tr', 'es', 'fr', 'ar'] as const;

function lines(locale: (typeof ROW)[number]): [english: string, translation: string][] {
  const index = ROW.indexOf(locale);
  return Object.entries(translations).map(([english, row]) => [english, row[index]]);
}

describe('languages', () => {
  it('names every language in its own words, in the order of the picker', () => {
    expect(Object.entries(LANGUAGES)).toEqual([
      ['en', 'English'],
      ['de', 'Deutsch'],
      ['tr', 'Türkçe'],
      ['es', 'Español (España)'],
      ['fr', 'Français'],
      ['ar', 'العربية'],
    ]);
  });

  it('has one name for Automatic in every language', () => {
    expect(translations.Automatic).toEqual(['Automatisch', 'Otomatik', 'Automático', 'Automatique', 'تلقائي']);
  });
});

describe('form of address', () => {
  // German "Sie" at the start of a sentence can also mean "she", "it" or "they",
  // so only the forms that must be formal address are checked.
  it.each([
    ['de', /\b(Ihnen|Ihr|Ihre[mnrs]?)\b|\p{Lu}\p{Ll}+en Sie\b/u],
    ['tr', /(?<!\p{L})(siz|sizi|size|sizin|sizden)(?!\p{L})|(seçin|girin|açın|kapatın|deneyin|bekleyin|ekleyin|yazın)(?=[\s.,;:!?]|$)/iu],
    ['es', /(?<!\p{L})(usted|ustedes|vuestr[oa]s?|vos)(?!\p{L})/iu],
    ['fr', /(?<![\p{L}-])(tu|te|toi|ton|tes)(?![\p{L}-])|(?<!\p{L})t’/iu],
  ] as const)('is the same everywhere in %s', (locale, wrong) => {
    expect(lines(locale).filter(([, translation]) => wrong.test(translation))).toEqual([]);
  });
});

describe('Arabic', () => {
  it('uses Arabic punctuation after Arabic words', () => {
    expect(lines('ar').filter(([, translation]) => /\p{Script=Arabic} ?[,;?]/u.test(translation))).toEqual([]);
  });
});

describe('texts that come with the server', () => {
  // The interface translates the names and descriptions of ALP's own skills and templates.
  const files = import.meta.glob<string>(
    ['../../../src/alp/skills/data/*.toml', '../../../src/alp/{agents,teams}/templates/*.toml'],
    { query: '?raw', import: 'default', eager: true },
  );

  it('has a translation for the description of every built-in skill and template', () => {
    const missing = Object.entries(files)
      .map(([file, toml]) => ({ file, text: toml.match(/^description = "(.+)"$/m)?.[1] ?? '' }))
      .filter(({ text }) => !(text in translations));
    expect(Object.keys(files).length).toBeGreaterThanOrEqual(25);
    expect(missing).toEqual([]);
  });
});

describe('texts of the desktop shell', () => {
  it('covers the same languages as the interface, with their direction', () => {
    expect(Object.keys(shell)).toEqual(LOCALES);
    for (const locale of LOCALES) {
      expect(shell[locale]).toMatchObject({ lang: localeTag(locale), dir: localeDirection(locale) });
    }
  });

  it('names About as the dialog does', () => {
    expect(shell.en.about).toBe('About {1}');
    for (const locale of ROW) {
      expect(shell[locale].about, locale).toBe(translations['About {1}'][ROW.indexOf(locale)]);
    }
  });

  it('has every text in every language', () => {
    for (const locale of LOCALES) {
      for (const group of ['tray', 'menu', 'overlay'] as const) {
        expect(Object.keys(shell[locale][group]), `${locale} ${group}`).toEqual(Object.keys(shell.en[group]));
        for (const text of Object.values(shell[locale][group])) expect(text.trim(), `${locale} ${group}`).not.toBe('');
      }
    }
  });
});

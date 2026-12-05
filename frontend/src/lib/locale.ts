import { translations } from '@/locales/translations';

export const LANGUAGES = {
  en: 'English',
  tr: 'Türkçe',
  de: 'Deutsch',
  fr: 'Français',
  it: 'Italiano',
  nl: 'Nederlands',
  ru: 'Русский',
  ar: 'العربية',
} as const;

export type Locale = keyof typeof LANGUAGES;
export type LanguagePreference = 'system' | Locale;
export type Direction = 'ltr' | 'rtl';
export type TranslationValues = Readonly<Record<string, string | number>>;

export interface Translate {
  (english: string, values?: TranslationValues): string;
  /**
   * Translate a count phrase. `one` and `other` are the English sources with the count as
   * `{1}`. The active language's plural rules choose between them, so French uses `one` for
   * 0 and Russian for 21. Translations of `other` must read correctly for every other count.
   */
  plural(count: number, one: string, other: string): string;
}

function supportedLocale(value: unknown): Locale | undefined {
  if (typeof value !== 'string') return undefined;
  const language = value.trim().toLowerCase().split(/[-_]/, 1)[0];
  return Object.prototype.hasOwnProperty.call(LANGUAGES, language) ? language as Locale : undefined;
}

function deviceLanguages(): readonly string[] {
  if (typeof navigator === 'undefined') return [];
  return navigator.languages?.length ? navigator.languages : [navigator.language];
}

export function resolveLocale(preference: unknown, languages?: readonly string[]): Locale {
  if (preference !== 'system' && preference !== undefined) {
    return supportedLocale(preference) ?? 'en';
  }
  for (const language of languages ?? deviceLanguages()) {
    const locale = supportedLocale(language);
    if (locale) return locale;
  }
  return 'en';
}

export function localeDirection(locale: Locale): Direction {
  return locale === 'ar' ? 'rtl' : 'ltr';
}

export function applyDocumentLocale(root: Pick<HTMLElement, 'lang' | 'dir'>, locale: Locale): void {
  root.lang = locale;
  root.dir = localeDirection(locale);
}

const translationIndex = {
  tr: 0,
  de: 1,
  fr: 2,
  it: 3,
  nl: 4,
  ru: 5,
  ar: 6,
} as const satisfies Record<Exclude<Locale, 'en'>, number>;

export function translator(locale: Locale): Translate {
  const numbers = new Intl.NumberFormat(locale);
  const plurals = new Intl.PluralRules(locale);
  const t = (english: string, values?: TranslationValues): string => {
    const row = Object.prototype.hasOwnProperty.call(translations, english)
      ? translations[english]
      : undefined;
    const message = (locale === 'en' ? undefined : row?.[translationIndex[locale]]) ?? english;
    if (!values) return message;
    return message.replace(/\{(\w+)\}/g, (placeholder, key: string) => {
      if (!Object.prototype.hasOwnProperty.call(values, key)) return placeholder;
      const value = values[key];
      return typeof value === 'number' ? numbers.format(value) : value;
    });
  };
  return Object.assign(t, {
    plural: (count: number, one: string, other: string) =>
      t(plurals.select(count) === 'one' ? one : other, { 1: count }),
  });
}

/** Match custom tab and radio controls to their visual order. */
export function logicalArrowKey(key: string, direction: Direction): string {
  if (direction === 'rtl') {
    if (key === 'ArrowLeft') return 'ArrowRight';
    if (key === 'ArrowRight') return 'ArrowLeft';
  }
  return key;
}

/** Localize app-generated titles at display time without rewriting chat history. */
export function displayChatTitle(title: string, isEmpty: boolean, t: Translate): string {
  if (!title.trim()) return t('Untitled chat');
  if (isEmpty && title === 'New chat') return t(title);
  return title;
}

export function relativeTime(timestamp: number, locale: Locale, now = Date.now()): string {
  if (!Number.isFinite(timestamp)) return '—';
  const minutes = Math.trunc((timestamp - now) / 60_000);
  const formatter = new Intl.RelativeTimeFormat(locale, { numeric: 'auto', style: 'short' });
  if (Math.abs(minutes) < 60) return formatter.format(minutes, 'minute');
  const hours = Math.trunc(minutes / 60);
  if (Math.abs(hours) < 24) return formatter.format(hours, 'hour');
  return formatter.format(Math.trunc(hours / 24), 'day');
}

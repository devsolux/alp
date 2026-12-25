import { translations } from '@/locales/translations';

/** Every interface language with its own name, in the order of the language picker. */
export const LANGUAGES = {
  en: 'English',
  de: 'Deutsch',
  tr: 'Türkçe',
  es: 'Español (España)',
  fr: 'Français',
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
   * 0. Translations of `other` must read correctly for every other count, so Arabic, which
   * has six forms, names the noun first ("number of agents: 3").
   */
  plural(count: number, one: string, other: string): string;
}

function isLocale(value: unknown): value is Locale {
  return typeof value === 'string' && Object.prototype.hasOwnProperty.call(LANGUAGES, value);
}

/** The saved choice, or Automatic (`system`) when there is none or it is not valid. */
export function languagePreference(saved: unknown): LanguagePreference {
  return isLocale(saved) ? saved : 'system';
}

/** The interface language of a locale tag: `de-AT` and `DE_ch` are German. */
function supportedLocale(tag: unknown): Locale | undefined {
  if (typeof tag !== 'string') return undefined;
  try {
    const { language } = new Intl.Locale(tag.trim().replace(/_/g, '-'));
    return isLocale(language) ? language : undefined;
  } catch {
    return undefined; // not a locale tag
  }
}

// The operating system's list, which the desktop shell reads. WebKit shows a page
// only its first entry.
let systemLanguages: readonly string[] = [];

export function setSystemLanguages(languages: readonly string[]): void {
  systemLanguages = languages;
}

function deviceLanguages(): readonly string[] {
  if (systemLanguages.length > 0) return systemLanguages;
  if (typeof navigator === 'undefined') return [];
  return navigator.languages?.length ? navigator.languages : [navigator.language];
}

/**
 * The language the interface uses: the saved choice, else the first supported one of the
 * device's languages, else English. This is the only place that decides it.
 */
export function resolveLocale(preference: unknown, languages: readonly string[] = deviceLanguages()): Locale {
  const choice = languagePreference(preference);
  if (choice !== 'system') return choice;
  for (const language of languages) {
    const locale = supportedLocale(language);
    if (locale) return locale;
  }
  return 'en';
}

/** The tag for `lang` attributes and for formatting numbers, dates and times. */
export function localeTag(locale: Locale): string {
  return locale === 'es' ? 'es-ES' : locale;
}

export function localeDirection(locale: Locale): Direction {
  return locale === 'ar' ? 'rtl' : 'ltr';
}

export function applyDocumentLocale(root: Pick<HTMLElement, 'lang' | 'dir'>, locale: Locale): void {
  root.lang = localeTag(locale);
  root.dir = localeDirection(locale);
}

const translationIndex = {
  de: 0,
  tr: 1,
  es: 2,
  fr: 3,
  ar: 4,
} as const satisfies Record<Exclude<Locale, 'en'>, number>;

/** Whether the catalog holds this English message. */
export function isMessage(english: string): boolean {
  return Object.prototype.hasOwnProperty.call(translations, english);
}

/**
 * Keeps a name, path or address in its own direction inside an Arabic sentence. Without
 * the invisible isolate marks (FSI and PDI), its punctuation jumps to the other side.
 */
function isolate(value: string): string {
  return /^[\p{Script=Arabic}\s]*$/u.test(value) ? value : `\u2068${value}\u2069`;
}

/** Puts short details in one line, such as `ollama · qwen3:4b · 179ms`, each in its own direction. */
export function joinDetails(details: readonly string[], locale: Locale): string {
  return (localeDirection(locale) === 'rtl' ? details.map(isolate) : details).join(' · ');
}

export function translator(locale: Locale): Translate {
  const numbers = new Intl.NumberFormat(localeTag(locale));
  const plurals = new Intl.PluralRules(localeTag(locale));
  const rtl = localeDirection(locale) === 'rtl';
  const t = (english: string, values?: TranslationValues): string => {
    const row = isMessage(english) ? translations[english] : undefined;
    // A message without a translation is shown in English; the rest stays as it is.
    const message = (locale === 'en' ? undefined : row?.[translationIndex[locale]]) || english;
    if (!values) return message;
    return message.replace(/\{(\w+)\}/g, (placeholder, key: string) => {
      if (!Object.prototype.hasOwnProperty.call(values, key)) return placeholder;
      const value = values[key];
      if (typeof value === 'number') return numbers.format(value);
      return rtl ? isolate(value) : value;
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
  const formatter = new Intl.RelativeTimeFormat(localeTag(locale), { numeric: 'auto', style: 'short' });
  if (Math.abs(minutes) < 60) return formatter.format(minutes, 'minute');
  const hours = Math.trunc(minutes / 60);
  if (Math.abs(hours) < 24) return formatter.format(hours, 'hour');
  return formatter.format(Math.trunc(hours / 24), 'day');
}

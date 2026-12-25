import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { applyDocumentLocale, displayChatTitle, joinDetails, localeTag, logicalArrowKey, resolveLocale, translator } from '@/lib/locale';
import { shortcutKey } from '@/lib/platform';
import { translations } from '@/locales/translations';

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('app language', () => {
  it.each([
    ['system', 'de-AT', 'de'],
    ['system', 'tr-TR', 'tr'],
    ['system', 'ar-EG', 'ar'],
    ['system', 'fr-CA', 'fr'],
    ['system', 'es-MX', 'es'],
    ['system', 'es-419', 'es'],
    ['system', 'it-IT', 'en'],
    // Case, underscores, scripts and extensions don't matter, a broken tag is skipped.
    ['system', 'DE_ch', 'de'],
    ['system', 'ar-Arab-SA-u-nu-latn', 'ar'],
    ['system', 'tr_TR.UTF-8', 'en'],
    ['system', '', 'en'],
    ['en', 'ar-SA', 'en'],
    ['fr', 'tr-TR', 'fr'],
    // A saved value that is not one of the languages means Automatic.
    ['de-AT', 'tr-TR', 'tr'],
    ['nl', 'fr-FR', 'fr'],
    [null, 'ar-EG', 'ar'],
  ] as const)('resolves %s with device language %s to %s', (preference, device, expected) => {
    expect(resolveLocale(preference, [device])).toBe(expected);
  });

  it('uses the first supported language in the browser’s preference order', () => {
    vi.stubGlobal('navigator', { languages: ['ja-JP', 'fr-CH', 'de-DE'], language: 'ja-JP' });
    expect(resolveLocale('system')).toBe('fr');
    expect(resolveLocale(undefined)).toBe('fr');
    expect(resolveLocale('en')).toBe('en');
    expect(resolveLocale('system', ['ja-JP', 'en-GB', 'tr-TR'])).toBe('en');
    expect(resolveLocale('system', ['ja-JP', 'nl-NL'])).toBe('en');
  });

  it.each([[undefined], [[]]] as const)('reads the primary browser language when the preferred list is %j', (languages) => {
    vi.stubGlobal('navigator', { languages, language: 'es-ES' });
    expect(resolveLocale('system')).toBe('es');
  });

  it('falls back to English without access to device preferences', () => {
    vi.stubGlobal('navigator', undefined);
    expect(resolveLocale('system')).toBe('en');
  });

  it.each([
    ['de', 'Einstellungen', 'App-Sprache'],
    ['tr', 'Ayarlar', 'Uygulama dili'],
    ['fr', 'Paramètres', 'Langue de l’application'],
    ['es', 'Ajustes', 'Idioma de la aplicación'],
    ['ar', 'الإعدادات', 'لغة التطبيق'],
    ['en', 'Settings', 'App language'],
  ] as const)('renders Settings and its language control in %s', async (language, heading, label) => {
    vi.resetModules();
    vi.stubGlobal('localStorage', {
      getItem: (key: string) => key === 'alp-settings' ? JSON.stringify({ language }) : null,
    });
    const [{ LanguageProvider }, { SettingsPage }] = await Promise.all([
      import('@/lib/i18n'),
      import('@/pages/SettingsPage'),
    ]);
    const html = renderToStaticMarkup(<LanguageProvider><SettingsPage /></LanguageProvider>);
    expect(html.match(/<h1[^>]*>([^<]*)<\/h1>/)?.[1]).toBe(heading);
    expect(html.match(/<label for="settings-language"[^>]*>([^<]*)<\/label>/)?.[1]).toBe(label);
    expect(html.match(/<option [^>]*selected=""[^>]*>/)?.[0]).toContain(`value="${language}"`);
    const languagePicker = html.match(/<select id="settings-language"[^>]*>(.*?)<\/select>/)?.[1] ?? '';
    expect([...languagePicker.matchAll(/<option [^>]*value="([^"]+)"/g)].map(([, value]) => value))
      .toEqual(['system', 'en', 'de', 'tr', 'es', 'fr', 'ar']);
  });

  it('offers language changes during desktop startup and first-run setup', async () => {
    vi.resetModules();
    vi.stubGlobal('localStorage', { getItem: () => null });
    const [{ LanguageProvider }, { SetupScreen }, { InferenceSourceChooser }] = await Promise.all([
      import('@/lib/i18n'),
      import('@/components/SetupScreen'),
      import('@/components/InferenceSourceSetup'),
    ]);
    const screens = [<SetupScreen onReady={vi.fn()} />, <InferenceSourceChooser onChoose={vi.fn()} />];
    for (const screen of screens) {
      const html = renderToStaticMarkup(<LanguageProvider>{screen}</LanguageProvider>);
      const languageControl = html.match(/<label[^>]*>.*?App language.*?<select[^>]*>.*?<\/select><\/label>/)?.[0];
      expect(languageControl).toContain('<option value="system" selected="">Automatic</option>');
      expect(languageControl).toContain('<option value="ar" lang="ar" dir="rtl">العربية</option>');
    }
  });

  it('updates both document attributes and the meaning of horizontal arrows', () => {
    const root = { lang: '', dir: '' };
    applyDocumentLocale(root, 'ar');
    expect(root).toEqual({ lang: 'ar', dir: 'rtl' });
    expect(logicalArrowKey('ArrowRight', 'rtl')).toBe('ArrowLeft');
    expect(logicalArrowKey('ArrowLeft', 'rtl')).toBe('ArrowRight');
    expect(logicalArrowKey('ArrowDown', 'rtl')).toBe('ArrowDown');
    applyDocumentLocale(root, 'es');
    expect(root).toEqual({ lang: 'es-ES', dir: 'ltr' });
    applyDocumentLocale(root, 'tr');
    expect(root).toEqual({ lang: 'tr', dir: 'ltr' });
    expect(logicalArrowKey('ArrowRight', 'ltr')).toBe('ArrowRight');
  });

  it('keeps global shortcuts usable on non-Latin layouts and honors Latin key mappings', () => {
    expect(shortcutKey({ key: 'ن', code: 'KeyK' })).toBe('k');
    expect(shortcutKey({ key: 'л', code: 'KeyK' })).toBe('k');
    expect(shortcutKey({ key: 'ı', code: 'KeyI' })).toBe('i');
    expect(shortcutKey({ key: 'k', code: 'KeyV' })).toBe('k');
    expect(shortcutKey({ key: 'Escape', code: 'Escape' })).toBe('escape');
  });

  it.each([
    ['б', 'Comma', ','],
    ['ю', 'Period', '.'],
    ['و', 'Comma', ','],
    ['ز', 'Period', '.'],
    ['.', 'Slash', '.'],
    [',', 'Comma', ','],
  ] as const)('reads %s on the %s key as the %s shortcut', (key, code, expected) => {
    expect(shortcutKey({ key, code })).toBe(expected);
  });

  it.each([
    ['en', 0, '0 conversations'],
    ['en', 1, '1 conversation'],
    ['fr', 0, '0 conversation'],
    ['fr', 2, '2 conversations'],
    ['de', 1, '1 Unterhaltung'],
    ['de', 2, '2 Unterhaltungen'],
    ['tr', 1, '1 sohbet'],
    ['tr', 5, '5 sohbet'],
    ['es', 1, '1 conversación'],
    ['es', 1000000, '1000000 conversaciones'],
    ['ar', 1, '1 محادثة'],
    ['ar', 2, 'عدد المحادثات: 2'],
    ['ar', 3, 'عدد المحادثات: 3'],
  ] as const)('chooses the %s plural form for %i', (locale, count, expected) => {
    const formatted = new Intl.NumberFormat(localeTag(locale)).format(count);
    expect(translator(locale).plural(count, '{1} conversation', '{1} conversations'))
      .toBe(expected.replace(String(count), formatted));
  });

  it('has a translation for every literal message the interface passes to t()', () => {
    const sources = import.meta.glob<string>(['/src/**/*.{ts,tsx}', '!/src/**/*.test.{ts,tsx}', '!/src/locales/**'], {
      query: '?raw',
      import: 'default',
      eager: true,
    });
    const literal = String.raw`'((?:\\.|[^'\\])*)'`;
    const patterns = [
      new RegExp(String.raw`\bt\(\s*` + literal, 'g'),
      new RegExp(String.raw`\bt\([^'"\`()]+\?\s*` + literal + String.raw`\s*:\s*` + literal, 'g'),
      new RegExp(String.raw`\bt\.plural\([^,]+,\s*` + literal + String.raw`,\s*` + literal, 'g'),
      new RegExp(String.raw`<LocalizedText[^>]*?message=\{?\s*` + literal, 'g'),
    ];
    const missing: string[] = [];
    for (const [file, text] of Object.entries(sources)) {
      for (const pattern of patterns) {
        for (const match of text.matchAll(pattern)) {
          for (const raw of match.slice(1)) {
            const message = raw.replace(/\\(.)/g, '$1');
            if (!Object.prototype.hasOwnProperty.call(translations, message)) missing.push(`${file}: ${message}`);
          }
        }
      }
    }
    expect(Object.keys(sources).length).toBeGreaterThan(50);
    expect(missing).toEqual([]);
  });

  // errorText() translates these when the interface shows them.
  it('has a translation for every failure the API clients report', () => {
    const sources = import.meta.glob<string>(['/src/lib/{api,connectors-api,sse}.ts'], {
      query: '?raw',
      import: 'default',
      eager: true,
    });
    const messages = Object.values(sources).flatMap((text) =>
      // "Failed to fetch" is Chrome’s own text for a refused connection.
      [...text.matchAll(/['`](?!Failed to fetch')((?:Couldn’t|Could not|Failed to) [^'`$]*?)(?:: | \(HTTP )?(?:\$\{|['`])/g)]
        .map(([, message]) => message));
    const known = Object.keys(translations);
    const missing = messages.filter((message) =>
      !known.some((key) => key === message || key.startsWith(`${message} (HTTP {status})`)));
    expect(messages.length).toBeGreaterThan(80);
    expect(missing).toEqual([]);
  });

  it('falls back to the English source and formats numeric values in the active locale', () => {
    const t = translator('de');
    expect(t('Untranslated message {name}', { name: 'ALP' })).toBe('Untranslated message ALP');
    expect(t('toString')).toBe('toString');
    expect(t('{1} of {2} connected', { 1: 3, 2: 1234 })).toBe(`3 von ${Number(1234).toLocaleString('de')} verbunden`);
    expect(displayChatTitle('New chat', true, t)).toBe('Neuer Chat');
    expect(displayChatTitle('New chat', false, t)).toBe('New chat');
    expect(displayChatTitle('', false, t)).toBe(t('Untitled chat'));
    expect(displayChatTitle('  ', true, t)).toBe(t('Untitled chat'));
    expect(displayChatTitle('Untitled chat', false, t)).toBe('Untitled chat');
  });

  it('isolates inserted names and paths in Arabic sentences only', () => {
    const values = { 1: 'C:\\models (old).' };
    expect(translator('ar')('Chat with {1}', values)).toBe('محادثة مع \u2068C:\\models (old).\u2069');
    expect(translator('ar')('Chat with {1}', { 1: 'سارة' })).toBe('محادثة مع سارة');
    expect(translator('ar').plural(3, '{1} conversation', '{1} conversations')).not.toMatch(/[\u2068\u2069]/);
    expect(translator('de')('Chat with {1}', values)).toBe('Mit C:\\models (old). chatten');
    expect(joinDetails(['ollama', '179 ملي ث'], 'ar')).toBe('\u2068ollama\u2069 · \u2068179 ملي ث\u2069');
    expect(joinDetails(['ollama', '179ms'], 'en')).toBe('ollama · 179ms');
  });

  it('preserves all interpolation fields in every translation', () => {
    const fields = (text: string) => text.match(/\{\w+\}/g)?.sort() ?? [];
    for (const [source, row] of Object.entries(translations)) {
      expect(row, source).toHaveLength(5);
      for (const translation of row) {
        expect(translation.trim(), source).not.toBe('');
        expect(fields(translation), source).toEqual(fields(source));
      }
    }
  });
});

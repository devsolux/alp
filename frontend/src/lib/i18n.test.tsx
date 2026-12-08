import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { applyDocumentLocale, displayChatTitle, logicalArrowKey, resolveLocale, translator } from '@/lib/locale';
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
    ['system', 'it-CH', 'it'],
    ['system', 'nl-BE', 'nl'],
    ['system', 'ru-RU', 'ru'],
    ['system', 'es-MX', 'en'],
    ['en', 'ar-SA', 'en'],
    ['DE_ch', 'en-GB', 'de'],
    ['ja-JP', 'de-DE', 'en'],
    [null, 'ar-EG', 'en'],
  ] as const)('resolves %s with device language %s to %s', (preference, device, expected) => {
    expect(resolveLocale(preference, [device])).toBe(expected);
  });

  it('uses the first supported language in the browser’s preference order', () => {
    vi.stubGlobal('navigator', { languages: ['ja-JP', 'it-CH', 'de-DE'], language: 'ja-JP' });
    expect(resolveLocale('system')).toBe('it');
    expect(resolveLocale(undefined)).toBe('it');
    expect(resolveLocale('en')).toBe('en');
    expect(resolveLocale('system', ['ja-JP', 'en-GB', 'tr-TR'])).toBe('en');
    expect(resolveLocale('system', ['ja-JP', 'es-MX'])).toBe('en');
  });

  it.each([[undefined], [[]]] as const)('reads the primary browser language when the preferred list is %j', (languages) => {
    vi.stubGlobal('navigator', { languages, language: 'nl-BE' });
    expect(resolveLocale('system')).toBe('nl');
  });

  it('falls back to English without access to device preferences', () => {
    vi.stubGlobal('navigator', undefined);
    expect(resolveLocale('system')).toBe('en');
  });

  it.each([
    ['de', 'Einstellungen', 'App-Sprache'],
    ['tr', 'Ayarlar', 'Uygulama dili'],
    ['fr', 'Paramètres', 'Langue de l’application'],
    ['it', 'Impostazioni', 'Lingua dell’app'],
    ['nl', 'Instellingen', 'Taal van de app'],
    ['ru', 'Настройки', 'Язык приложения'],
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
      .toEqual(['system', 'en', 'tr', 'de', 'fr', 'it', 'nl', 'ru', 'ar']);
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
      expect(languageControl).toContain('<option value="system" selected="">Automatic (device language)</option>');
      expect(languageControl).toContain('<option value="ar" lang="ar">العربية</option>');
    }
  });

  it('updates both document attributes and the meaning of horizontal arrows', () => {
    const root = { lang: '', dir: '' };
    applyDocumentLocale(root, 'ar');
    expect(root).toEqual({ lang: 'ar', dir: 'rtl' });
    expect(logicalArrowKey('ArrowRight', 'rtl')).toBe('ArrowLeft');
    expect(logicalArrowKey('ArrowLeft', 'rtl')).toBe('ArrowRight');
    expect(logicalArrowKey('ArrowDown', 'rtl')).toBe('ArrowDown');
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
    ['ru', 1, '1 беседа'],
    ['ru', 21, '21 беседа'],
    ['ru', 3, 'Бесед: 3'],
    ['ru', 11, 'Бесед: 11'],
    ['ar', 1, '1 محادثة'],
    ['ar', 3, 'عدد المحادثات: 3'],
  ] as const)('chooses the %s plural form for %i', (locale, count, expected) => {
    const formatted = new Intl.NumberFormat(locale).format(count);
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

  it('preserves all interpolation fields in every translation', () => {
    const fields = (text: string) => text.match(/\{\w+\}/g)?.sort() ?? [];
    for (const [source, row] of Object.entries(translations)) {
      expect(row, source).toHaveLength(7);
      for (const translation of row) {
        expect(translation.trim(), source).not.toBe('');
        expect(fields(translation), source).toEqual(fields(source));
      }
    }
  });
});

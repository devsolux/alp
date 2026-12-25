import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { LanguagePreference, Locale } from '@/lib/locale';

// How the app picks its language: first start, restart, a change of the system
// language and a change in Settings, on the real store, catalog and Settings page.

vi.mock('sonner', () => ({ toast: { error: vi.fn(), success: vi.fn() } }));
// The tests render without a DOM, where React reads the server snapshot. Take the
// client's, so that Automatic shows the device language as it does in the app.
vi.mock('react', async (importOriginal) => ({
  ...(await importOriginal<typeof import('react')>()),
  useSyncExternalStore: (_subscribe: unknown, getSnapshot: () => unknown) => getSnapshot(),
}));

let saved: Map<string, string>;

beforeEach(() => {
  saved = new Map();
  vi.stubGlobal('localStorage', {
    getItem: (key: string) => saved.get(key) ?? null,
    setItem: (key: string, value: string) => { saved.set(key, value); },
    removeItem: (key: string) => { saved.delete(key); },
  });
});

afterEach(() => {
  vi.doUnmock('@/locales/translations');
  vi.doUnmock('@tauri-apps/api/core');
  vi.unstubAllGlobals();
  vi.resetModules();
});

function setDeviceLanguages(languages: readonly string[]): void {
  vi.stubGlobal('navigator', { languages, language: languages[0], platform: 'MacIntel', userAgent: '' });
}

const savedLanguage = () => JSON.parse(saved.get('alp-settings') ?? '{}').language as unknown;

/** Loads the app's modules again, which is what a restart does. */
async function start() {
  vi.resetModules();
  const [{ useAppStore }, i18n, locale, { SettingsPage }] = await Promise.all([
    import('@/lib/store'),
    import('@/lib/i18n'),
    import('@/lib/locale'),
    import('@/pages/SettingsPage'),
  ]);
  const current = (): Locale => locale.resolveLocale(useAppStore.getState().settings.language);
  return {
    i18n,
    current,
    choose: (language: LanguagePreference) => useAppStore.getState().updateSettings({ language }),
    preference: () => useAppStore.getState().settings.language,
    root: () => {
      const root = { lang: '', dir: '' };
      locale.applyDocumentLocale(root, current());
      return root;
    },
    settings: () => {
      const html = renderToStaticMarkup(<i18n.LanguageProvider><SettingsPage /></i18n.LanguageProvider>);
      return {
        html,
        heading: html.match(/<h1[^>]*>([^<]*)<\/h1>/)?.[1],
        selected: html.match(/<select id="settings-language".*?<option value="(\w+)"[^>]*selected=""/)?.[1],
        description: html.match(/<p id="settings-language-description"[^>]*>(.*?)<\/p>/)?.[1],
      };
    },
  };
}

describe('Automatic', () => {
  it.each([
    [['it-IT', 'de-AT', 'fr-FR'], 'de', 'ltr', 'Einstellungen', 'Zurzeit aktiv: <bdi lang="de">Deutsch</bdi>'],
    [['es-MX'], 'es-ES', 'ltr', 'Ajustes', 'Activo ahora: <bdi lang="es-ES">Español (España)</bdi>'],
    [['ar-EG'], 'ar', 'rtl', 'الإعدادات', 'اللغة النشطة الآن: <bdi lang="ar">العربية</bdi>'],
    [['it-IT', 'nl-NL'], 'en', 'ltr', 'Settings', 'Active now: <bdi lang="en">English</bdi>'],
    [[], 'en', 'ltr', 'Settings', 'Active now: <bdi lang="en">English</bdi>'],
  ])('starts with the device languages %j in %s', async (languages, lang, dir, heading, active) => {
    setDeviceLanguages(languages);
    const app = await start();

    expect(app.root()).toEqual({ lang, dir });
    expect(app.settings()).toMatchObject({ heading, selected: 'system' });
    expect(app.settings().description).toContain(active);
    expect(savedLanguage()).toBeUndefined();
  });

  it('replaces an invalid saved choice', async () => {
    saved.set('alp-settings', JSON.stringify({ language: 'klingon' }));
    setDeviceLanguages(['tr-TR']);

    expect((await start()).settings()).toMatchObject({ heading: 'Ayarlar', selected: 'system' });
  });

  it('follows a change of the system language', async () => {
    setDeviceLanguages(['de-DE']);
    const app = await start();
    expect(app.current()).toBe('de');

    setDeviceLanguages(['fr-FR']);
    expect(app.settings().heading).toBe('Paramètres');
    expect(app.preference()).toBe('system');
  });
});

describe('a chosen language', () => {
  it('keeps explicit English on a German device after a restart', async () => {
    setDeviceLanguages(['de-DE']);
    (await start()).choose('en');

    expect((await start()).settings()).toMatchObject({ heading: 'Settings', selected: 'en' });
  });

  it('stays French when the system changes to Turkish, until Automatic is chosen again', async () => {
    setDeviceLanguages(['en-US']);
    (await start()).choose('fr');

    setDeviceLanguages(['tr-TR']);
    const app = await start();
    expect(app.settings()).toMatchObject({ heading: 'Paramètres', selected: 'fr' });
    // The active language is only said for Automatic: here the menu shows it.
    expect(app.settings().description).not.toContain('<bdi');

    app.choose('system');
    expect(app.current()).toBe('tr');
    expect(savedLanguage()).toBe('system');

    expect((await start()).settings()).toMatchObject({ heading: 'Ayarlar', selected: 'system' });
  });
});

describe('a message without a translation', () => {
  it('is shown in English while the rest of the interface stays Arabic', async () => {
    vi.doMock('@/locales/translations', async (importOriginal) => {
      const { translations } = await importOriginal<typeof import('@/locales/translations')>();
      const row = [...translations['App language']];
      row[4] = '';
      return { translations: { ...translations, 'App language': row } };
    });
    saved.set('alp-settings', JSON.stringify({ language: 'ar' }));
    setDeviceLanguages(['en-US']);
    const app = await start();
    const { html, heading, selected } = app.settings();

    expect(html).toMatch(/<label for="settings-language"[^>]*>App language<\/label>/);
    expect(html).toMatch(/<label for="settings-text-size"[^>]*>[^A-Za-z<]+<\/label>/);
    expect(heading).toBe('الإعدادات');
    expect(app.root()).toEqual({ lang: 'ar', dir: 'rtl' });
    expect(selected).toBe('ar');
    expect(savedLanguage()).toBe('ar');
  });
});

describe('in the desktop app', () => {
  // WebKit tells a page only the first system language, so the shell sends the list.
  it('reads the system’s whole language list and reads it again later', async () => {
    let list: string[] = ['it-IT', 'ar-EG'];
    const invoke = vi.fn(async (command: string) => (command === 'system_languages' ? list : undefined));
    vi.doMock('@tauri-apps/api/core', () => ({ invoke }));
    vi.stubGlobal('window', { __TAURI_INTERNALS__: {} });
    setDeviceLanguages(['it-IT']);
    const app = await start();

    await app.i18n.loadSystemLanguages();
    expect(app.root()).toEqual({ lang: 'ar', dir: 'rtl' });

    list = ['es-AR'];
    await app.i18n.loadSystemLanguages();
    expect(app.current()).toBe('es');

    // Without a list, as on Windows, the window's own languages count.
    list = [];
    setDeviceLanguages(['tr-TR']);
    await app.i18n.loadSystemLanguages();
    expect(app.current()).toBe('tr');
  });
});

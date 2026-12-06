import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { Locale } from '@/lib/locale';

async function renderSettings(language: Locale) {
  vi.resetModules();
  vi.stubGlobal('localStorage', {
    getItem: (key: string) => key === 'alp-settings' ? JSON.stringify({ language }) : null,
    setItem: () => {},
  });
  const [{ LanguageProvider }, { SettingsPage }] = await Promise.all([
    import('@/lib/i18n'),
    import('./SettingsPage'),
  ]);
  return renderToStaticMarkup(<LanguageProvider><SettingsPage /></LanguageProvider>);
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('Settings in the interface language', () => {
  // Slider values use the language's number format (0,7 in German, not 0.7).
  it('shows slider values in the language’s number format', async () => {
    const output = (html: string, id: string) => html.match(new RegExp(`<output for="${id}"[^>]*>([^<]*)</output>`))?.[1];

    const english = await renderSettings('en');
    expect(output(english, 'settings-temperature')).toBe('0.7');
    expect(output(english, 'settings-max-tokens')).toBe('4,096');

    const german = await renderSettings('de');
    expect(output(german, 'settings-temperature')).toBe('0,7');
    expect(output(german, 'settings-max-tokens')).toBe('4.096');
  });

  // The theme description is translated.
  it('translates the theme description', async () => {
    const html = await renderSettings('de');
    expect(html).toContain(
      '<p id="settings-theme-description" class="mt-0.5 text-xs break-words text-fg-2">Wähle das Erscheinungsbild von ALP.',
    );
  });
});

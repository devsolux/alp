import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, describe, expect, it, vi } from 'vitest';

async function renderSettings({ desktop }: { desktop: boolean }) {
  vi.stubGlobal('localStorage', { getItem: () => null, setItem: () => {} });
  vi.stubGlobal('window', desktop ? { __TAURI_INTERNALS__: {} } : {});
  const { SettingsPage } = await import('./SettingsPage');
  return renderToStaticMarkup(<SettingsPage />);
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('Settings accessibility', () => {
  it('labels every input and select programmatically', async () => {
    const html = await renderSettings({ desktop: true });
    const fields = [...html.matchAll(/<(input|select)\b[^>]*>/g)].map((m) => m[0]);
    expect(fields.length).toBeGreaterThan(10);

    for (const field of fields) {
      if (/aria-label="[^"]+"/.test(field)) continue;
      const id = field.match(/\bid="([^"]+)"/)?.[1];
      expect(id, field).toBeDefined();
      expect(html, field).toContain(`<label for="${id}"`);
    }
  });

  it('keeps the global focus ring on its own controls', async () => {
    const html = await renderSettings({ desktop: true });
    // Button primitives draw a focus ring of their own; everything else must
    // not remove the outline.
    const elements = [...html.matchAll(/<[a-z]+\b[^>]*class="([^"]*)"[^>]*>/g)];
    const offenders = elements.filter(([tag, cls]) => /\boutline-none\b/.test(cls) && !/data-slot="button"/.test(tag));
    expect(offenders.map(([tag]) => tag)).toEqual([]);
  });

  it('makes the theme picker a radio group with one tab stop', async () => {
    const html = await renderSettings({ desktop: true });
    expect(html).toContain('role="radiogroup" aria-labelledby="settings-theme-label"');
    const radios = html.match(/<button [^>]*role="radio"[^>]*>/g) ?? [];
    expect(radios).toHaveLength(3);
    expect(radios.filter((r) => r.includes('aria-checked="true"'))).toHaveLength(1);
    expect(radios.filter((r) => r.includes('tabindex="0"'))).toHaveLength(1);
  });

  it('exposes toggles as labelled switches', async () => {
    const html = await renderSettings({ desktop: true });
    const switches = [...html.matchAll(/<button id="([^"]+)" type="button" role="switch" aria-checked="(true|false)"/g)];
    expect(switches.map(([, id]) => id)).toEqual([
      'settings-speech-input',
      'settings-voice-output',
      'settings-voice-autoplay',
      'settings-auto-update',
    ]);
    for (const [, id] of switches) {
      expect(html).toContain(`<label for="${id}"`);
    }
  });

  it('announces saves through a status region', async () => {
    const html = await renderSettings({ desktop: true });
    expect(html).toMatch(/<span role="status"[^>]*>/);
  });

  it('names the text size control and lists the current shortcuts', async () => {
    const html = await renderSettings({ desktop: true });
    expect(html).toContain('>Text size</label>');
    expect(html).not.toContain('Font size');
    for (const action of ['Choose a model', 'Show or hide the system panel', 'Open Settings', 'New chat', 'Stop generating']) {
      expect(html).toContain(`>${action}</dt>`);
    }
  });

  it('uses theme tokens instead of hard-coded colours', async () => {
    const html = await renderSettings({ desktop: true });
    expect(html).not.toMatch(/#[0-9a-fA-F]{3,8}\b/);
    expect(html).not.toMatch(/rgba?\(/);
    expect(html).not.toContain('bg-white');
    expect(html).not.toMatch(/style="[^"]*color/);
  });

  it('shows desktop-only settings only in the desktop app', async () => {
    const desktop = await renderSettings({ desktop: true });
    const browser = await renderSettings({ desktop: false });

    expect(desktop).toContain('id="settings-updates-heading"');
    expect(desktop).toContain('id="settings-source"');
    expect(browser).not.toContain('id="settings-updates-heading"');
    expect(browser).not.toContain('id="settings-source"');
    expect(browser).toContain('cloud keys come from the ALP server');
  });
});

describe('radio group keyboard navigation', () => {
  it('wraps with the arrow keys and jumps with Home and End', async () => {
    const { nextRadioIndex } = await import('./SettingsPage');
    expect(nextRadioIndex(0, 'ArrowRight', 3)).toBe(1);
    expect(nextRadioIndex(2, 'ArrowRight', 3)).toBe(0);
    expect(nextRadioIndex(0, 'ArrowLeft', 3)).toBe(2);
    expect(nextRadioIndex(1, 'ArrowUp', 3)).toBe(0);
    expect(nextRadioIndex(1, 'ArrowDown', 3)).toBe(2);
    expect(nextRadioIndex(1, 'Home', 3)).toBe(0);
    expect(nextRadioIndex(0, 'End', 3)).toBe(2);
    expect(nextRadioIndex(1, 'Enter', 3)).toBeNull();
  });
});

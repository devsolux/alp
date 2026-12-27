import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { CLOUD_PROVIDER_OPTIONS, LOCAL_SERVERS } from '@/lib/inference-sources';
import packageJson from '../../package.json';

async function renderSettings() {
  vi.stubGlobal('localStorage', { getItem: () => null, setItem: () => {} });
  vi.stubGlobal('window', { __TAURI_INTERNALS__: {} });
  const { SettingsPage } = await import('./SettingsPage');
  return renderToStaticMarkup(<SettingsPage />);
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('desktop model provider settings', () => {
  it('keeps each cloud key with its provider instead of a separate API Keys section', async () => {
    const html = await renderSettings();

    expect(html).toContain('id="settings-cloud-providers-heading"');
    expect(html).not.toContain('id="settings-api-keys-heading"');
    for (const provider of CLOUD_PROVIDER_OPTIONS) {
      expect(html).toContain(`id="settings-cloud-${provider.id}-toggle"`);
    }
    // The only key outside a provider is the web search tool's.
    expect(html).toContain('id="settings-tools-heading"');
    expect(html).toContain('id="settings-key-tavily"');
  });

  it('lists Ollama and every OpenAI-compatible server type at once', async () => {
    const html = await renderSettings();

    expect(html).toContain('id="settings-local-models-heading"');
    expect(html).toContain('id="settings-ollama-toggle"');
    for (const server of LOCAL_SERVERS) {
      expect(html).toContain(`id="settings-server-${server.id}-toggle"`);
    }
  });

  it('shows neither the version nor release notes in Settings', async () => {
    const html = await renderSettings();

    expect(html).not.toContain(packageJson.version);
    expect(html).not.toMatch(/What’s New|Changelog|settings-about-heading/);
  });
});

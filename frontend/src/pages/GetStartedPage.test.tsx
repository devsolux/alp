import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { afterEach, describe, expect, it, vi } from 'vitest';
import packageJson from '../../package.json';
import { GetStartedPage } from './GetStartedPage';

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('Get Started on a self-hosted server', () => {
  function render(platform = 'Linux x86_64') {
    vi.stubGlobal('window', { location: { hostname: 'localhost' } });
    vi.stubGlobal('navigator', { userAgent: `Mozilla/5.0 (${platform})`, platform });
    return renderToStaticMarkup(<GetStartedPage />);
  }

  // The badge keeps a space between the label and the version.
  it('shows the version as one phrase', () => {
    expect(render()).toContain(`>Version ${packageJson.version}</p>`);
  });

  it('introduces ALP once, at the top', () => {
    const html = render();

    expect(html.match(/<h1\b/g)).toHaveLength(1);
    expect(html.match(/Local-first AI agents\./g)).toHaveLength(1);
    expect(html.match(/>Version /g)).toHaveLength(1);
    expect(html).toContain('https://github.com/devsolux/alp/blob/main/CHANGELOG.md');
  });

  it.each([
    ['Linux x86_64', 'Linux'],
    ['MacIntel', 'macOS'],
    ['Win32', 'Windows'],
  ])('links %s to the release page, because the file names contain the version', (platform, system) => {
    const html = render(platform);

    expect(html).toMatch(
      new RegExp(`<a href="https://github.com/devsolux/alp/releases/latest"[^>]*>.*?Download for ${system}</a>`),
    );
    expect(html).not.toContain('latest/download');
  });
});

describe('Get Started in the desktop app', () => {
  function render() {
    vi.stubGlobal('window', { __TAURI_INTERNALS__: {}, location: { hostname: 'tauri.localhost' } });
    vi.stubGlobal('localStorage', { getItem: () => null, setItem: () => {} });
    return renderToStaticMarkup(<MemoryRouter><GetStartedPage /></MemoryRouter>);
  }

  it('checks the server instead of claiming every part is running', () => {
    const html = render();

    expect(html).not.toContain('All systems running');
    expect(html).not.toContain('Ollama inference engine');
    expect(html).toContain('Checking the server…');
    expect(html).toContain('Manage Models…');
  });

  it('shows the About header and shortcuts without a second tagline', () => {
    const html = render();

    expect(html.match(/<h1\b/g)).toHaveLength(1);
    expect(html).not.toContain('ALP Desktop');
    expect(html).not.toContain('Your local AI is ready.');
    expect(html).toContain('Keyboard Shortcuts');
  });
});

import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, describe, expect, it, vi } from 'vitest';
import packageJson from '../../package.json';
import { GetStartedPage } from './GetStartedPage';

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('Get Started on a self-hosted server', () => {
  function render() {
    vi.stubGlobal('window', { location: { hostname: 'localhost' } });
    vi.stubGlobal('navigator', { userAgent: 'Mozilla/5.0 (X11; Linux x86_64)', platform: 'Linux x86_64' });
    return renderToStaticMarkup(<GetStartedPage />);
  }

  // Regression: the badge read "Version1.0.0", with no space after the label.
  it('shows the version as one phrase', () => {
    expect(render()).toContain(`>Version ${packageJson.version}</span>`);
  });

  it('offers the detected platform first and links the others by name', () => {
    const html = render();

    expect(html).toContain('Download for Linux (DEB)');
    for (const label of ['macOS (Apple Silicon)', 'macOS (Intel)', 'Windows (64-bit)', 'Linux (RPM)']) {
      expect(html).toMatch(new RegExp(`<a href="[^"]+"[^>]*>${label.replace(/[()]/g, '\\$&')}</a>`));
    }
  });
});

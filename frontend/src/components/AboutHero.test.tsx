import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { AboutHero, CHANGELOG_URL, REPOSITORY_URL } from './AboutHero';
import packageJson from '../../package.json';

afterEach(() => vi.unstubAllGlobals());

describe('AboutHero', () => {
  it('shows the name, the release version and a short description', () => {
    const html = renderToStaticMarkup(<AboutHero />);

    // The page's toolbar carries the main heading.
    expect(html).toMatch(/<h2 [^>]*>ALP<\/h2>/);
    expect(html).not.toContain('<h1');
    expect(html).toContain(`>Version ${packageJson.version}</p>`);
    expect(html).toContain('Local-first AI agents.');
  });

  it('links to the repository and the changelog, outside the app', () => {
    const html = renderToStaticMarkup(<AboutHero version="1.0.0" />);
    const links = [...html.matchAll(/<a [^>]*>/g)].map((match) => match[0]);

    expect(links).toHaveLength(2);
    expect(links[0]).toContain(`href="${REPOSITORY_URL}"`);
    expect(links[1]).toContain(`href="${CHANGELOG_URL}"`);
    for (const link of links) {
      expect(link).toContain('target="_blank"');
      expect(link).toContain('rel="noopener noreferrer"');
    }
    expect(REPOSITORY_URL).toBe('https://github.com/devsolux/alp');
    expect(CHANGELOG_URL).toBe('https://github.com/devsolux/alp/blob/main/CHANGELOG.md');
  });

  it('shows the page’s next step below the links', () => {
    const html = renderToStaticMarkup(<AboutHero version="1.0.0"><p>next step</p></AboutHero>);

    expect(html.indexOf('next step')).toBeGreaterThan(html.lastIndexOf('</ul>'));
  });

  it('hides the decorative icons from assistive technology', () => {
    const html = renderToStaticMarkup(<AboutHero version="1.0.0" />);

    expect(html).toMatch(/<img [^>]*alt=""/);
    expect(html.match(/<svg [^>]*aria-hidden="true"/g)).toHaveLength(4);
    expect(html.match(/opens in your browser/g)).toHaveLength(2);
  });
});

describe('AboutHero in the desktop app', () => {
  it('opens About instead of the changelog on the web', () => {
    vi.stubGlobal('window', { __TAURI_INTERNALS__: {} });
    const html = renderToStaticMarkup(<AboutHero version="1.0.0" />);

    expect(html).toMatch(/<button type="button" aria-haspopup="dialog"[^>]*>.*What’s New<\/button>/);
    expect(html).toContain(`href="${REPOSITORY_URL}"`);
    expect(html).not.toContain(CHANGELOG_URL);
  });

  it('leaves the shell plugin no link to open a second time', () => {
    vi.stubGlobal('window', { __TAURI_INTERNALS__: {} });
    expect(renderToStaticMarkup(<AboutHero version="1.0.0" />)).not.toContain('target="_blank"');
  });
});

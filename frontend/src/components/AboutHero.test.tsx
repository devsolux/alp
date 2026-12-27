import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, describe, expect, it, vi } from 'vitest';

const shellOpen = vi.hoisted(() => vi.fn());
const toastError = vi.hoisted(() => vi.fn());

vi.mock('@tauri-apps/plugin-shell', () => ({ open: shellOpen }));
vi.mock('sonner', () => ({ toast: { error: toastError } }));

import { AboutHero, CHANGELOG_URL, openAboutLink, REPOSITORY_URL } from './AboutHero';
import packageJson from '../../package.json';

function click(href: string) {
  const preventDefault = vi.fn();
  openAboutLink({ preventDefault, currentTarget: { href } as HTMLAnchorElement });
  return preventDefault;
}

afterEach(() => {
  vi.unstubAllGlobals();
  shellOpen.mockReset();
  toastError.mockReset();
});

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
});

describe('openAboutLink', () => {
  it('leaves the click to the browser outside the desktop app', () => {
    const preventDefault = click(REPOSITORY_URL);

    expect(preventDefault).not.toHaveBeenCalled();
    expect(shellOpen).not.toHaveBeenCalled();
  });

  it('opens the system browser in the desktop app', async () => {
    vi.stubGlobal('window', { __TAURI_INTERNALS__: {} });

    const preventDefault = click(CHANGELOG_URL);
    await vi.waitFor(() => expect(shellOpen).toHaveBeenCalledWith(CHANGELOG_URL));
    expect(preventDefault).toHaveBeenCalledOnce();
    expect(toastError).not.toHaveBeenCalled();
  });

  it('says what to do when the system browser does not open', async () => {
    vi.stubGlobal('window', { __TAURI_INTERNALS__: {} });
    shellOpen.mockRejectedValueOnce('denied');

    click(REPOSITORY_URL);
    await vi.waitFor(() => expect(toastError).toHaveBeenCalledWith(
      'Couldn’t open the link in your browser. Copy the address and open it yourself.',
    ));
  });

  it('shows the shell’s own reason when it gives one', async () => {
    vi.stubGlobal('window', { __TAURI_INTERNALS__: {} });
    shellOpen.mockRejectedValueOnce(new Error('No browser is set up.'));

    click(REPOSITORY_URL);
    await vi.waitFor(() => expect(toastError).toHaveBeenCalledWith('No browser is set up.'));
  });
});

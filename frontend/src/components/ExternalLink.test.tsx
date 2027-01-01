import type { ReactElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, describe, expect, it, vi } from 'vitest';

const shellOpen = vi.hoisted(() => vi.fn());
const toastError = vi.hoisted(() => vi.fn());
vi.mock('@tauri-apps/plugin-shell', () => ({ open: shellOpen }));
vi.mock('sonner', () => ({ toast: { error: toastError } }));

import { useAppStore } from '@/lib/store';
import { ExternalLink } from './ExternalLink';

const desktop = () => vi.stubGlobal('window', { __TAURI_INTERNALS__: {} });

function click(href: string) {
  const link = ExternalLink({ href, children: 'link' }) as ReactElement<{
    onClick?: (event: { preventDefault: () => void }) => void;
  }>;
  const preventDefault = vi.fn();
  link.props.onClick?.({ preventDefault });
  return preventDefault;
}

afterEach(() => {
  vi.unstubAllGlobals();
  shellOpen.mockReset();
  toastError.mockReset();
});

describe('ExternalLink', () => {
  it('leaves a safe new tab to the browser outside the desktop app', () => {
    expect(renderToStaticMarkup(<ExternalLink href="https://example.com/" className="x">docs</ExternalLink>)).toBe(
      '<a class="x" href="https://example.com/" target="_blank" rel="noopener noreferrer">docs</a>',
    );
    expect(click('https://example.com/')).not.toHaveBeenCalled();
    expect(shellOpen).not.toHaveBeenCalled();
  });

  it('opens the system browser once in the desktop app', async () => {
    desktop();

    expect(click('https://example.com/page')).toHaveBeenCalledOnce();
    await vi.waitFor(() => expect(shellOpen).toHaveBeenCalledExactlyOnceWith('https://example.com/page'));
    expect(toastError).not.toHaveBeenCalled();
  });

  // tauri-plugin-shell opens every clicked `a[target=_blank]` itself, whatever the link's
  // own handler did: a second page, and the one page the handler had refused.
  it('gives the shell plugin no link to open, and keeps the page out of ALP’s window', () => {
    desktop();
    const html = renderToStaticMarkup(<ExternalLink href="https://example.com/">docs</ExternalLink>);

    expect(html).not.toContain('_blank');
    // Without a target, a middle click or the webview's own “Open Link” would load the page in ALP's window.
    expect(html).toMatch(/ target="[^"_]+"/);
  });

  it.each(['https://bank.example@evil.example/login', 'http://example.com/', 'javascript:alert(1)', '/v1/files/a.txt'])(
    'refuses %s in the desktop app and says so',
    async (href) => {
      desktop();

      expect(click(href)).toHaveBeenCalledOnce();
      await vi.waitFor(() => expect(toastError).toHaveBeenCalledWith('Only https links can be opened from the desktop app.'));
      expect(shellOpen).not.toHaveBeenCalled();
    },
  );

  it('says in the interface language what to do when the system browser does not open', async () => {
    desktop();
    shellOpen.mockRejectedValueOnce('denied').mockRejectedValueOnce(new Error('No browser is set up.'));
    useAppStore.setState((state) => ({ settings: { ...state.settings, language: 'de' } }));

    click('https://example.com/');
    await vi.waitFor(() => expect(toastError).toHaveBeenCalledWith(
      'Der Link konnte nicht im Browser geöffnet werden. Kopiere die Adresse und öffne sie selbst.',
    ));
    // The shell's own reason is kept.
    click('https://example.com/');
    await vi.waitFor(() => expect(toastError).toHaveBeenLastCalledWith('No browser is set up.'));
  });
});

describe('links out of the app', () => {
  const sources = import.meta.glob<string>(['../**/*.{ts,tsx}', '!../**/*.test.{ts,tsx}'], {
    query: '?raw', import: 'default', eager: true,
  });

  it('all go through ExternalLink, so none opens twice or skips its checks', () => {
    const own = Object.entries(sources)
      .filter(([, source]) => /<a\b[^>]*\btarget=/.test(source))
      .map(([file]) => file);

    expect(Object.keys(sources).length).toBeGreaterThan(50);
    expect(own).toEqual(['./ExternalLink.tsx']);
  });
});

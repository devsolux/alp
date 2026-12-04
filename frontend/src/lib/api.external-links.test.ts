import { afterEach, describe, expect, it, vi } from 'vitest';

const shellOpen = vi.hoisted(() => vi.fn());
vi.mock('@tauri-apps/plugin-shell', () => ({ open: shellOpen }));

import { externalWebUrl, openExternalUrl } from '@/lib/api';

afterEach(() => {
  vi.unstubAllGlobals();
  shellOpen.mockReset();
});

describe('externalWebUrl', () => {
  it.each([
    'javascript:alert(1)',
    'data:text/html,<script>alert(1)</script>',
    'file:///etc/passwd',
    '/v1/models',
    'https://bank.example@evil.example/login',
  ])('refuses %j', (href) => {
    expect(externalWebUrl(href, false)).toBeNull();
    expect(externalWebUrl(href, true)).toBeNull();
  });

  it('accepts http only outside the desktop app, whose shell opens https alone', () => {
    expect(externalWebUrl('http://example.com/a', false)).toBe('http://example.com/a');
    expect(externalWebUrl('http://example.com/a', true)).toBeNull();
    expect(externalWebUrl('https://example.com/a b', true)).toBe('https://example.com/a%20b');
  });
});

describe('openExternalUrl', () => {
  it('opens a new tab without an opener in the browser', async () => {
    const open = vi.fn();
    vi.stubGlobal('window', { open });

    await openExternalUrl('https://example.com/');

    expect(open).toHaveBeenCalledWith('https://example.com/', '_blank', 'noopener,noreferrer');
    expect(shellOpen).not.toHaveBeenCalled();
  });

  it('opens the system browser through the shell plugin in the desktop app', async () => {
    const open = vi.fn();
    vi.stubGlobal('window', { open, __TAURI_INTERNALS__: {} });

    await openExternalUrl('https://example.com/');

    expect(shellOpen).toHaveBeenCalledWith('https://example.com/');
    expect(open).not.toHaveBeenCalled();
  });

  it('rejects links it may not open', async () => {
    vi.stubGlobal('window', { open: vi.fn(), __TAURI_INTERNALS__: {} });

    await expect(openExternalUrl('javascript:alert(1)')).rejects.toThrow('Only https links');
    expect(shellOpen).not.toHaveBeenCalled();
  });
});

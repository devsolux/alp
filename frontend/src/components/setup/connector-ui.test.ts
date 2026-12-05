import { afterEach, describe, expect, it, vi } from 'vitest';

const api = vi.hoisted(() => ({
  isTauri: vi.fn(() => false),
  openExternalUrl: vi.fn(async (_href: string) => {}),
}));
vi.mock('@/lib/api', () => api);

const toastError = vi.hoisted(() => vi.fn());
vi.mock('sonner', () => ({ toast: { error: toastError } }));

import {
  connectorFieldLabel,
  openSetupLink,
  parseDataSourcesTab,
  shouldAutoCreateAgent,
  syncProgress,
  tabIndexForKey,
} from './connector-ui';

afterEach(() => {
  vi.clearAllMocks();
  api.isTauri.mockReturnValue(false);
});

describe('connectorFieldLabel', () => {
  it('derives a label from the field name when the placeholder is a sample value', () => {
    expect(connectorFieldLabel({ name: 'email', placeholder: 'you@gmail.com' })).toEqual({
      label: 'Email address',
      placeholder: 'you@gmail.com',
    });
    expect(connectorFieldLabel({ name: 'token', placeholder: 'xoxp-...' })).toEqual({
      label: 'Access token',
      placeholder: 'xoxp-...',
    });
    expect(connectorFieldLabel({ name: 'path', placeholder: '/Users/you/Documents/MyVault' }).label).toBe(
      'Folder path',
    );
  });

  it('uses a placeholder that reads as a label, keeping its parenthetical as the hint', () => {
    expect(connectorFieldLabel({ name: 'password', placeholder: 'App password (xxxx xxxx xxxx xxxx)' })).toEqual({
      label: 'App password',
      placeholder: 'xxxx xxxx xxxx xxxx',
    });
    expect(connectorFieldLabel({ name: 'port', placeholder: 'Port (optional; 993 or 143)' })).toEqual({
      label: 'Port',
      placeholder: 'optional; 993 or 143',
    });
    expect(connectorFieldLabel({ name: 'password', placeholder: 'Client Secret' })).toEqual({
      label: 'Client Secret',
    });
  });

  it('keeps a parenthetical in the middle of a label', () => {
    expect(connectorFieldLabel({ name: 'email', placeholder: 'Application (client) ID' }).label).toBe(
      'Application (client) ID',
    );
  });

  it('falls back to the capitalised field name', () => {
    expect(connectorFieldLabel({ name: 'api_key', placeholder: 'abc123' }).label).toBe('Api key');
  });
});

describe('syncProgress', () => {
  it('is null while the total is unknown', () => {
    expect(syncProgress(120, 0)).toBeNull();
  });

  it('clamps to the total and rounds the percentage', () => {
    expect(syncProgress(1, 3)).toEqual({ value: 1, max: 3, percent: 33 });
    expect(syncProgress(12, 10)).toEqual({ value: 10, max: 10, percent: 100 });
    expect(syncProgress(-4, 10)).toEqual({ value: 0, max: 10, percent: 0 });
  });
});

describe('tabIndexForKey', () => {
  it('moves with the arrow keys and wraps at the ends', () => {
    expect(tabIndexForKey('ArrowRight', 0, 3)).toBe(1);
    expect(tabIndexForKey('ArrowRight', 2, 3)).toBe(0);
    expect(tabIndexForKey('ArrowLeft', 0, 3)).toBe(2);
  });

  it('jumps with Home and End and ignores other keys', () => {
    expect(tabIndexForKey('Home', 2, 3)).toBe(0);
    expect(tabIndexForKey('End', 0, 3)).toBe(2);
    expect(tabIndexForKey('Enter', 1, 3)).toBeNull();
    expect(tabIndexForKey('ArrowRight', 0, 0)).toBeNull();
  });
});

describe('parseDataSourcesTab', () => {
  // ChatArea opens the Messaging tab with this event.
  it('accepts the tab ids the page knows', () => {
    expect(parseDataSourcesTab('messaging')).toBe('messaging');
    expect(parseDataSourcesTab('memory')).toBe('memory');
  });

  it('rejects anything else', () => {
    expect(parseDataSourcesTab('settings')).toBeNull();
    expect(parseDataSourcesTab(undefined)).toBeNull();
    expect(parseDataSourcesTab({ tab: 'messaging' })).toBeNull();
  });
});

describe('shouldAutoCreateAgent', () => {
  const base = { tab: 'messaging' as const, hasAgent: false, creating: false, failed: false };

  it('creates the default assistant on the Messaging tab when there is none', () => {
    expect(shouldAutoCreateAgent(base)).toBe(true);
  });

  // Regression: a failed create flipped `creating` back to false, which
  // re-ran the effect and retried in a tight loop against a down server.
  it('does not retry on its own after a failure', () => {
    expect(shouldAutoCreateAgent({ ...base, failed: true })).toBe(false);
  });

  it('does nothing on other tabs, while creating, or when an assistant exists', () => {
    expect(shouldAutoCreateAgent({ ...base, tab: 'sources' })).toBe(false);
    expect(shouldAutoCreateAgent({ ...base, creating: true })).toBe(false);
    expect(shouldAutoCreateAgent({ ...base, hasAgent: true })).toBe(false);
  });
});

describe('openSetupLink', () => {
  const link = (href: string) => ({
    preventDefault: vi.fn(),
    currentTarget: { href } as HTMLAnchorElement,
  });

  it('leaves the browser to open the new tab', () => {
    const event = link('https://sendblue.co/');
    openSetupLink(event);
    expect(event.preventDefault).not.toHaveBeenCalled();
    expect(api.openExternalUrl).not.toHaveBeenCalled();
  });

  it('hands the link to the system browser in the desktop app', () => {
    api.isTauri.mockReturnValue(true);
    const event = link('https://sendblue.co/');
    openSetupLink(event);
    expect(event.preventDefault).toHaveBeenCalled();
    expect(api.openExternalUrl).toHaveBeenCalledWith('https://sendblue.co/');
  });

  it('reports a link the desktop app refuses to open', async () => {
    api.isTauri.mockReturnValue(true);
    api.openExternalUrl.mockRejectedValueOnce(new Error('Only https links can be opened from the desktop app.'));
    openSetupLink(link('http://example.com/'));
    await vi.waitFor(() =>
      expect(toastError).toHaveBeenCalledWith('Only https links can be opened from the desktop app.'),
    );
  });
});

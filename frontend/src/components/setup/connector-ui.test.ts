import { afterEach, describe, expect, it, vi } from 'vitest';

const api = vi.hoisted(() => ({
  isTauri: vi.fn(() => false),
  openExternalUrl: vi.fn(async (_href: string) => {}),
}));
vi.mock('@/lib/api', () => api);

const toastError = vi.hoisted(() => vi.fn());
vi.mock('sonner', () => ({ toast: { error: toastError } }));

import {
  UPLOAD_CARD,
  connectorFieldLabel,
  connectorSections,
  connectsWithoutCredentials,
  connectRequestFromInputs,
  requiredFieldsFilled,
  openSetupLink,
  parseConnectorsPageTab,
  shouldAutoCreateAgent,
  syncProgress,
  tabIndexForKey,
  unifyGmail,
  type ConnectorCardData,
} from './connector-ui';
import { SOURCE_CATALOG } from '@/types/connectors';

afterEach(() => {
  vi.clearAllMocks();
  api.isTauri.mockReturnValue(false);
});

const IMAP_FIELDS = SOURCE_CATALOG.find((entry) => entry.connector_id === 'imap')!.inputFields!;

// Both pages share one form built on these helpers: the optional IMAP host and
// port stay optional, security is a choice rather than a text box, and all
// three settings are sent.
describe('connector form values', () => {
  it('lets the optional IMAP server settings stay empty', () => {
    expect(requiredFieldsFilled(IMAP_FIELDS, { email: 'me@example.com', password: 'app-pass' })).toBe(true);
    expect(requiredFieldsFilled(IMAP_FIELDS, { email: 'me@example.com', password: ' ' })).toBe(false);
  });

  it('omits empty IMAP settings so the server detects them, and keeps the default security', () => {
    expect(connectRequestFromInputs(IMAP_FIELDS, { email: 'me@example.com', password: 'app-pass', host: ' ', port: '' }))
      .toEqual({
        email: 'me@example.com',
        password: 'app-pass',
        security: 'tls',
        token: 'me@example.com:app-pass',
        code: 'me@example.com:app-pass',
      });
  });

  it('sends a chosen host, port and security', () => {
    expect(connectRequestFromInputs(IMAP_FIELDS, {
      email: 'me@example.com', password: 'app-pass', host: ' imap.example.com ', port: '143', security: 'starttls',
    })).toMatchObject({ host: 'imap.example.com', port: 143, security: 'starttls' });
  });

  it.each(['0', '65536', '99.5', 'abc'])('drops the invalid port %s instead of sending it', (port) => {
    const req = connectRequestFromInputs(IMAP_FIELDS, { email: 'a@b.c', password: 'p', port });
    expect(req).not.toHaveProperty('port');
    expect(req).not.toHaveProperty('config');
  });

  it('puts fields without a request property into config', () => {
    expect(connectRequestFromInputs([{ name: 'location', placeholder: 'City' }], { location: 'Boston,US' }))
      .toEqual({ config: { location: 'Boston,US' } });
  });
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

describe('parseConnectorsPageTab', () => {
  // ChatArea opens the Messaging tab with this event.
  it('accepts the tab ids the page knows', () => {
    expect(parseConnectorsPageTab('connectors')).toBe('connectors');
    expect(parseConnectorsPageTab('messaging')).toBe('messaging');
    expect(parseConnectorsPageTab('memory')).toBe('memory');
  });

  it('rejects anything else, the old tab id included', () => {
    expect(parseConnectorsPageTab('sources')).toBeNull();
    expect(parseConnectorsPageTab('settings')).toBeNull();
    expect(parseConnectorsPageTab(undefined)).toBeNull();
    expect(parseConnectorsPageTab({ tab: 'messaging' })).toBeNull();
  });
});

function card(connector_id: string, overrides: Partial<ConnectorCardData> = {}): ConnectorCardData {
  return { connector_id, display_name: connector_id, connected: false, chunks: 0, auth_type: 'oauth', syncs: true, ...overrides };
}

const ids = (cards: ConnectorCardData[]) => cards.map((c) => c.connector_id);

describe('unifyGmail', () => {
  it('shows the IMAP card when neither Gmail connector is connected', () => {
    expect(ids(unifyGmail([card('gmail'), card('gmail_imap'), card('slack')]))).toEqual(['gmail_imap', 'slack']);
  });

  it('shows whichever Gmail connector is connected', () => {
    expect(ids(unifyGmail([card('gmail', { connected: true }), card('gmail_imap')]))).toEqual(['gmail']);
    expect(ids(unifyGmail([card('gmail'), card('gmail_imap', { connected: true })]))).toEqual(['gmail_imap']);
  });

  it('keeps the one with more indexed chunks when both are connected', () => {
    expect(ids(unifyGmail([card('gmail', { connected: true, chunks: 2 }), card('gmail_imap', { connected: true, chunks: 9 })])))
      .toEqual(['gmail_imap']);
    expect(ids(unifyGmail([card('gmail', { connected: true, chunks: 9 }), card('gmail_imap', { connected: true, chunks: 2 })])))
      .toEqual(['gmail']);
  });
});

describe('connectorSections', () => {
  const list = [
    card('slack', { display_name: 'Slack' }),
    card('apple_notes', { auth_type: 'local', connected: true }),
    card('weather', { display_name: 'Weather', auth_type: 'token' }),
    card('gdocs', { connected: true, syncs: false }),
    card('imessage', { auth_type: 'local' }),
    card('gmail_imap'),
    card('gdrive', { connected: true }),
    card('apple_reminders', { auth_type: 'local' }),
    card('spotify', { display_name: 'Spotify' }),
  ];

  it('groups Google, Apple and External in that order', () => {
    const sections = connectorSections(list, UPLOAD_CARD);
    expect(sections.map((section) => [section.group, section.label])).toEqual([
      ['google', 'Google'],
      ['apple', 'Apple'],
      ['external', 'External'],
    ]);
  });

  it('lists connected cards first, then available ones, in catalog order', () => {
    const [google, apple] = connectorSections(list, UPLOAD_CARD);
    expect(ids(google.connected)).toEqual(['gdrive', 'gdocs']);
    expect(ids(google.available)).toEqual(['gmail_imap']);
    expect(ids(apple.connected)).toEqual(['apple_notes']);
    expect(ids(apple.available)).toEqual(['imessage', 'apple_reminders']);
  });

  it('counts what can be connected in each section', () => {
    const [google, apple, external] = connectorSections(list, UPLOAD_CARD);
    expect([google.connected.length, google.total]).toEqual([2, 3]);
    expect([apple.connected.length, apple.total]).toEqual([1, 3]);
    // The Upload / Paste card can't be connected, so it isn't counted.
    expect([external.connected.length, external.total]).toEqual([0, 3]);
  });

  it('lists the External cards in catalog order and ends with Upload / Paste', () => {
    const external = connectorSections(list, UPLOAD_CARD)[2];
    expect(ids(external.available)).toEqual(['slack', 'spotify', 'weather', 'upload']);
  });

  // A connector the catalog doesn't know is external, after the known ones
  // and by name.
  it('puts unknown connectors in External after the catalog ones, by name', () => {
    const external = connectorSections([
      card('zulip', { display_name: 'Zulip' }),
      card('weather', { display_name: 'Weather', auth_type: 'token' }),
      card('acme_crm', { display_name: 'Acme CRM' }),
      card('slack', { display_name: 'Slack' }),
    ], UPLOAD_CARD)[2];
    expect(ids(external.available)).toEqual(['slack', 'weather', 'acme_crm', 'zulip', 'upload']);
  });

  it('gives the Gmail OAuth connector the Gmail card’s place', () => {
    const [google] = connectorSections([card('gdrive'), card('gmail', { connected: true })], UPLOAD_CARD);
    expect(ids(google.connected)).toEqual(['gmail']);
    expect(ids(google.available)).toEqual(['gdrive']);
  });

  it('leaves a section empty when the server offers none of its connectors', () => {
    const [google, apple, external] = connectorSections([card('slack')], UPLOAD_CARD);
    expect([google.total, google.connected.length, google.available.length]).toEqual([0, 0, 0]);
    expect(apple.total).toBe(0);
    expect(ids(external.available)).toEqual(['slack', 'upload']);
  });

  it('lists the Upload / Paste card once, even if the server lists it', () => {
    const external = connectorSections([card('upload')], UPLOAD_CARD)[2];
    expect(ids(external.available)).toEqual(['upload']);
    expect(external.total).toBe(0);
  });
});

describe('shouldAutoCreateAgent', () => {
  const base = { tab: 'messaging' as const, hasAgent: false, creating: false, failed: false };

  it('creates the default assistant on the Messaging tab when there is none', () => {
    expect(shouldAutoCreateAgent(base)).toBe(true);
  });

  // A failed create must not re-run the effect, or it retries in a tight loop
  // against a down server.
  it('does not retry on its own after a failure', () => {
    expect(shouldAutoCreateAgent({ ...base, failed: true })).toBe(false);
  });

  it('does nothing on other tabs, while creating, or when an assistant exists', () => {
    expect(shouldAutoCreateAgent({ ...base, tab: 'connectors' })).toBe(false);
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

describe('connectsWithoutCredentials', () => {
  // A local connector is connected only after its Connect click.
  it.each(['apple_notes', 'apple_reminders', 'imessage', 'hackernews'])('offers a bare Connect for %s', (id) => {
    expect(connectsWithoutCredentials(id, 'local', SOURCE_CATALOG.find((meta) => meta.connector_id === id))).toBe(true);
  });

  it('sends the Weather card’s key as the token and its place as config', () => {
    const fields = SOURCE_CATALOG.find((meta) => meta.connector_id === 'weather')?.inputFields ?? [];
    expect(connectRequestFromInputs(fields, { token: 'owm-key', location: 'Boston,US' })).toEqual({
      token: 'owm-key',
      code: 'owm-key',
      config: { location: 'Boston,US' },
    });
  });

  it('leaves forms to connectors that ask for something', () => {
    expect(connectsWithoutCredentials('news_rss', 'local')).toBe(false);
    expect(connectsWithoutCredentials(UPLOAD_CARD.connector_id, UPLOAD_CARD.auth_type)).toBe(false);
    expect(connectsWithoutCredentials('slack', 'oauth')).toBe(false);
    expect(connectsWithoutCredentials('obsidian', 'filesystem')).toBe(false);
    expect(connectsWithoutCredentials('custom', 'local', { inputFields: [{ name: 'path' }] })).toBe(false);
  });
});

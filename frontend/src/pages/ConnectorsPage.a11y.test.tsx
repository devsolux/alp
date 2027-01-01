import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it, vi } from 'vitest';

const store = vi.hoisted(() => ({
  state: {
    cachedConnectors: null as null | Array<{
      connector_id: string;
      display_name: string;
      connected: boolean;
      chunks: number;
      auth_type: string;
      syncs: boolean;
    }>,
    setCachedConnectors: () => {},
  },
}));

vi.mock('../lib/store', () => ({
  useAppStore: (selector: (state: typeof store.state) => unknown) => selector(store.state),
}));

import { ConnectorToolsPanel, ConnectorsPage, SyncStatusDisplay, agentToolsLabel } from './ConnectorsPage';
import { translator } from '@/lib/locale';
import type { ConnectorTool, SyncStatus } from '../types/connectors';

const idle: SyncStatus = {
  state: 'idle',
  items_synced: 0,
  items_total: 0,
  last_sync: null,
  error: null,
};

function renderPage(connectors: NonNullable<typeof store.state.cachedConnectors> | null) {
  store.state.cachedConnectors = connectors;
  return renderToStaticMarkup(<ConnectorsPage />);
}

/** Every opening tag that carries the given attribute. */
function tagsWith(html: string, attribute: string): string[] {
  return html.match(new RegExp(`<[a-z]+[^>]*\\s${attribute}[^>]*>`, 'g')) ?? [];
}

/** The text a sighted reader sees, without markup. */
function textOf(html: string): string {
  return html.replace(/<[^>]+>/g, '');
}

/** The button with this accessible name (aria-label) and visible label. */
function buttonNamed(name: string, label: string): RegExp {
  return new RegExp(`<button(?=[^>]*\\saria-label="${name}")[^>]*>${label}</button>`);
}

describe('Connectors page', () => {
  it('exposes the sections as a keyboard tab list', () => {
    const html = renderPage([]);

    expect(html).toContain('role="tablist"');
    const tabs = tagsWith(html, 'role="tab"');
    expect(tabs).toHaveLength(3);
    // Roving focus: only the selected tab is in the Tab order.
    expect(tabs.filter((tab) => tab.includes('aria-selected="true"'))).toHaveLength(1);
    expect(tabs.filter((tab) => tab.includes('tabindex="0"'))).toHaveLength(1);
    expect(html).toMatch(/role="tabpanel"[^>]*aria-labelledby="connectors-tab-connectors"/);
  });

  it('announces the first load', () => {
    const html = renderPage(null);
    expect(html).toMatch(/role="status"[^>]*>Loading connectors…/);
  });

  it('names every Disconnect and Sync button after its connector', () => {
    const html = renderPage([
      { connector_id: 'gmail_imap', display_name: 'Gmail', connected: true, chunks: 0, auth_type: 'oauth', syncs: true },
    ]);

    // One translatable name per button, which starts with the visible label.
    expect(html).toMatch(buttonNamed('Disconnect Gmail', 'Disconnect'));
    expect(html).toMatch(buttonNamed('Sync Now for Gmail', 'Sync Now'));
  });

  it('makes each available connector a disclosure button', () => {
    const html = renderPage([
      { connector_id: 'slack', display_name: 'Slack', connected: false, chunks: 0, auth_type: 'token', syncs: true },
    ]);

    const disclosures = tagsWith(html, 'aria-expanded="false"');
    // Slack plus the Upload / Paste card that is always listed.
    expect(disclosures).toHaveLength(2);
    for (const tag of disclosures) expect(tag).toMatch(/^<button type="button"/);
  });

  it('keeps colours on tokens and leaves no focus outline removed without a ring', () => {
    const html = renderPage([
      { connector_id: 'gmail_imap', display_name: 'Gmail', connected: true, chunks: 3, auth_type: 'oauth', syncs: true },
      { connector_id: 'slack', display_name: 'Slack', connected: false, chunks: 0, auth_type: 'token', syncs: true },
      { connector_id: 'gdocs', display_name: 'Google Docs', connected: true, chunks: 0, auth_type: 'oauth', syncs: false },
    ]);

    expect(html).not.toMatch(/#[0-9a-f]{3,8}\b|rgba?\(|color:\s*white/i);
    for (const tag of tagsWith(html, 'class="[^"]*\\boutline-none\\b')) {
      expect(tag).toMatch(/focus-visible:ring/);
    }
  });
});

type Fixture = NonNullable<typeof store.state.cachedConnectors>[number];

function connector(connector_id: string, display_name: string, connected: boolean, syncs = true): Fixture {
  return { connector_id, display_name, connected, chunks: 0, auth_type: 'oauth', syncs };
}

/** The page's sections, in order, with their heading and count. */
function sectionsOf(html: string) {
  return [...html.matchAll(/<section([^>]*)>([\s\S]*?)<\/section>/g)].map(([, attributes, body]) => {
    const heading = body.match(/<h2 id="([^"]+)"[^>]*>([^<]*)<\/h2>/);
    const count = body.match(/<p id="([^"]+)"[^>]*>([^<]*)<\/p>/);
    return {
      attributes,
      body,
      headingId: heading?.[1],
      heading: heading?.[2],
      countId: count?.[1],
      count: count?.[2],
    };
  });
}

describe('Connectors tab sections', () => {
  it('groups the connectors into Google, Apple and External, each with its count', () => {
    const sections = sectionsOf(renderPage([
      connector('gmail_imap', 'Gmail', true),
      connector('gdrive', 'Google Drive', false),
      connector('apple_notes', 'Apple Notes', false),
      connector('slack', 'Slack', true),
      connector('notion', 'Notion', false),
      // A connector the catalog doesn't know lands in External.
      connector('acme_crm', 'Acme CRM', false),
    ]));

    expect(sections.map((section) => section.heading)).toEqual(['Google', 'Apple', 'External']);
    // Upload / Paste is always offered, but it is not a connector to count.
    expect(sections.map((section) => section.count)).toEqual([
      '1 of 2 connected',
      '0 of 1 connected',
      '1 of 3 connected',
    ]);
    for (const section of sections) {
      expect(section.attributes).toContain(`aria-labelledby="${section.headingId}"`);
      expect(section.attributes).toContain(`aria-describedby="${section.countId}"`);
    }
    expect(textOf(sections[2].body)).toContain('Acme CRM');
    expect(textOf(sections[2].body)).toContain('Upload / Paste');
  });

  // They showed "Not connected" in place of a description.
  it('describes the digest cards like every other card', () => {
    const [, , external] = sectionsOf(renderPage([
      connector('github_notifications', 'GitHub Notifications', false),
      connector('weather', 'Weather', false),
      connector('spotify', 'Spotify', false),
    ]));

    const text = textOf(external.body);
    expect(text).toContain('Notifications from your GitHub repositories');
    expect(text).toContain('Current conditions and the forecast for your location');
    expect(text).toContain('Your recently played tracks');
    expect(text).not.toContain('Not connected');
  });

  it('lists the connected cards before the available ones', () => {
    const [google] = sectionsOf(renderPage([
      connector('gdrive', 'Google Drive', false),
      connector('gmail_imap', 'Gmail', true),
    ]));

    expect(google.body).toMatch(/<h3[^>]*>Gmail<\/h3>/);
    expect(google.body.indexOf('>Gmail</h3>')).toBeLessThan(google.body.indexOf('>Google Drive</span>'));
  });

  it('says so when the server offers none of a group', () => {
    const sections = sectionsOf(renderPage([]));

    expect(textOf(sections[0].body)).toBe('GoogleThis ALP server offers no Google connectors.');
    expect(textOf(sections[1].body)).toBe('AppleThis ALP server offers no Apple connectors.');
    // External still offers Upload / Paste, and with no connector there is
    // nothing to count.
    expect(textOf(sections[2].body)).not.toContain('This ALP server offers no other connectors.');
    expect(sections.map((section) => section.count)).toEqual([undefined, undefined, undefined]);
    for (const section of sections) expect(section.attributes).not.toContain('aria-describedby');
  });

  it('shows a tools-only connector without sync controls', () => {
    const [google] = sectionsOf(renderPage([connector('gdocs', 'Google Docs', true, false)]));

    expect(textOf(google.body)).toContain('Agents can use its tools');
    expect(google.body).not.toContain('Sync Now');
    expect(google.body).not.toContain('Indexed');
    expect(google.body).toMatch(buttonNamed('Disconnect Google Docs', 'Disconnect'));
  });

  it('gives every connected card an Agent tools disclosure named after the connector', () => {
    const [google] = sectionsOf(renderPage([
      connector('gmail_imap', 'Gmail', true),
      connector('gdocs', 'Google Docs', true, false),
    ]));

    const names = [...google.body.matchAll(/<h3 id="([^"]+)"[^>]*>([^<]*)<\/h3>/g)];
    expect(names.map(([, , name]) => name)).toEqual(['Gmail', 'Google Docs']);
    for (const [, id] of names) {
      const disclosure = google.body.match(new RegExp(`<button[^>]*aria-describedby="${id}"[^>]*>`));
      expect(disclosure?.[0]).toContain('aria-expanded="false"');
      expect(disclosure?.[0]).not.toContain('aria-controls');
    }
    expect(textOf(google.body)).toContain('Agent tools');
  });
});

describe('Agent tools disclosure', () => {
  const tools: ConnectorTool[] = [
    { name: 'search_threads', description: 'Search your mail.', writes: false },
    { name: 'send_message', description: 'Send an email.', writes: true },
  ];

  function renderPanel(load: Parameters<typeof ConnectorToolsPanel>[0]['load'], open = true) {
    return renderToStaticMarkup(
      <ConnectorToolsPanel open={open} load={load} describedBy="gmail-name" onToggle={() => {}} onRetry={() => {}} />,
    );
  }

  it('shows the tool count only once it is known', () => {
    const en = translator('en');
    expect(agentToolsLabel({ state: 'idle' }, en)).toBe('Agent tools');
    expect(agentToolsLabel({ state: 'loading' }, en)).toBe('Agent tools');
    expect(agentToolsLabel({ state: 'error' }, en)).toBe('Agent tools');
    expect(agentToolsLabel({ state: 'ready', tools }, en)).toBe('Agent tools · 2');
    expect(agentToolsLabel({ state: 'ready', tools }, translator('de'))).toBe('Agenten-Werkzeuge · 2');
  });

  it('is a collapsed disclosure until it opens', () => {
    const html = renderPanel({ state: 'idle' }, false);
    const button = html.match(/<button[^>]*>/)![0];
    expect(button).toContain('type="button"');
    expect(button).toContain('aria-expanded="false"');
    expect(button).toContain('aria-describedby="gmail-name"');
    expect(button).not.toContain('aria-controls');
    expect(html).not.toContain('<ul');
  });

  it('announces the load', () => {
    const html = renderPanel({ state: 'loading' });
    expect(html).toMatch(/role="status"[^>]*>.*Loading tools…/);
  });

  it('reports a failed load with a way to try again', () => {
    const html = renderPanel({ state: 'error' });
    expect(html).toContain('role="alert"');
    expect(textOf(html)).toContain('Couldn’t load the tools. Check that the ALP server is running, then try again.');
    expect(html).toMatch(/<button[^>]*>Try Again<\/button>/);
  });

  it('says when the connector gives agents no tools', () => {
    expect(textOf(renderPanel({ state: 'ready', tools: [] }))).toContain('This connector gives agents no tools right now.');
  });

  it('lists each tool with whether it reads or changes data', () => {
    const html = renderPanel({ state: 'ready', tools });
    const region = html.match(/<div id="([^"]+)"/)![1];
    expect(html).toContain(`aria-controls="${region}"`);
    expect(html).toContain('aria-expanded="true"');

    const items = [...html.matchAll(/<li[^>]*>([\s\S]*?)<\/li>/g)].map(([, item]) => item);
    expect(items).toHaveLength(2);
    expect(items[0]).toContain('<code dir="ltr"');
    expect(textOf(items[0])).toBe('search_threadsReadsSearch your mail.');
    expect(textOf(items[1])).toBe('send_messageChanges dataSend an email.');
    expect(items[1]).toMatch(/text-caution[^>]*>Changes data/);
    expect(items[0]).toContain('dir="auto"');
  });
});

describe('SyncStatusDisplay progress', () => {
  it('is a determinate progress bar when the total is known', () => {
    const html = renderToStaticMarkup(
      <SyncStatusDisplay
        chunks={0}
        sync={{ ...idle, state: 'syncing', items_synced: 250, items_total: 1000 }}
        unitLabel="emails"
        connectorId="gmail_imap"
        sourceName="Gmail"
        onSyncTriggered={() => {}}
      />,
    );

    expect(html).toContain('role="progressbar"');
    expect(html).toContain('aria-label="Gmail sync progress"');
    expect(html).toContain('aria-valuenow="250"');
    expect(html).toContain('aria-valuemax="1000"');
  });

  it('shows only the count when the total is unknown', () => {
    const html = renderToStaticMarkup(
      <SyncStatusDisplay
        chunks={0}
        sync={{ ...idle, state: 'syncing', items_synced: 250 }}
        unitLabel="emails"
        connectorId="gmail_imap"
        onSyncTriggered={() => {}}
      />,
    );

    expect(html).not.toContain('role="progressbar"');
    expect(textOf(html)).toContain('Indexed 250 emails (building corpus) · Still indexing…');
  });

  // The label and the error are separated by a space.
  it('separates the sync error from its label and names the retry button', () => {
    const html = renderToStaticMarkup(
      <SyncStatusDisplay
        chunks={0}
        sync={{ ...idle, state: 'error', error: 'IMAP login failed' }}
        unitLabel="emails"
        connectorId="gmail_imap"
        sourceName="Gmail"
        onSyncTriggered={() => {}}
      />,
    );

    expect(textOf(html)).toContain('Sync failed: IMAP login failed');
    expect(html).toMatch(buttonNamed('Retry Sync for Gmail', 'Retry Sync'));
  });

  it('does not call a sync failed that could not read one part', () => {
    const html = renderToStaticMarkup(
      <SyncStatusDisplay
        chunks={12}
        sync={{ ...idle, error: '1 of 3 feeds could not be read' }}
        unitLabel="articles"
        connectorId="news_rss"
        onSyncTriggered={() => {}}
      />,
    );

    expect(textOf(html)).toContain('Last sync: 1 of 3 feeds could not be read');
    expect(textOf(html)).not.toContain('failed');
  });
});

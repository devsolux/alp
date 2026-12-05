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
    }>,
    setCachedConnectors: () => {},
  },
}));

vi.mock('../lib/store', () => ({
  useAppStore: (selector: (state: typeof store.state) => unknown) => selector(store.state),
}));

import { DataSourcesPage, SyncStatusDisplay } from './DataSourcesPage';
import type { SyncStatus } from '../types/connectors';

const idle: SyncStatus = {
  state: 'idle',
  items_synced: 0,
  items_total: 0,
  last_sync: null,
  error: null,
};

function renderPage(connectors: NonNullable<typeof store.state.cachedConnectors> | null) {
  store.state.cachedConnectors = connectors;
  return renderToStaticMarkup(<DataSourcesPage />);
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

describe('Data Sources page', () => {
  it('exposes the sections as a keyboard tab list', () => {
    const html = renderPage([]);

    expect(html).toContain('role="tablist"');
    const tabs = tagsWith(html, 'role="tab"');
    expect(tabs).toHaveLength(3);
    // Roving focus: only the selected tab is in the Tab order.
    expect(tabs.filter((tab) => tab.includes('aria-selected="true"'))).toHaveLength(1);
    expect(tabs.filter((tab) => tab.includes('tabindex="0"'))).toHaveLength(1);
    expect(html).toMatch(/role="tabpanel"[^>]*aria-labelledby="data-sources-tab-sources"/);
  });

  it('announces the first load', () => {
    const html = renderPage(null);
    expect(html).toMatch(/role="status"[^>]*>Loading sources…/);
  });

  it('names every Disconnect and Sync button after its source', () => {
    const html = renderPage([
      { connector_id: 'gmail_imap', display_name: 'Gmail', connected: true, chunks: 0, auth_type: 'oauth' },
    ]);

    // One translatable name per button, which starts with the visible label.
    expect(html).toMatch(buttonNamed('Disconnect Gmail', 'Disconnect'));
    expect(html).toMatch(buttonNamed('Sync Now for Gmail', 'Sync Now'));
    expect(html).toMatch(/<h2[^>]*>.*Connected · 1<\/h2>/);
  });

  it('makes each available source a disclosure button', () => {
    const html = renderPage([
      { connector_id: 'slack', display_name: 'Slack', connected: false, chunks: 0, auth_type: 'token' },
    ]);

    const disclosures = tagsWith(html, 'aria-expanded="false"');
    // Slack plus the Upload / Paste card that is always listed.
    expect(disclosures).toHaveLength(2);
    for (const tag of disclosures) expect(tag).toMatch(/^<button type="button"/);
  });

  it('keeps colours on tokens and leaves no focus outline removed without a ring', () => {
    const html = renderPage([
      { connector_id: 'gmail_imap', display_name: 'Gmail', connected: true, chunks: 3, auth_type: 'oauth' },
      { connector_id: 'slack', display_name: 'Slack', connected: false, chunks: 0, auth_type: 'token' },
    ]);

    expect(html).not.toMatch(/#[0-9a-f]{3,8}\b|rgba?\(|color:\s*white/i);
    for (const tag of tagsWith(html, 'class="[^"]*\\boutline-none\\b')) {
      expect(tag).toMatch(/focus-visible:ring/);
    }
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

  // Regression: the label and the error were joined without a space.
  it('separates the sync error from its label and names the retry button', () => {
    const html = renderToStaticMarkup(
      <SyncStatusDisplay
        chunks={0}
        sync={{ ...idle, error: 'IMAP login failed' }}
        unitLabel="emails"
        connectorId="gmail_imap"
        sourceName="Gmail"
        onSyncTriggered={() => {}}
      />,
    );

    expect(textOf(html)).toContain('Sync failed: IMAP login failed');
    expect(html).toMatch(buttonNamed('Retry Sync for Gmail', 'Retry Sync'));
  });
});

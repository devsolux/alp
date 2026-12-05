import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it, vi } from 'vitest';

vi.mock('../lib/store', () => ({ useAppStore: vi.fn() }));

import { SyncStatusDisplay, disconnectDescription } from './DataSourcesPage';
import type { SyncStatus } from '../types/connectors';

const baseStatus: SyncStatus = {
  state: 'idle',
  items_synced: 0,
  items_total: 0,
  last_sync: null,
  error: null,
};

function renderStatus(sync: SyncStatus, disabled = false): string {
  return renderToStaticMarkup(
    <SyncStatusDisplay
      chunks={0}
      sync={sync}
      unitLabel="items"
      connectorId="obsidian"
      disabled={disabled}
      onSyncTriggered={vi.fn()}
    />,
  );
}

describe('connector lifecycle status', () => {
  it('renders pending cleanup without a competing sync action', () => {
    const html = renderStatus({ ...baseStatus, state: 'stopping' });

    expect(html).toContain('Disconnect pending');
    expect(html).toContain('cleaned up before this source disconnects');
    expect(html).not.toContain('<button');
  });

  it('disables sync while another connector lifecycle action is active', () => {
    const html = renderStatus(baseStatus, true);

    expect(html).toContain('Sync Now');
    expect(html).toMatch(/<button[^>]*disabled/);
  });
});

describe('disconnect confirmation', () => {
  it('promises to delete what ALP indexed when no other connector shares it', () => {
    const text = disconnectDescription('slack', 'Slack', 'messages', ['slack', 'gmail_imap']);
    expect(text).toContain('ALP deletes the messages it indexed from Slack');
  });

  // Regression: Gmail OAuth and Gmail IMAP share the `gmail` source, and the
  // server keeps it while the other one is connected. The dialog said the
  // mail would be deleted.
  it.each([
    ['gmail_imap', 'an app password', 'Google OAuth'],
    ['gmail', 'Google OAuth', 'an app password'],
  ])('keeps the mail when %s is disconnected and the other Gmail connector is not', (id, removed, kept) => {
    const text = disconnectDescription(id, 'Gmail', 'emails', ['gmail', 'gmail_imap']);
    expect(text).toContain(`removes the saved Gmail connection that uses ${removed}`);
    expect(text).toContain(`Gmail stays connected with ${kept}, so the emails ALP indexed stay`);
    expect(text).not.toContain('deletes');
  });

  it('deletes the mail when only one Gmail connector is connected', () => {
    const text = disconnectDescription('gmail_imap', 'Gmail', 'emails', ['gmail_imap']);
    expect(text).toContain('ALP deletes the emails it indexed from Gmail');
  });
});

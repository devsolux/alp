import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it, vi } from 'vitest';

vi.mock('../lib/store', () => ({ useAppStore: vi.fn() }));

import { MemoryRouter } from 'react-router';
import { SyncStatusDisplay, connectErrorContent, disconnectDescription } from './ConnectorsPage';
import { ApiError } from '@/lib/api';
import { translator } from '@/lib/locale';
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
    expect(html).toContain('cleaned up before this connector disconnects');
    expect(html).not.toContain('<button');
  });

  it('disables sync while another connector lifecycle action is active', () => {
    const html = renderStatus(baseStatus, true);

    expect(html).toContain('Sync Now');
    expect(html).toMatch(/<button[^>]*disabled/);
  });
});

describe('a connection the server refused', () => {
  const shown = (id: string, err: unknown) =>
    renderToStaticMarkup(<MemoryRouter>{connectErrorContent(id, err, translator('en'))}</MemoryRouter>);

  it('says to sign in as the operator, with the link, when a folder needs it', () => {
    const detail = 'This action needs an operator session. Sign in as the operator in Settings.';
    const html = shown('obsidian', new ApiError(detail, { status: 401, code: 'operator_required' }));

    expect(html).toContain('Sign in as the operator to do this.');
    expect(html).toContain('href="/settings#settings-operator"');
    expect(html).not.toContain(detail);
  });

  it('says why nobody can sign in on a server without operator sessions', () => {
    const html = shown('whatsapp', new ApiError('Operator sessions are not available on this server.', {
      status: 403,
      code: 'operator_unavailable',
    }));

    expect(html).toContain('This server doesn’t offer operator sessions');
    expect(html).not.toContain('<a');
  });

  it('keeps the server’s reason for every other failure', () => {
    expect(shown('obsidian', new ApiError('Folder not found: /vault', { status: 400 }))).toBe('Folder not found: /vault');
    expect(shown('gmail_imap', new Error('LOGIN failed'))).toContain('Use a 16-character app password');
    expect(shown('obsidian', new Error(''))).toContain('Check the details you entered');
  });
});

describe('disconnect confirmation', () => {
  it('promises to delete what ALP indexed when no other connector shares it', () => {
    const text = disconnectDescription('slack', 'Slack', 'messages', ['slack', 'gmail_imap']);
    expect(text).toContain('ALP deletes the messages it indexed from Slack');
  });

  // Gmail OAuth and Gmail IMAP share the `gmail` source, and the server keeps
  // it while the other one is connected, so the dialog must not say the mail
  // will be deleted.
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

  // A tools-only connector indexed nothing, so the dialog must not promise
  // to delete indexed data.
  it('says a tools-only connector only loses its connection and tools', () => {
    const text = disconnectDescription('gdocs', 'Google Docs', 'items', ['gdocs'], translator('en'), { syncs: false });
    expect(text).toBe(
      'ALP deletes the saved Google Docs connection, and agents can no longer use its tools. Nothing changes in Google Docs itself.',
    );
    expect(text).not.toContain('indexed');
  });

  it('translates the tools-only text', () => {
    const t = translator('de');
    const text = disconnectDescription('gdocs', 'Google Docs', 'items', ['gdocs'], t, { syncs: false });
    expect(text).toContain('Google Docs');
    expect(text).not.toContain('agents can no longer');
  });

  // A local connector keeps no credential: disconnecting turns off its agent
  // tools and deletes ALP's copy, never the app's own data.
  it('says a local connector loses its agent tools and indexed copy, and the app keeps its data', () => {
    const text = disconnectDescription('apple_notes', 'Apple Notes', 'notes', ['apple_notes'], translator('en'), { local: true });
    expect(text).toBe(
      'ALP turns off the agent tools of Apple Notes and deletes the copy of the notes it indexed. The data in Apple Notes itself stays as it is. You can connect again later, but indexing starts over.',
    );
    const german = disconnectDescription('apple_notes', 'Apple Notes', 'notes', ['apple_notes'], translator('de'), { local: true });
    expect(german).toContain('Apple Notes');
    expect(german).toContain('Notizen');
    expect(german).not.toContain('turns off');
  });
});


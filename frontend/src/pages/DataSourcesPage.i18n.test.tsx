import type { ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, describe, expect, it, vi } from 'vitest';

const store = vi.hoisted(() => ({ state: { settings: { language: 'en' as string } } }));
vi.mock('../lib/store', () => ({
  useAppStore: (selector: (state: typeof store.state) => unknown) => selector(store.state),
}));

const desktop = vi.hoisted(() => ({
  isTauri: vi.fn(() => false),
  openExternalUrl: vi.fn(async (_href: string) => {}),
}));
vi.mock('@/lib/api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/api')>()),
  isTauri: desktop.isTauri,
  openExternalUrl: desktop.openExternalUrl,
}));

const toastError = vi.hoisted(() => vi.fn());
vi.mock('sonner', () => ({ toast: { error: toastError } }));

import { LanguageProvider } from '@/lib/i18n';
import { relativeTime, translator, type Locale, type Translate, type TranslationValues } from '@/lib/locale';
import type { ChannelBinding } from '@/lib/api';
import { connectorFieldLabel, openSetupLink } from '@/components/setup/connector-ui';
import {
  GenericConnectPanel,
  SendBlueSection,
  SyncStatusDisplay,
  UploadForm,
  connectStageText,
} from './DataSourcesPage';

afterEach(() => {
  vi.clearAllMocks();
  vi.useRealTimers();
  desktop.isTauri.mockReturnValue(false);
  store.state.settings.language = 'en';
});

function renderIn(locale: Locale, node: ReactNode): string {
  store.state.settings.language = locale;
  return renderToStaticMarkup(<LanguageProvider>{node}</LanguageProvider>);
}

/** The text a sighted reader sees, without markup. */
function textOf(html: string): string {
  return html.replace(/<[^>]+>/g, '');
}

/** A translator over a few made-up rows, to test how helpers use `t`
 *  independently of the shipped table. */
function stubTranslator(rows: Record<string, string>): Translate {
  const t = (english: string, values?: TranslationValues) =>
    (rows[english] ?? english).replace(/\{(\w+)\}/g, (field, key: string) =>
      values && key in values ? String(values[key]) : field);
  const plurals = new Intl.PluralRules('en');
  return Object.assign(t, {
    plural: (count: number, one: string, other: string) =>
      t(plurals.select(count) === 'one' ? one : other, { 1: count }),
  });
}

describe('Data Sources localization', () => {
  // Regression: the tab loop's variable was named `t`, which shadowed the
  // translator, so the tabs stayed in English.
  it('translates the upload tabs', () => {
    const html = renderIn('de', <UploadForm />);
    const tabs = [...html.matchAll(/<button[^>]*role="tab"[^>]*>([^<]*)<\/button>/g)].map(([, label]) => label);
    expect(tabs).toEqual(['Text einfügen', 'Dateien hochladen']);
  });

  // Regression: the panel passed translated placeholders to
  // connectorFieldLabel, which took the one-word German and Dutch
  // translations ("Client-ID", "Clientgeheim") for sample values and
  // labelled the fields "Email address" and "Password".
  it.each(['de', 'nl'] as const)('labels the OAuth client fields in %s', (locale) => {
    const t = translator(locale);
    const html = renderIn(
      locale,
      <GenericConnectPanel
        connectorId="spotify"
        displayName="Spotify"
        authType="oauth"
        loading={false}
        onConnect={() => {}}
        onOAuthStart={() => {}}
      />,
    );
    const labels = [...html.matchAll(/<label[^>]*>([^<]*)<\/label>/g)].map(([, label]) => label);
    expect(labels).toEqual([t('Client ID'), t('Client Secret')]);
    expect(labels).not.toContain(t('Email address'));
  });

  it('separates the sync time from its label', () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date('2026-06-01T12:00:00Z'));
    const lastSync = '2026-06-01T11:55:00Z';
    const html = renderIn(
      'en',
      <SyncStatusDisplay
        chunks={0}
        sync={{ state: 'idle', items_synced: 5, items_total: 0, last_sync: lastSync, error: null }}
        unitLabel="emails"
        connectorId="gmail_imap"
        onSyncTriggered={() => {}}
      />,
    );
    expect(textOf(html)).toContain(`Last synced ${relativeTime(Date.parse(lastSync), 'en')}`);
  });

  it('keeps the English connection stages and translates them', () => {
    const en = translator('en');
    const stages = ['connecting', 'signing-in', 'connected', 'authenticating', 'waiting', 'syncing'] as const;
    expect(stages.map((stage) => connectStageText(stage, en))).toEqual([
      'Connecting…',
      'Opening the sign-in page…',
      'Connected. Starting the first sync…',
      'Authenticating…',
      'Waiting for the connection…',
      'Syncing data…',
    ]);
    expect(connectStageText('', en)).toBe('');
    expect(connectStageText('connecting', translator('de'))).toBe('Verbindung wird hergestellt …');
  });

  // Regression: the counter read "Step1 of 3", with "of" in English.
  it('counts the SendBlue setup steps in one sentence', () => {
    const html = renderIn('de', <SendBlueSection agentId="agent" onDone={() => {}} onRemove={() => {}} />);
    expect(textOf(html)).toContain(translator('de')('Step {1} of {2}', { 1: 1, 2: 3 }));
  });

  it('keeps a space before the arrow of a setup link', () => {
    const html = renderIn('en', <SendBlueSection agentId="agent" onDone={() => {}} onRemove={() => {}} />);
    expect(html).toContain('1. Sign up at sendblue.co <span aria-hidden="true">→</span>');
  });

  it('names the active SendBlue number and its Disconnect button', () => {
    const binding: ChannelBinding = {
      id: 'binding',
      agent_id: 'agent',
      channel_type: 'sendblue',
      config: { phone_number: '+15551234567' },
      session_id: 'session',
      routing_mode: 'default',
    };
    const html = renderIn('en', <SendBlueSection agentId="agent" binding={binding} onDone={() => {}} onRemove={() => {}} />);
    expect(textOf(html)).toContain('Active — text +15551234567 to chat');
    expect(html).toMatch(/<button(?=[^>]*\saria-label="Disconnect iMessage \+ SMS")[^>]*>Disconnect<\/button>/);

    const noNumber = renderIn('en', <SendBlueSection agentId="agent" binding={{ ...binding, config: {} }} onDone={() => {}} onRemove={() => {}} />);
    expect(textOf(noNumber)).toContain('Active — text your number to chat');
  });
});

describe('connectorFieldLabel translation', () => {
  it('keeps the English label and hint', () => {
    expect(connectorFieldLabel({ name: 'email', placeholder: 'Client ID (e.g. 123456-abc.apps.googleusercontent.com)' })).toEqual({
      label: 'Client ID',
      placeholder: 'e.g. 123456-abc.apps.googleusercontent.com',
    });
  });

  // Regression: the "e.g." hint was passed to t() with its sample value, so
  // no row could match and "e.g." stayed English.
  it('translates an "e.g." hint around its sample value', () => {
    const t = stubTranslator({ 'Client ID': 'Client-ID', 'e.g. {1}': 'z. B. {1}' });
    expect(connectorFieldLabel({ name: 'email', placeholder: 'Client ID (e.g. 123456-abc.apps.googleusercontent.com)' }, t)).toEqual({
      label: 'Client-ID',
      placeholder: 'z. B. 123456-abc.apps.googleusercontent.com',
    });
  });

  it('decides between a label and a sample value on the English source', () => {
    const t = stubTranslator({ 'Client Secret': 'Clientgeheim' });
    expect(connectorFieldLabel({ name: 'password', placeholder: 'Client Secret' }, t)).toEqual({ label: 'Clientgeheim' });
  });

  it('splits a placeholder translated as a whole, keeping its localized example', () => {
    const t = stubTranslator({ 'City, country (for example: Boston,US)': 'Stadt, Land (zum Beispiel: Berlin,DE)' });
    expect(connectorFieldLabel({ name: 'location', placeholder: 'City, country (for example: Boston,US)' }, t)).toEqual({
      label: 'Stadt, Land',
      placeholder: 'zum Beispiel: Berlin,DE',
    });
  });
});

describe('setup links in the desktop app', () => {
  it('reports a link that did not open in the person’s language', async () => {
    desktop.isTauri.mockReturnValue(true);
    desktop.openExternalUrl.mockRejectedValueOnce(new Error(''));
    openSetupLink(
      { preventDefault: vi.fn(), currentTarget: { href: 'https://sendblue.co/' } as HTMLAnchorElement },
      translator('de'),
    );
    await vi.waitFor(() => expect(toastError).toHaveBeenCalledWith('Der Link konnte nicht geöffnet werden.'));
  });
});

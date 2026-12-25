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
import { SOURCE_CATALOG, type OAuthSetupInfo } from '@/types/connectors';
import {
  GenericConnectPanel,
  GmailOAuthSetup,
  OAuthSetupNotice,
  SendBlueSection,
  SetupStepList,
  SyncStatusDisplay,
  UploadForm,
  connectStageText,
} from './ConnectorsPage';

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

describe('Connectors localization', () => {
  // The upload tabs go through the translator (a loop variable named `t`
  // would shadow it and leave them in English).
  it('translates the upload tabs', () => {
    const html = renderIn('de', <UploadForm />);
    const tabs = [...html.matchAll(/<button[^>]*role="tab"[^>]*>([^<]*)<\/button>/g)].map(([, label]) => label);
    expect(tabs).toEqual(['Text einfügen', 'Dateien hochladen']);
  });

  // connectorFieldLabel gets the untranslated placeholders: the one-word
  // German and Spanish translations ("Client-ID", "ID de cliente") read as
  // sample values and would label the fields "Email address" and "Password".
  it.each(['de', 'es'] as const)('labels the OAuth client fields in %s', (locale) => {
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

  // A local connector is connected only after this click; Apple apps may
  // ask for access, and a web source such as Hacker News needs no account.
  it.each([
    ['apple_health', 'Apple Health', 'Apple Health reads data directly from this device. Grant access if prompted, then connect.'],
    ['hackernews', 'Hacker News', 'Hacker News needs no account. Click Connect to turn it on.'],
  ])('offers Connect for the local connector %s', (connectorId, name, hint) => {
    const html = renderIn(
      'en',
      <GenericConnectPanel
        connectorId={connectorId}
        displayName={name}
        authType="local"
        loading={false}
        onConnect={() => {}}
        onOAuthStart={() => {}}
      />,
    );
    expect(textOf(html)).toContain(hint);
    expect(html).toMatch(new RegExp(`<button[^>]*>Connect ${name}</button>`));
    expect(html).not.toContain('<input');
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

  // The step counter is one translated sentence ("Step {1} of {2}").
  it('counts the SendBlue setup steps in one sentence', () => {
    const html = renderIn('de', <SendBlueSection agentId="agent" onDone={() => {}} onRemove={() => {}} />);
    expect(textOf(html)).toContain(translator('de')('Step {1} of {2}', { 1: 1, 2: 3 }));
  });

  it('keeps a space before the arrow of a setup link', () => {
    const html = renderIn('en', <SendBlueSection agentId="agent" onDone={() => {}} onRemove={() => {}} />);
    expect(html).toContain('1. Sign up at sendblue.co <span aria-hidden="true" class="inline-block rtl:-scale-x-100">→</span>');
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

  // The "e.g." hint is translated around its sample value, so a single row
  // matches every sample.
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

describe('OAuth app setup', () => {
  const redirectUri = 'http://127.0.0.1:8000/v1/connectors/oauth/spotify/callback';
  const spotify: OAuthSetupInfo = {
    provider: 'spotify',
    setup_url: 'https://developer.spotify.com/dashboard',
    // The provider hint describes the CLI flow's callback server.
    setup_hint: 'Create an app, add redirect URI: http://127.0.0.1:8888/callback',
    redirect_uri: redirectUri,
    has_credentials: false,
  };

  // Regression: the card told people to register the CLI's callback, which
  // the server flow never sends, so Spotify rejected the sign-in.
  it('names the server’s redirect URI for Spotify, not the CLI callback', () => {
    const html = renderIn('en', <OAuthSetupNotice setup={spotify} />);
    expect(textOf(html)).toContain(`Create an app and add this redirect URI to it:${redirectUri}`);
    expect(html).toContain('aria-label="Copy Redirect URI"');
    expect(html).not.toContain('8888');
  });

  it('translates the Spotify setup text', () => {
    const t = translator('de');
    const html = renderIn('de', <OAuthSetupNotice setup={spotify} />);
    expect(textOf(html)).toContain(t('Create an app and add this redirect URI to it:'));
    expect(html).toContain(`aria-label="${t('Copy {1}', { 1: t('Redirect URI') })}"`);
  });

  it('keeps the provider’s own hint where it fits the server flow', () => {
    const strava: OAuthSetupInfo = {
      provider: 'strava',
      setup_url: 'https://www.strava.com/settings/api',
      setup_hint: 'Create an API Application (callback domain: localhost)',
      redirect_uri: 'http://127.0.0.1:8000/v1/connectors/oauth/strava/callback',
      has_credentials: false,
    };
    const text = textOf(renderIn('en', <OAuthSetupNotice setup={strava} />));
    expect(text).toContain('Create an API Application (callback domain: localhost)');
    expect(text).not.toContain('redirect URI');
  });
});

describe('catalog setup steps', () => {
  const outlookSteps = SOURCE_CATALOG.find((entry) => entry.connector_id === 'outlook')!.steps!;
  const callback = 'http://127.0.0.1:8000/v1/connectors/oauth/microsoft/callback';

  it('shows the server redirect URI under the step that asks for it', () => {
    const html = renderIn('en', <SetupStepList steps={outlookSteps} redirectUri={callback} />);
    const items = html.split('<li').slice(1);
    const withUri = items.filter((item) => item.includes(callback));
    expect(withUri).toHaveLength(1);
    expect(withUri[0]).toContain('add the redirect URI below');
    expect(withUri[0]).toContain('aria-label="Copy Redirect URI"');
    expect(withUri[0]).toContain('dir="ltr"');
  });

  it('shows no address until the server reports one', () => {
    const html = renderIn('en', <SetupStepList steps={outlookSteps} redirectUri={null} />);
    expect(html).not.toContain('/callback');
    expect(html).not.toContain('Copy Redirect URI');
  });

  // Regression: the card said only the 12-hour Android layout was read, while
  // the parser also reads iPhone, 24-hour and dotted-date exports.
  it('names the WhatsApp export layouts the parser reads, in every language', () => {
    const tips = SOURCE_CATALOG.find((entry) => entry.connector_id === 'whatsapp')!.troubleshooting!;
    const layouts = tips.find((tip) => tip.includes('Alice: Hi'))!;
    expect(layouts).toContain('[15/01/2024, 10:30:00] Alice: Hi');
    expect(layouts).toContain('15.01.24, 10:30 - Alice: Hi');
    expect(layouts).not.toContain('not indexed yet');
    for (const locale of ['de', 'tr', 'es', 'fr', 'ar'] as const) {
      const translated = translator(locale)(layouts);
      expect(translated).not.toBe(layouts);
      expect(translated).toContain('[15/01/2024, 10:30:00] Alice: Hi');
    }
  });

  it('translates the Outlook steps and keeps the address as is', () => {
    const html = renderIn('de', <SetupStepList steps={outlookSteps} redirectUri={callback} />);
    expect(html).toContain('Weiterleitungs-URI');
    expect(html).toContain('Accounts in any organizational directory and personal Microsoft accounts');
    expect(html).toContain(callback);
    expect(html).not.toContain('add the redirect URI below');
  });
});

// Google's MCP servers refuse tokens from an OAuth client that is not marked
// for AI agents, and the client must allow this server's redirect URI. The
// cards used to ask for a "Desktop app" client or show a sample callback.
// Every Google card, the Gmail disclosure included, shows the one Google
// callback the server reports.
describe('Google OAuth setup', () => {
  const googleSteps = SOURCE_CATALOG.find((entry) => entry.connector_id === 'google_tasks')!.steps!;
  const callback = 'http://127.0.0.1:8000/v1/connectors/oauth/google/callback';

  /** The redirect URI element, or undefined. */
  function codeOf(html: string): string | undefined {
    return html.match(/<code[^>]*>[^<]*<\/code>/)?.[0];
  }

  it('shows the server redirect URI under the OAuth client step, before its link', () => {
    const html = renderIn('en', <SetupStepList steps={googleSteps} redirectUri={callback} />);
    const items = html.split('<li').slice(1);
    expect(items).toHaveLength(4);
    const withUri = items.filter((item) => item.includes(callback));
    expect(withUri).toHaveLength(1);
    expect(withUri[0]).toContain('Use this client for an AI-powered agent');
    expect(withUri[0]).toContain('aria-label="Copy Redirect URI"');
    const code = codeOf(withUri[0]);
    expect(code).toContain('dir="ltr"');
    expect(code).toContain('break-all');
    expect(withUri[0].indexOf(callback)).toBeLessThan(
      withUri[0].indexOf('href="https://console.cloud.google.com/apis/credentials"'),
    );
  });

  it('translates the Google steps and keeps the console labels in English', () => {
    const t = translator('de');
    const html = renderIn('de', <SetupStepList steps={googleSteps} redirectUri={callback} />);
    for (const step of googleSteps) {
      expect(t(step.label)).not.toBe(step.label);
      expect(textOf(html)).toContain(t(step.label));
    }
    expect(html).toContain('„Use this client for an AI-powered agent“');
    expect(textOf(html)).toContain(t('Open API Library'));
    expect(html).toContain(callback);
  });

  it('shows the Google redirect URI in the Gmail OAuth disclosure', () => {
    const html = renderIn('en', <GmailOAuthSetup redirectUri={callback} loading={false} onConnect={() => {}} />);
    const text = textOf(html);
    expect(text).toContain('Enable the Gmail API and the Gmail MCP API');
    expect(text).toContain('Use this client for an AI-powered agent');
    expect(text).not.toContain('Desktop');
    expect(html).toContain('href="https://console.cloud.google.com/apis/credentials"');
    const code = codeOf(html);
    expect(code).toContain(`>${callback}</code>`);
    expect(code).toContain('dir="ltr"');
    expect(code).toContain('break-all');
    expect(html).toContain('aria-label="Copy Redirect URI"');
  });

  it('shows no Gmail address until the server reports one', () => {
    const html = renderIn('en', <GmailOAuthSetup redirectUri={null} loading={false} onConnect={() => {}} />);
    expect(html).not.toContain('<code');
    expect(html).not.toContain('Copy Redirect URI');
  });

  it('translates the Gmail OAuth hint around its link', () => {
    const t = translator('de');
    const html = renderIn('de', <GmailOAuthSetup redirectUri={callback} loading={false} onConnect={() => {}} />);
    const text = textOf(html);
    expect(text).toContain('Aktiviere die Gmail API und die Gmail MCP API');
    expect(text).toContain(t('Google Cloud Credentials'));
    expect(html).toContain(`aria-label="${t('Copy {1}', { 1: t('Redirect URI') })}"`);
  });
});

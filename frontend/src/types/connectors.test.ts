import { describe, expect, it } from 'vitest';

import { translations } from '@/locales/translations';
import { OAUTH_SERVER_FLOW_HINTS, SOURCE_CATALOG, connectorGroup, type ConnectorMeta } from './connectors';

function entry(id: string): ConnectorMeta {
  const meta = SOURCE_CATALOG.find((source) => source.connector_id === id);
  if (!meta) throw new Error(`No catalog entry for ${id}`);
  return meta;
}

/** A step that only lists identifiers, such as Slack's OAuth scopes. It
 *  reads the same in every language, so `t()` shows it as is. */
const IDENTIFIER_LIST = /^[\w:.]+(?: • [\w:.]+)*$/;

/** Every catalog text the Connectors page passes to `t()`. Display names
 *  are brand names and fall back to English. A placeholder without spaces is
 *  a sample value, which the page shows as is (see `connectorFieldLabel`). */
function translatedTexts(meta: ConnectorMeta): string[] {
  return [
    meta.description,
    ...(meta.unitLabel ? [meta.unitLabel] : []),
    ...(meta.steps ?? []).flatMap((step) => [
      ...(IDENTIFIER_LIST.test(step.label) ? [] : [step.label]),
      ...(step.urlLabel ? [step.urlLabel.replace(/\s*→\s*$/, '')] : []),
    ]),
    ...(meta.troubleshooting ?? []),
    ...(meta.inputFields ?? []).flatMap((field) => [
      ...(/\s/.test(field.placeholder.trim()) ? [field.placeholder.trim()] : []),
      ...(field.options ?? []).map((option) => option.label),
    ]),
  ];
}

describe('source catalog', () => {
  // Catalog strings reach t() through variables, so the literal-message
  // check in i18n.test.tsx cannot see them.
  it.each(SOURCE_CATALOG.map((source) => source.connector_id))(
    'has a translation row for every %s string',
    (id) => {
      const missing = translatedTexts(entry(id)).filter(
        (text) => !Object.prototype.hasOwnProperty.call(translations, text),
      );
      expect(missing).toEqual([]);
    },
  );

  it('has a translation row for every OAuth server-flow hint', () => {
    for (const hint of Object.values(OAUTH_SERVER_FLOW_HINTS)) {
      expect(hint && Object.prototype.hasOwnProperty.call(translations, hint), hint).toBe(true);
    }
  });

  // The backend reads WhatsApp chat exports from a folder
  // (src/alp/connectors/whatsapp.py); the card used to ask for a Meta Cloud
  // API phone number ID and access token, which nothing could use.
  it('asks for the folder of WhatsApp chat exports the backend reads', () => {
    const whatsapp = entry('whatsapp');
    expect(whatsapp.auth_type).toBe('filesystem');
    expect(whatsapp.inputFields?.map((field) => field.name)).toEqual(['path']);
    const text = JSON.stringify(whatsapp);
    expect(text).not.toMatch(/Meta|Phone Number ID|Access Token|facebook/i);
    expect(text).toContain('.txt');
  });

  // The backend signs in with Microsoft OAuth on the `common` endpoint and
  // reads mail through Graph (src/alp/connectors/outlook.py). The card used to
  // describe calendar access and a single-tenant app with no redirect URI.
  it('sets up the Microsoft app the Outlook OAuth backend signs in with', () => {
    const outlook = entry('outlook');
    expect(outlook.auth_type).toBe('oauth');
    expect(outlook.inputFields?.map((field) => field.name)).toEqual(['email', 'password']);
    expect(outlook.description).not.toMatch(/calendar/i);
    const steps = outlook.steps ?? [];
    const text = steps.map((step) => step.label).join(' ');
    expect(text).toContain('personal Microsoft accounts');
    expect(text).toContain('"Mail.ReadWrite"');
    expect(text).toContain('never to send it');
    expect(text).not.toContain('organizational directory only');
    expect(JSON.stringify(outlook)).not.toMatch(/app password/i);
    const redirectSteps = steps.filter((step) => step.redirectUri);
    expect(redirectSteps).toHaveLength(1);
    expect(redirectSteps[0].label).toContain('"Web"');
  });

  // The Outlook agent tools draft, flag and move mail, which needs the
  // delegated Mail.ReadWrite permission; the read-only one made them fail.
  it('asks for Mail.ReadWrite everywhere the Outlook card names a permission, in every language', () => {
    const outlook = entry('outlook');
    const bare = /Mail\.Read(?!Write)/;
    expect(JSON.stringify(outlook)).not.toMatch(bare);
    expect(outlook.troubleshooting?.join(' ')).toContain('"Mail.ReadWrite"');
    for (const text of translatedTexts(outlook)) {
      for (const translated of translations[text] ?? []) expect(translated, text).not.toMatch(bare);
    }
    for (const text of translatedTexts(outlook).filter((text) => text.includes('Mail.ReadWrite'))) {
      for (const translated of translations[text]) expect(translated, text).toContain('Mail.ReadWrite');
    }
  });

  it('asks for the Dropbox write scope only for agents that save files', () => {
    const step = (entry('dropbox').steps ?? []).find((s) => s.label.includes('"Permissions"'))!;
    expect(step.label).toContain('"files.metadata.read" and "files.content.read"');
    expect(step.label).toContain('"files.content.write" too only if agents may save files or create folders');
    expect(step.label.indexOf('files.content.write')).toBeLessThan(step.label.indexOf('"Submit"'));
    for (const translated of translations[step.label]) {
      for (const scope of ['files.metadata.read', 'files.content.read', 'files.content.write', 'Submit']) {
        expect(translated, scope).toContain(scope);
      }
    }
  });

  it('names the vault files the Obsidian backend reads and how to copy a path', () => {
    // Regression: the card promised "all .md files" (the backend also reads
    // .markdown and .txt and skips hidden folders) and named a Finder item
    // that only appears while Option is held.
    const text = (entry('obsidian').steps ?? []).map((step) => step.label).join(' ');
    for (const extension of ['.md', '.markdown', '.txt']) expect(text).toContain(extension);
    expect(text).toContain('hidden folders');
    expect(text).toContain('hold down Option');
  });

  it('lists every connector once', () => {
    const ids = SOURCE_CATALOG.map((source) => source.connector_id);
    expect(new Set(ids).size).toBe(ids.length);
  });

  it('lists Apple Calendar with the Full Disk Access steps of Apple Contacts', () => {
    const calendar = entry('apple_calendar');
    const contacts = entry('apple_contacts');
    expect(calendar.auth_type).toBe('local');
    expect(calendar.unitLabel).toBe('events');
    expect(calendar.inputFields).toBeUndefined();
    expect(calendar.steps?.slice(0, 3)).toEqual(contacts.steps);
    expect(calendar.steps?.[2]?.label).toContain('then click Connect.');
  });

  // Google's MCP servers need each product's MCP API and an OAuth client
  // marked for AI agents, and one sign-in connects every Google connector.
  // The cards used to disagree: Calendar and Contacts asked for a "Desktop
  // app" client, and Drive showed a made-up callback address instead of this
  // server's.
  describe('Google connectors', () => {
    const GOOGLE_IDS = ['gdrive', 'gcalendar', 'gcontacts', 'google_tasks', 'gchat', 'gdocs', 'gsheets', 'gslides'];

    it.each(GOOGLE_IDS)('sets up %s with the shared Google OAuth steps', (id) => {
      const meta = entry(id);
      const drive = entry('gdrive');
      expect(meta.auth_type).toBe('oauth');
      expect(meta.steps).toBe(drive.steps);
      expect(meta.troubleshooting).toBe(drive.troubleshooting);
      expect(meta.inputFields).toEqual([
        { name: 'email', placeholder: 'Client ID (e.g. 123456-abc.apps.googleusercontent.com)', type: 'text' },
        { name: 'password', placeholder: 'Client Secret', type: 'password' },
      ]);
    });

    it('asks for a web client marked for AI agents that allows this server’s redirect URI', () => {
      const steps = entry('gdrive').steps ?? [];
      const text = steps.map((step) => step.label).join(' ');
      for (const api of [
        'Gmail API', 'Gmail MCP API', 'Google Drive API', 'Drive MCP API',
        'Google Calendar API', 'Calendar MCP API', 'Google Docs API', 'Docs MCP API',
        'Google Sheets API', 'Sheets MCP API', 'Google Slides API', 'Slides MCP API',
        'Google Chat API', 'Chat MCP API', 'Tasks MCP API', 'People API',
      ]) {
        expect(text).toContain(api);
      }
      expect(text).not.toContain('Desktop app');
      expect(text).not.toMatch(/localhost|127\.0\.0\.1|\/oauth\/callback/);
      const redirectSteps = steps.filter((step) => step.redirectUri);
      expect(redirectSteps).toHaveLength(1);
      expect(redirectSteps[0].label).toContain('"Web application"');
      expect(redirectSteps[0].label).toContain('"Use this client for an AI-powered agent"');
      expect(redirectSteps[0].url).toBe('https://console.cloud.google.com/apis/credentials');
      expect(steps[steps.length - 1]?.label).toContain(
        'One sign-in connects Gmail, Google Drive, Google Calendar, Google Contacts, Google Tasks, Google Chat, Google Docs, Google Sheets and Google Slides.',
      );
    });

    it('explains the HTTP 401 and 403 sync errors of the MCP servers', () => {
      const tips = entry('gdrive').troubleshooting ?? [];
      expect(tips.find((tip) => tip.includes('HTTP 401'))).toContain('Use this client for an AI-powered agent');
      expect(tips.find((tip) => tip.includes('HTTP 403'))).toContain('MCP API');
    });

    // Google doesn't let some existing OAuth clients change the AI-agent
    // setting, so the tip offers a new client as the way out.
    it('offers a new Web application client when the AI-agent setting can’t change', () => {
      const tip = (entry('gdrive').troubleshooting ?? []).find((text) => text.includes('HTTP 401'))!;
      expect(tip).toContain('If Google won’t let you change it, create a new Web application client with it selected');
      expect(tip.indexOf('create a new Web application client')).toBeLessThan(tip.indexOf('Then disconnect and connect again.'));
      for (const translated of translations[tip]) {
        expect(translated).toContain('Use this client for an AI-powered agent');
        expect(translated).toContain('Web application');
      }
    });

    // An update that adds Google permissions needs a new sign-in.
    it('tells people to reconnect Google after an update adds permissions', () => {
      const tip = (entry('gdrive').troubleshooting ?? []).find((text) => text.includes('ALP update'));
      expect(tip).toContain('Disconnect your Google connectors, then connect again');
    });

    it('describes Google Chat, Docs, Sheets and Slides', () => {
      expect(entry('gchat')).toMatchObject({
        display_name: 'Google Chat',
        description: 'Search and read your Chat spaces, group chats and direct messages',
        unitLabel: 'messages',
      });
      expect(entry('gdocs')).toMatchObject({ display_name: 'Google Docs', description: 'Let agents read and edit your Docs' });
      expect(entry('gsheets')).toMatchObject({ display_name: 'Google Sheets', description: 'Let agents read and update your spreadsheets' });
      expect(entry('gslides')).toMatchObject({ display_name: 'Google Slides', description: 'Let agents read and edit your presentations' });
    });

    it('lists Google Tasks next to Google Contacts', () => {
      const tasks = entry('google_tasks');
      expect(tasks.display_name).toBe('Google Tasks');
      expect(tasks.description).toBe('Tasks and to-dos');
      expect(tasks.unitLabel).toBe('tasks');
      const ids = SOURCE_CATALOG.map((source) => source.connector_id);
      expect(ids.indexOf('google_tasks')).toBe(ids.indexOf('gcontacts') + 1);
    });

    it('names the file types Google Drive indexes', () => {
      expect(entry('gdrive').description).toBe('Docs, Sheets, Slides, PDFs and Office files');
      expect(entry('gdrive').unitLabel).toBe('files');
    });
  });

  describe('groups', () => {
    it.each([
      ['gmail_imap', 'google'], ['gmail', 'google'], ['gdrive', 'google'], ['gcalendar', 'google'],
      ['gcontacts', 'google'], ['google_tasks', 'google'], ['gchat', 'google'], ['gdocs', 'google'],
      ['gsheets', 'google'], ['gslides', 'google'],
      ['apple_notes', 'apple'], ['apple_calendar', 'apple'], ['apple_contacts', 'apple'], ['imessage', 'apple'],
      ['apple_music', 'apple'], ['apple_health', 'apple'], ['apple_reminders', 'apple'], ['apple_mail', 'apple'],
      ['icloud_drive', 'apple'],
      ['upload', 'external'], ['imap', 'external'], ['outlook', 'external'], ['slack', 'external'],
      ['notion', 'external'], ['whatsapp', 'external'],
      ['github_notifications', 'external'], ['hackernews', 'external'], ['news_rss', 'external'],
      ['oura', 'external'], ['spotify', 'external'], ['strava', 'external'], ['weather', 'external'],
    ])('puts %s in %s', (id, group) => {
      expect(connectorGroup(id)).toBe(group);
    });

    it('puts a connector the catalog doesn’t know in External', () => {
      expect(connectorGroup('unknown_connector')).toBe('external');
    });
  });

  // These cards had no catalog entry, so they showed "Not connected" where
  // every other card describes what it reads.
  describe('digest connectors', () => {
    const digestIds = ['github_notifications', 'hackernews', 'news_rss', 'oura', 'spotify', 'strava', 'weather'];

    it.each(digestIds)('describes %s on its card', (id) => {
      const meta = entry(id);
      expect(meta.group).toBe('external');
      expect(meta.description).not.toBe('Not connected');
      expect(meta.description.length).toBeGreaterThan(0);
    });

    it('asks GitHub for a classic token with the notifications scope', () => {
      const github = entry('github_notifications');
      expect(github.auth_type).toBe('token');
      expect(github.inputFields).toEqual([{ name: 'token', placeholder: 'ghp_...', type: 'password' }]);
      expect(github.steps?.[0].label).toContain('personal access token (classic) with the notifications scope');
      expect(new URL(github.steps?.[0].url ?? '').searchParams.get('scopes')).toBe('notifications');
    });

    it('asks Oura for a personal access token', () => {
      const oura = entry('oura');
      expect(oura.auth_type).toBe('token');
      expect(oura.inputFields?.map((field) => field.name)).toEqual(['token']);
      expect(oura.steps?.[0].url).toBe('https://cloud.ouraring.com/personal-access-tokens');
    });

    // The server's weather branch reads the key from `token` and the place
    // from `config.location`.
    it('asks Weather for an OpenWeather key and a location', () => {
      const weather = entry('weather');
      expect(weather.auth_type).toBe('token');
      expect(weather.inputFields?.map((field) => field.name)).toEqual(['token', 'location']);
      expect((weather.steps ?? []).map((step) => step.label).join(' ')).toContain('up to two hours');
    });

    it('connects Hacker News with a bare Connect button', () => {
      const hackernews = entry('hackernews');
      expect(hackernews.auth_type).toBe('local');
      expect(hackernews.steps).toHaveLength(1);
      expect(hackernews.inputFields).toBeUndefined();
    });

    // No steps: the Connectors page keeps the generic panel (the feed list,
    // or the provider's setup notice and sign-in), and the agent's
    // Connectors tab points to the Connectors page.
    it.each(['news_rss', 'spotify', 'strava'])('keeps the generic panel for %s', (id) => {
      expect(entry(id).steps).toBeUndefined();
      expect(entry(id).inputFields).toBeUndefined();
    });
  });

  // A local connector is connected only after the person clicks Connect;
  // the server stores the opt-in. The cards used to say the apps were
  // "detected automatically" with "no credentials needed".
  describe('Apple connectors', () => {
    const appleIds = SOURCE_CATALOG.filter((meta) => meta.group === 'apple').map((meta) => meta.connector_id);
    const fullDiskAccess = (id: string) => (entry(id).steps ?? []).some((step) => step.label.includes('"Full Disk Access"'));

    it.each(appleIds)('connects %s locally, with no credential', (id) => {
      const meta = entry(id);
      expect(meta.auth_type).toBe('local');
      expect(meta.inputFields).toBeUndefined();
      expect(JSON.stringify(meta)).not.toMatch(/detected automatically|no credentials needed/);
    });

    it.each(appleIds.filter((id) => id !== 'apple_health'))('tells people to click Connect for %s', (id) => {
      expect((entry(id).steps ?? []).some((step) => /\b[Cc]lick Connect\b/.test(step.label))).toBe(true);
    });

    // Reading these apps' databases needs Full Disk Access.
    it.each(['apple_notes', 'apple_calendar', 'apple_contacts', 'imessage'])('asks for Full Disk Access for %s', (id) => {
      expect(fullDiskAccess(id)).toBe(true);
      expect(entry(id).steps?.slice(0, 3)).toEqual(entry('apple_contacts').steps);
    });

    // These go through Automation (or the iCloud folder) instead.
    it.each(['apple_reminders', 'apple_mail', 'icloud_drive', 'apple_music'])('asks for no Full Disk Access for %s', (id) => {
      expect(fullDiskAccess(id)).toBe(false);
    });

    it.each([
      ['apple_notes', 'creates a note', 'Notes'],
      ['apple_calendar', 'creates an event', 'Calendar'],
    ])('says %s asks once for Automation when an agent %s', (id, action, app) => {
      const steps = entry(id).steps ?? [];
      const last = steps[steps.length - 1]?.label ?? '';
      expect(last).toContain(`The first time an agent ${action}, macOS asks whether ALP may control ${app}: click Allow.`);
      expect(last).toContain('Privacy & Security → Automation');
    });

    it.each([
      ['apple_reminders', 'Reminders'],
      ['apple_mail', 'Mail'],
      ['apple_music', 'Music'],
    ])('names the Automation permission for %s', (id, app) => {
      const text = (entry(id).steps ?? []).map((step) => step.label).join(' ');
      expect(text).toContain(`asks whether ALP may control ${app}, click Allow`);
      expect(text).toContain('Privacy & Security → Automation');
    });

    it('sets up Apple Reminders', () => {
      expect(entry('apple_reminders')).toMatchObject({
        display_name: 'Apple Reminders',
        description: 'Your reminders and lists from the Reminders app. Agents can add, change and complete reminders.',
        unitLabel: 'reminders',
      });
      expect(entry('apple_reminders').steps?.map((step) => step.label)).toEqual([
        'Open Reminders once so your lists are on this Mac.',
        'Click Connect. When macOS asks whether ALP may control Reminders, click Allow. To change this later, open System Settings → Privacy & Security → Automation.',
      ]);
    });

    it('sets up Apple Mail, whose agents never send', () => {
      expect(entry('apple_mail')).toMatchObject({
        display_name: 'Apple Mail',
        description: 'Inbox and Sent mail from every account in the Mail app. Agents can search, read, mark and write drafts, and never send.',
        unitLabel: 'emails',
      });
      expect(entry('apple_mail').steps?.map((step) => step.label)).toEqual([
        'Add your accounts in Mail and let it download your mail.',
        'Click Connect. The first sync reads the last 90 days.',
        'When macOS asks whether ALP may control Mail, click Allow (System Settings → Privacy & Security → Automation).',
        'Drafts that agents write wait in your Drafts mailbox. You send them yourself.',
      ]);
    });

    it('sets up iCloud Drive', () => {
      expect(entry('icloud_drive')).toMatchObject({
        display_name: 'iCloud Drive',
        description: 'Text, Markdown, CSV, PDF and Word files in your iCloud Drive. Agents can browse, read and write text files.',
        unitLabel: 'files',
      });
      expect(entry('icloud_drive').steps?.map((step) => step.label)).toEqual([
        'Turn on iCloud Drive in System Settings → Apple Account → iCloud.',
        'ALP reads only files that are on this Mac. To include a file that is only in iCloud, choose Download Now in Finder.',
        'Click Connect. If macOS asks whether ALP may access iCloud Drive, click Allow.',
      ]);
    });

    // No steps: its card keeps the generic Connect button.
    it('keeps the generic Connect button for Apple Health', () => {
      expect(entry('apple_health').steps).toBeUndefined();
    });
  });

  it('names a server-flow hint for Spotify instead of the CLI callback', () => {
    expect(OAUTH_SERVER_FLOW_HINTS.spotify).toBeTruthy();
    expect(OAUTH_SERVER_FLOW_HINTS.spotify).not.toContain('8888');
  });
});

import { describe, expect, it } from 'vitest';

import { translations } from '@/locales/translations';
import { OAUTH_SERVER_FLOW_HINTS, SOURCE_CATALOG, type ConnectorMeta } from './connectors';

function entry(id: string): ConnectorMeta {
  const meta = SOURCE_CATALOG.find((source) => source.connector_id === id);
  if (!meta) throw new Error(`No catalog entry for ${id}`);
  return meta;
}

/** A step that only lists identifiers, such as Slack's OAuth scopes. It
 *  reads the same in every language, so `t()` shows it as is. */
const IDENTIFIER_LIST = /^[\w:.]+(?: • [\w:.]+)*$/;

/** Every catalog text the Data Sources page passes to `t()`. Display names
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
    expect(text).toContain('Mail.Read');
    expect(text).not.toContain('organizational directory only');
    expect(JSON.stringify(outlook)).not.toMatch(/app password/i);
    const redirectSteps = steps.filter((step) => step.redirectUri);
    expect(redirectSteps).toHaveLength(1);
    expect(redirectSteps[0].label).toContain('"Web"');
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

  it('lists Apple Calendar with the Full Disk Access steps of Apple Contacts', () => {
    const calendar = entry('apple_calendar');
    const contacts = entry('apple_contacts');
    expect(calendar.auth_type).toBe('local');
    expect(calendar.unitLabel).toBe('events');
    expect(calendar.inputFields).toBeUndefined();
    expect(calendar.steps?.slice(0, 2)).toEqual(contacts.steps?.slice(0, 2));
    expect(calendar.steps?.[2]?.label).toContain('Apple Calendar will be detected automatically');
  });

  // Google's MCP servers (Gmail, Drive, Calendar, Tasks) need each product's
  // MCP API and an OAuth client marked for AI agents, and one sign-in
  // connects every Google source. The cards used to disagree: Calendar and
  // Contacts asked for a "Desktop app" client, and Drive showed a made-up
  // callback address instead of this server's.
  describe('Google sources', () => {
    const GOOGLE_IDS = ['gdrive', 'gcalendar', 'gcontacts', 'google_tasks'];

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
        'Google Calendar API', 'Calendar MCP API', 'Tasks MCP API', 'People API',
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
        'One sign-in connects Gmail, Google Drive, Google Calendar, Google Contacts and Google Tasks.',
      );
    });

    it('explains the HTTP 401 and 403 sync errors of the MCP servers', () => {
      const tips = entry('gdrive').troubleshooting ?? [];
      expect(tips.find((tip) => tip.includes('HTTP 401'))).toContain('Use this client for an AI-powered agent');
      expect(tips.find((tip) => tip.includes('HTTP 403'))).toContain('MCP API');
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

  it('names a server-flow hint for Spotify instead of the CLI callback', () => {
    expect(OAUTH_SERVER_FLOW_HINTS.spotify).toBeTruthy();
    expect(OAUTH_SERVER_FLOW_HINTS.spotify).not.toContain('8888');
  });
});

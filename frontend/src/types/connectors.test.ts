import { describe, expect, it } from 'vitest';

import { translations } from '@/locales/translations';
import { OAUTH_SERVER_FLOW_HINTS, SOURCE_CATALOG, type ConnectorMeta } from './connectors';

function entry(id: string): ConnectorMeta {
  const meta = SOURCE_CATALOG.find((source) => source.connector_id === id);
  if (!meta) throw new Error(`No catalog entry for ${id}`);
  return meta;
}

/** Every catalog text the Data Sources page passes to `t()`. Display names
 *  are brand names and fall back to English. A placeholder without spaces is
 *  a sample value, which the page shows as is (see `connectorFieldLabel`). */
function translatedTexts(meta: ConnectorMeta): string[] {
  return [
    meta.description,
    ...(meta.unitLabel ? [meta.unitLabel] : []),
    ...(meta.steps ?? []).flatMap((step) => [
      step.label,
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
  it.each(['whatsapp', 'apple_calendar', 'apple_contacts', 'obsidian', 'outlook'])(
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

  it('names a server-flow hint for Spotify instead of the CLI callback', () => {
    expect(OAUTH_SERVER_FLOW_HINTS.spotify).toBeTruthy();
    expect(OAUTH_SERVER_FLOW_HINTS.spotify).not.toContain('8888');
  });
});

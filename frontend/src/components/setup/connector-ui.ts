import type { MouseEvent } from 'react';
import { toast } from 'sonner';
import { isTauri, openExternalUrl } from '@/lib/api';
import { translator, type Locale, type Translate } from '@/lib/locale';
import { SOURCE_CATALOG, connectorGroup } from '@/types/connectors';
import type { ConnectRequest, ConnectorGroup, ConnectorMeta } from '@/types/connectors';
import { errorText } from '@/lib/error-text';

/*
 * Pure helpers for the connector setup UI on the Connectors and Agents
 * pages. They live outside the components so vitest can test them in Node.
 */

export type ConnectorField = NonNullable<ConnectorMeta['inputFields']>[number];

/** Whether the form can be sent: every field not marked optional has a value or a default. */
export function requiredFieldsFilled(
  fields: readonly ConnectorField[],
  inputs: Readonly<Record<string, string>>,
): boolean {
  return fields.every(
    (field) => field.required === false || Boolean((inputs[field.name] ?? field.defaultValue)?.trim()),
  );
}

/**
 * The connect request for the values typed into a connector form. Optional
 * IMAP settings left empty are omitted so the server auto-detects them, and a
 * port is sent only as a whole number from 1 to 65535. Fields without a
 * dedicated request property go into `config`.
 */
export function connectRequestFromInputs(
  fields: readonly ConnectorField[],
  inputs: Readonly<Record<string, string>>,
): ConnectRequest {
  const req: ConnectRequest = {};
  for (const field of fields) {
    const value = inputs[field.name] ?? field.defaultValue ?? '';
    switch (field.name) {
      case 'email':
      case 'password':
      case 'token':
      case 'path':
        req[field.name] = value;
        break;
      case 'host':
        if (value.trim()) req.host = value.trim();
        break;
      case 'port': {
        const port = Number(value.trim());
        if (value.trim() && Number.isInteger(port) && port >= 1 && port <= 65535) req.port = port;
        break;
      }
      case 'security':
        if (value === 'tls' || value === 'starttls') req.security = value;
        break;
      default:
        req.config = { ...req.config, [field.name]: value };
    }
  }
  if (req.email && req.password) {
    req.token = `${req.email}:${req.password}`;
    req.code = req.token;
  }
  if (req.token && !req.code) req.code = req.token;
  return req;
}

// ---------------------------------------------------------------------------
// Connector form fields
// ---------------------------------------------------------------------------

const FIELD_NAME_LABELS: Record<string, string> = {
  email: 'Email address',
  password: 'Password',
  token: 'Access token',
  path: 'Folder path',
  host: 'Host',
  port: 'Port',
  security: 'Connection security',
  location: 'Location',
};

/**
 * The visible label and the placeholder for a connector input, translated
 * with `t`.
 *
 * Catalog fields carry only a placeholder, and a placeholder disappears as
 * soon as someone types, so it cannot be the label. A placeholder that reads
 * as a label ("Client Secret", "Port (optional; 993 or 143)") becomes the
 * label, and its trailing parenthetical stays behind as the hint. A sample
 * value with no spaces ("you@gmail.com", "xoxp-...") stays the placeholder,
 * and the label comes from the field name.
 *
 * The choice is made on the English source: a translation can be one
 * compound word ("Client-ID"), which is not a sample value. A placeholder
 * with its own translation is translated whole, then split, so the hint can
 * carry a localized example. Otherwise the label and the hint are translated
 * separately, and an "e.g." hint keeps its sample value out of the key.
 */
export function connectorFieldLabel(
  field: { name: string; placeholder: string },
  t: Translate = translator('en'),
): {
  label: string;
  placeholder?: string;
} {
  const text = field.placeholder.trim();
  if (!/\s/.test(text)) {
    const fallback = field.name.charAt(0).toUpperCase() + field.name.slice(1).replace(/_/g, ' ');
    return { label: t(FIELD_NAME_LABELS[field.name] ?? fallback), placeholder: text || undefined };
  }
  const match = /^(.*\S)\s*\(([^()]+)\)$/.exec(t(text));
  if (!match) return { label: t(text) };
  const example = /^e\.g\.\s+(.+)$/.exec(match[2]);
  return {
    label: t(match[1]),
    placeholder: example ? t('e.g. {1}', { 1: example[1] }) : t(match[2]),
  };
}

// ---------------------------------------------------------------------------
// Sync progress
// ---------------------------------------------------------------------------

/**
 * Determinate progress for a sync whose total is known, clamped to the
 * total. Null when the total is unknown: the caller then shows a count
 * instead of a bar it cannot fill honestly.
 */
export function syncProgress(
  synced: number,
  total: number,
): { value: number; max: number; percent: number } | null {
  if (!(total > 0)) return null;
  const value = Math.max(0, Math.min(synced, total));
  return { value, max: total, percent: Math.round((value / total) * 100) };
}

// ---------------------------------------------------------------------------
// Tabs
// ---------------------------------------------------------------------------

/**
 * The tab a key press moves to in a horizontal tab list (WAI-ARIA tabs
 * pattern, wrapping at the ends), or null for any other key.
 */
export function tabIndexForKey(key: string, current: number, count: number): number | null {
  if (count <= 0) return null;
  switch (key) {
    case 'ArrowRight':
      return (current + 1) % count;
    case 'ArrowLeft':
      return (current - 1 + count) % count;
    case 'Home':
      return 0;
    case 'End':
      return count - 1;
    default:
      return null;
  }
}

export const CONNECTORS_PAGE_TABS = ['connectors', 'messaging', 'memory'] as const;
export type ConnectorsPageTab = (typeof CONNECTORS_PAGE_TABS)[number];

/**
 * The tab named by a `switch-tab` window event. ChatArea dispatches
 * `new CustomEvent('switch-tab', { detail: 'messaging' })` after it navigates
 * to the Connectors page.
 */
export function parseConnectorsPageTab(detail: unknown): ConnectorsPageTab | null {
  return typeof detail === 'string' && (CONNECTORS_PAGE_TABS as readonly string[]).includes(detail)
    ? (detail as ConnectorsPageTab)
    : null;
}

/**
 * Whether the Messaging tab should create the default assistant it binds
 * channels to. A failed attempt waits for the person to choose Try Again;
 * retrying on every render would hammer a server that is down.
 */
export function shouldAutoCreateAgent(state: {
  tab: ConnectorsPageTab;
  hasAgent: boolean;
  creating: boolean;
  failed: boolean;
}): boolean {
  return state.tab === 'messaging' && !state.hasAgent && !state.creating && !state.failed;
}

// ---------------------------------------------------------------------------
// Connector sections
// ---------------------------------------------------------------------------

/** What the Connectors tab needs to know about a connector. */
export interface ConnectorCardData {
  connector_id: string;
  display_name: string;
  connected: boolean;
  chunks: number;
  auth_type: string;
  /** False for a tools-only connector: it has no sync. */
  syncs: boolean;
}

/** The sections of the Connectors tab, in order. Google and Apple are brand
 *  names and stay in English. */
export const CONNECTOR_GROUPS: ReadonlyArray<{ id: ConnectorGroup; label: string }> = [
  { id: 'google', label: 'Google' },
  { id: 'apple', label: 'Apple' },
  { id: 'external', label: 'External' },
];

/** The Upload / Paste card. It has no backend connector, so it is never
 *  connected and the External section always lists it. */
export const UPLOAD_CARD: ConnectorCardData = {
  connector_id: 'upload',
  display_name: 'Upload / Paste',
  connected: false,
  chunks: 0,
  auth_type: 'local',
  syncs: false,
};

/**
 * Whether a connector connects with a bare Connect click: a `local`
 * connector, such as an Apple app, iMessage or Hacker News, that takes no
 * credential. The click posts an empty request; the server stores the
 * opt-in, or answers 400 with what to fix first (Full Disk Access, an app
 * it can't find). Until then the connector is not connected and gives
 * agents no tools. RSS asks for its feeds instead, and Upload / Paste has
 * its own form.
 */
export function connectsWithoutCredentials(
  connectorId: string,
  authType: string,
  meta?: { inputFields?: readonly unknown[] },
): boolean {
  return authType === 'local'
    && connectorId !== 'news_rss'
    && connectorId !== UPLOAD_CARD.connector_id
    && !meta?.inputFields?.length;
}

/**
 * Folds the OAuth (`gmail`) and IMAP (`gmail_imap`) Gmail connectors into
 * one card. IMAP is the default flow (no Google Cloud setup); OAuth lives
 * behind the card's "Advanced" disclosure. When both are connected, the one
 * with more indexed chunks stays, so its sync state shows.
 */
export function unifyGmail<T extends Pick<ConnectorCardData, 'connector_id' | 'connected' | 'chunks'>>(
  connectors: readonly T[],
): T[] {
  const gmail = connectors.find((c) => c.connector_id === 'gmail');
  const gmailImap = connectors.find((c) => c.connector_id === 'gmail_imap');
  if (!gmail || !gmailImap) return [...connectors];
  let dropId = 'gmail';
  if (gmail.connected && !gmailImap.connected) dropId = 'gmail_imap';
  else if (gmail.connected && gmailImap.connected) dropId = gmail.chunks >= gmailImap.chunks ? 'gmail_imap' : 'gmail';
  return connectors.filter((c) => c.connector_id !== dropId);
}

/** One section of the Connectors tab. `total` counts the connectors that
 *  can be connected, so it leaves out the Upload / Paste card. */
export interface ConnectorSection<T> {
  group: ConnectorGroup;
  label: string;
  connected: T[];
  available: T[];
  total: number;
}

/** A connector's place in the catalog; the catalog's order is the order on
 *  screen. Gmail OAuth shares the Gmail card's place. */
function catalogIndex(connectorId: string): number {
  const id = connectorId === 'gmail' ? 'gmail_imap' : connectorId;
  return SOURCE_CATALOG.findIndex((meta) => meta.connector_id === id);
}

/**
 * The Google, Apple and External sections of the Connectors tab. Each lists
 * its connected cards first, then the available ones, both in catalog order;
 * connectors the catalog doesn't know follow by name. The Upload / Paste card
 * ends the External section. Expects the Gmail connectors already unified
 * (see `unifyGmail`).
 */
export function connectorSections<T extends ConnectorCardData>(
  connectors: readonly T[],
  upload: T,
  locale: Locale = 'en',
): ConnectorSection<T>[] {
  const ordered = connectors
    .filter((c) => c.connector_id !== upload.connector_id)
    .map((c) => ({ c, index: catalogIndex(c.connector_id) }))
    .sort((a, b) => {
      if (a.index >= 0 && b.index >= 0) return a.index - b.index;
      if (a.index >= 0) return -1;
      if (b.index >= 0) return 1;
      return a.c.display_name.localeCompare(b.c.display_name, locale);
    })
    .map(({ c }) => c);
  return CONNECTOR_GROUPS.map(({ id, label }) => {
    const members = ordered.filter((c) => connectorGroup(c.connector_id) === id);
    const available = members.filter((c) => !c.connected);
    return {
      group: id,
      label,
      connected: members.filter((c) => c.connected),
      available: id === connectorGroup(upload.connector_id) ? [...available, upload] : available,
      total: members.length,
    };
  });
}

// ---------------------------------------------------------------------------
// External links
// ---------------------------------------------------------------------------

/**
 * Click handler for setup links (developer consoles, sign-up pages). In the
 * desktop app a plain click would load the page inside ALP's window, so hand
 * it to the system browser. In the browser, `target="_blank"` and `rel`
 * already open a safe new tab.
 */
export function openSetupLink(
  event: Pick<MouseEvent<HTMLAnchorElement>, 'preventDefault' | 'currentTarget'>,
  t: Translate = translator('en'),
): void {
  if (!isTauri()) return;
  event.preventDefault();
  openExternalUrl(event.currentTarget.href).catch((err: unknown) => {
    toast.error(errorText(err, t, t('Could not open the link.')));
  });
}

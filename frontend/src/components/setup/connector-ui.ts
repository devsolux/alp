import type { MouseEvent } from 'react';
import { toast } from 'sonner';
import { isTauri, openExternalUrl } from '@/lib/api';

/*
 * Pure helpers for the Data Sources page. They live outside the component
 * so vitest can test them in Node.
 */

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
 * The visible label and the placeholder for a connector input.
 *
 * Catalog fields carry only a placeholder, and a placeholder disappears as
 * soon as someone types, so it cannot be the label. A placeholder that reads
 * as a label ("Client Secret", "Port (optional; 993 or 143)") becomes the
 * label, and its trailing parenthetical stays behind as the hint. A sample
 * value with no spaces ("you@gmail.com", "xoxp-...") stays the placeholder,
 * and the label comes from the field name.
 */
export function connectorFieldLabel(field: { name: string; placeholder: string }): {
  label: string;
  placeholder?: string;
} {
  const text = field.placeholder.trim();
  if (!/\s/.test(text)) {
    const fallback = field.name.charAt(0).toUpperCase() + field.name.slice(1).replace(/_/g, ' ');
    return { label: FIELD_NAME_LABELS[field.name] ?? fallback, placeholder: text || undefined };
  }
  const match = /^(.*\S)\s*\(([^()]+)\)$/.exec(text);
  if (match) return { label: match[1], placeholder: match[2] };
  return { label: text };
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

export const DATA_SOURCES_TABS = ['sources', 'messaging', 'memory'] as const;
export type DataSourcesTab = (typeof DATA_SOURCES_TABS)[number];

/**
 * The tab named by a `switch-tab` window event. ChatArea dispatches
 * `new CustomEvent('switch-tab', { detail: 'messaging' })` after it navigates
 * to the Data Sources page.
 */
export function parseDataSourcesTab(detail: unknown): DataSourcesTab | null {
  return typeof detail === 'string' && (DATA_SOURCES_TABS as readonly string[]).includes(detail)
    ? (detail as DataSourcesTab)
    : null;
}

/**
 * Whether the Messaging tab should create the default assistant it binds
 * channels to. A failed attempt waits for the person to choose Try Again;
 * retrying on every render would hammer a server that is down.
 */
export function shouldAutoCreateAgent(state: {
  tab: DataSourcesTab;
  hasAgent: boolean;
  creating: boolean;
  failed: boolean;
}): boolean {
  return state.tab === 'messaging' && !state.hasAgent && !state.creating && !state.failed;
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
): void {
  if (!isTauri()) return;
  event.preventDefault();
  openExternalUrl(event.currentTarget.href).catch((err: unknown) => {
    toast.error(err instanceof Error && err.message ? err.message : 'Couldn’t open the link.');
  });
}

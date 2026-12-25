/**
 * Package updates on the MCP Servers page: what a check result offers for
 * each server, the summary after a check, and the check and update flows.
 *
 * A check reaches the npm and PyPI registries, so it only ever runs from an
 * explicit action, never on load or on the page's poll. The flows take their
 * side effects as arguments, so they run in tests without a DOM.
 */
import { ApiError } from '@/lib/api';
import type { McpPackageUpdate, McpServer, McpUpdateCheck } from '@/lib/api';
import { localeTag, type Locale, type Translate } from '@/lib/locale';

/** Whether a check result belongs to this server. */
export function isPackageOf(entry: Pick<McpPackageUpdate, 'source' | 'id'>, server: Pick<McpServer, 'source' | 'id'>): boolean {
  return entry.source === server.source && entry.id === server.id;
}

/** The check result for a server, or undefined when it runs no npm or PyPI package. */
export function packageUpdateFor(check: McpUpdateCheck | null, server: McpServer): McpPackageUpdate | undefined {
  return check?.servers.find((entry) => isPackageOf(entry, server));
}

/** A newer release is known for this package. */
export function hasUpdate(entry: McpPackageUpdate): boolean {
  return (entry.status === 'update_available' || entry.status === 'major_update') && !!entry.latest;
}

/** "npm" or "PyPI": registry names, never translated. */
export function ecosystemName(entry: Pick<McpPackageUpdate, 'ecosystem'>): string {
  return entry.ecosystem === 'pypi' ? 'PyPI' : 'npm';
}

/** One shell word: the name as is when that's safe, otherwise single-quoted. */
function shellWord(text: string): string {
  return /^[\w@%+=:,./-]+$/.test(text) ? text : `'${text.replace(/'/g, `'\\''`)}'`;
}

/**
 * The command that updates a config.toml server, ready to paste into a
 * terminal. Without `--major`, `alp add --update` only moves within the
 * pinned major line, so a major update needs the flag.
 */
export function updateCommand(name: string, { major = false }: { major?: boolean } = {}): string {
  return `alp add --update ${shellWord(name)}${major ? ' --major' : ''}`;
}

/** What a server's row shows after a check. */
export type PackageUpdateOffer =
  /** A managed server: update it here. Major versions are confirmed first. */
  | { kind: 'update'; version: string; current: string | null; major: boolean }
  /** A config server: updated from the command line only. */
  | { kind: 'command'; version: string; current: string | null; major: boolean; command: string }
  | { kind: 'up_to_date'; current: string | null }
  | { kind: 'unpinned' }
  | { kind: 'error'; message: string | null };

export function packageUpdateOffer(entry: McpPackageUpdate): PackageUpdateOffer {
  if (hasUpdate(entry)) {
    const offer = { version: entry.latest as string, current: entry.current, major: entry.status === 'major_update' };
    return entry.source === 'managed'
      ? { kind: 'update', ...offer }
      : { kind: 'command', ...offer, command: updateCommand(entry.name, { major: offer.major }) };
  }
  switch (entry.status) {
    case 'up_to_date':
      return { kind: 'up_to_date', current: entry.current };
    case 'unpinned':
      return { kind: 'unpinned' };
    default:
      // An update without a known version can't be offered: say so.
      return { kind: 'error', message: entry.error ?? null };
  }
}

/** The check with this server's row marked up to date at `version`. */
export function withPackageUpdated(
  check: McpUpdateCheck,
  entry: Pick<McpPackageUpdate, 'source' | 'id'>,
  version: string,
  revision: number | null,
): McpUpdateCheck {
  return {
    ...check,
    servers: check.servers.map((item) => {
      if (!isPackageOf(item, entry)) return item;
      const updated: McpPackageUpdate = { ...item, status: 'up_to_date', current: version };
      delete updated.error;
      if (revision !== null) updated.revision = revision;
      return updated;
    }),
  };
}

/** The check without this server, after it was edited or removed and its result went stale. */
export function withoutPackage(check: McpUpdateCheck | null, server: Pick<McpServer, 'source' | 'id'>): McpUpdateCheck | null {
  if (!check?.servers.some((entry) => isPackageOf(entry, server))) return check;
  return { ...check, servers: check.servers.filter((entry) => !isPackageOf(entry, server)) };
}

export interface McpUpdateSummary {
  /** "2 updates available", "All MCP packages are up to date" and so on. */
  headline: string;
  /** "Couldn’t check 1 package." or null. */
  failures: string | null;
  /** "Checked at 10:15", or null when the time can't be read. */
  checkedAt: string | null;
  automatic: string;
  /** Why the newest release on the registry may not be offered yet. */
  minAge: string | null;
}

export function updateSummary(check: McpUpdateCheck, locale: Locale, t: Translate): McpUpdateSummary {
  const updates = check.servers.filter(hasUpdate).length;
  const failed = check.servers.filter((entry) => !hasUpdate(entry) && entry.status !== 'up_to_date' && entry.status !== 'unpinned').length;
  const headline = updates > 0
    ? t.plural(updates, '{1} update available', '{1} updates available')
    : check.servers.length === 0
      ? t('No MCP server runs an npm or PyPI package')
      : failed > 0
        ? t('No updates found')
        : t('All MCP packages are up to date');
  const time = new Date(check.checked_at);
  return {
    headline,
    failures: failed > 0 ? t.plural(failed, 'Couldn’t check {1} package.', 'Couldn’t check {1} packages.') : null,
    checkedAt: Number.isNaN(time.getTime())
      ? null
      : t('Checked at {1}', { 1: new Intl.DateTimeFormat(localeTag(locale), { hour: 'numeric', minute: '2-digit' }).format(time) }),
    automatic: check.auto_update ? t('Automatic updates are on.') : t('Automatic updates are off.'),
    minAge: check.min_age_days > 0
      ? t.plural(
          check.min_age_days,
          'ALP offers only releases that are at least {1} day old.',
          'ALP offers only releases that are at least {1} days old.',
        )
      : null,
  };
}

/** The live-region text for a finished check. */
export function summaryAnnouncement(summary: Pick<McpUpdateSummary, 'headline' | 'failures'>): string {
  return [`${summary.headline}.`, summary.failures].filter(Boolean).join(' ');
}

/** The confirmation for a major update. */
export function majorUpdateCopy(server: Pick<McpServer, 'name'>, version: string, t: Translate) {
  return {
    title: t('Update {1} to {2}?', { 1: server.name, 2: version }),
    description: t('Version {1} is a new major version. It may change the server’s tools or options.', { 1: version }),
    confirmLabel: t('Update to {1}', { 1: version }),
  };
}

// ---------------------------------------------------------------------------
// The check and update flows
// ---------------------------------------------------------------------------

/** A server and its check result, the pair every update needs. */
export interface UpdateTarget {
  server: McpServer;
  entry: McpPackageUpdate;
}

/** Everything the flows touch outside themselves: requests, state and feedback. */
export interface McpUpdateFlow {
  t: Translate;
  locale: Locale;
  checkUpdates: () => Promise<McpUpdateCheck>;
  updatePackage: (serverId: string, version: string, expectedRevision: number | null) => Promise<McpServer>;
  setChecking: (checking: boolean) => void;
  setCheck: (next: (current: McpUpdateCheck | null) => McpUpdateCheck | null) => void;
  setUpdating: (serverId: string, updating: boolean) => void;
  replaceServer: (server: McpServer) => void;
  /** The polite live region. */
  announce: (text: string) => void;
  /** A success toast. */
  succeeded: (title: string) => void;
  /** An error toast with the server's message, as for every other MCP error. */
  failed: (title: string, err: unknown) => void;
  /** Opens the confirmation for a major update. */
  confirmMajor: (target: UpdateTarget) => void;
}

/** Checks every package for updates. Returns the result, or null when the check failed. */
export async function runUpdateCheck(flow: McpUpdateFlow): Promise<McpUpdateCheck | null> {
  const { t } = flow;
  flow.setChecking(true);
  flow.announce(t('Checking MCP packages for updates…'));
  try {
    const result = await flow.checkUpdates();
    flow.setCheck(() => result);
    flow.announce(summaryAnnouncement(updateSummary(result, flow.locale, t)));
    return result;
  } catch (err) {
    flow.failed(t('Couldn’t check for updates'), err);
    flow.announce('');
    return null;
  } finally {
    flow.setChecking(false);
  }
}

/**
 * Pins the server's package to the offered version. On success the server and
 * its row are replaced. When the server changed since the check (HTTP 409),
 * the row stays and the check starts again, so the offer matches the server;
 * the returned promise doesn't wait for that check, so a confirmation dialog
 * can close as soon as the update request is answered.
 */
export async function runPackageUpdate({ server, entry }: UpdateTarget, flow: McpUpdateFlow): Promise<void> {
  const { t } = flow;
  const version = entry.latest;
  if (!version || entry.source !== 'managed') return;
  flow.setUpdating(server.id, true);
  flow.announce(t('Updating {1} to {2}…', { 1: server.name, 2: version }));
  let conflict = false;
  try {
    const updated = await flow.updatePackage(server.id, version, entry.revision ?? server.revision);
    flow.replaceServer(updated);
    flow.setCheck((current) => current && withPackageUpdated(current, entry, version, updated.revision));
    flow.succeeded(t('Updated {1} to {2}', { 1: server.name, 2: version }));
    flow.announce('');
  } catch (err) {
    flow.failed(t('Couldn’t update {1}', { 1: server.name }), err);
    flow.announce('');
    conflict = err instanceof ApiError && err.status === 409;
  } finally {
    flow.setUpdating(server.id, false);
  }
  // runUpdateCheck reports its own failures and never rejects.
  if (conflict) void runUpdateCheck(flow);
}

/** Updates at once, or asks first when the update is a new major version. */
export async function requestPackageUpdate(target: UpdateTarget, flow: McpUpdateFlow): Promise<void> {
  if (target.entry.status === 'major_update') {
    flow.confirmMajor(target);
    return;
  }
  await runPackageUpdate(target, flow);
}

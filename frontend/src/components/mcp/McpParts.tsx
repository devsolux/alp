import type { ReactNode } from 'react';
import { AlertTriangle, CheckCircle2, Circle, CircleArrowUp, CircleSlash, Info, Loader2, PackageSearch, X, XCircle, type LucideIcon } from 'lucide-react';
import { LocalizedText, useLocale, useTranslation } from '@/lib/i18n';
import type { McpPackageUpdate, McpPolicy, McpServerStatus, McpTestReport, McpUpdateCheck } from '@/lib/api';
import { Button } from '@/components/ui/button';
import { healthCopy, policyNotice, testErrorMessage, type Tone } from './mcp-ui';
import { ecosystemName, packageUpdateOffer, updateSummary } from './mcp-updates';
import { localeTag } from '@/lib/locale';

const TONE_CLASS: Record<Tone, string> = {
  positive: 'bg-positive/10 text-positive',
  danger: 'bg-danger/10 text-danger',
  caution: 'bg-caution/10 text-caution',
  neutral: 'bg-fill-2 text-fg-2',
  live: 'bg-tint-soft text-tint',
};

const TONE_ICON = {
  positive: CheckCircle2,
  danger: XCircle,
  caution: AlertTriangle,
  neutral: Circle,
  live: Loader2,
} as const;

/** A status label with an icon, so the state never rests on colour alone. */
export function StatusPill({ tone, children, icon = true }: { tone: Tone; children: ReactNode; icon?: boolean }) {
  const Icon = TONE_ICON[tone];
  return (
    <span className={`inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-xs font-medium ${TONE_CLASS[tone]}`}>
      {icon && <Icon size={12} aria-hidden="true" className={tone === 'live' ? 'animate-spin' : undefined} />}
      {children}
    </span>
  );
}

/** Active or Inactive, as text. */
export function ActivePill({ active }: { active: boolean }) {
  const t = useTranslation();
  return active ? (
    <StatusPill tone="positive">{t('Active')}</StatusPill>
  ) : (
    <span className="inline-flex items-center gap-1 rounded-full bg-fill-2 px-2 py-0.5 text-xs font-medium text-fg-2">
      <CircleSlash size={12} aria-hidden="true" />
      {t('Inactive')}
    </span>
  );
}

/** The connection health, with the tool count once the tools are known. */
export function HealthPill({ status }: { status: Pick<McpServerStatus, 'state' | 'tool_count'> }) {
  const t = useTranslation();
  const health = healthCopy(status.state, t);
  return (
    <>
      <StatusPill tone={health.tone}>{health.label}</StatusPill>
      {status.tool_count !== null && status.state !== 'error' && (
        <span className="inline-flex items-center rounded-full bg-fill-2 px-2 py-0.5 text-xs text-fg-2">
          {t.plural(status.tool_count, '{1} tool', '{1} tools')}
        </span>
      )}
    </>
  );
}

/** A note box. Static content: live updates go through a separate live region. */
export function Notice({
  tone,
  icon,
  title,
  children,
}: {
  /** `neutral` explains; `caution` and `danger` are for something that is wrong or risky. */
  tone: 'caution' | 'neutral' | 'danger';
  /** Instead of the tone's own icon. */
  icon?: LucideIcon;
  title?: string;
  children?: ReactNode;
}) {
  const Icon = icon ?? (tone === 'neutral' ? Info : AlertTriangle);
  const box =
    tone === 'caution'
      ? 'border-caution/25 bg-caution/10'
      : tone === 'danger'
        ? 'border-danger/25 bg-danger/8'
        : 'border-transparent bg-fill-1';
  const iconColor = tone === 'caution' ? 'text-caution' : tone === 'danger' ? 'text-danger' : 'text-fg-2';
  return (
    <div className={`flex items-start gap-3 rounded-xl border px-4 py-3 text-sm ${box}`}>
      <Icon size={16} aria-hidden="true" className={`mt-0.5 shrink-0 ${iconColor}`} />
      <div className="min-w-0 flex-1 text-fg-2">
        {title && <p className="font-medium text-fg">{title}</p>}
        {children}
      </div>
    </div>
  );
}

/** Explains what the deployment's MCP policy allows, when it limits anything. */
export function PolicyNotice({ policy }: { policy: McpPolicy | null }) {
  const t = useTranslation();
  const notice = policyNotice(policy, t);
  if (!notice) return null;
  return (
    <Notice tone="caution" title={notice.title}>
      <p className="mt-0.5">{notice.body}</p>
      {notice.hosts && (
        <p className="mt-1 text-xs">
          {t('Allowed hosts: {1}', { 1: notice.hosts })}
        </p>
      )}
    </Notice>
  );
}

/** The server's own error text, kept apart from the translated explanation. */
export function RawError({ text }: { text: string | null | undefined }) {
  const t = useTranslation();
  if (!text) return null;
  return (
    <p className="mt-1 break-words text-xs text-fg-2">
      <span className="font-medium">{t('Details:')}</span> <span dir="auto" className="font-mono">{text}</span>
    </p>
  );
}

/**
 * The result of a connection test: the server and its tools, or why the
 * test failed. `onDismiss` adds a Close button.
 */
export function TestReportView({
  report,
  headingId,
  onDismiss,
}: {
  report: McpTestReport;
  headingId: string;
  onDismiss?: () => void;
}) {
  const t = useTranslation();
  const locale = useLocale();
  const serverName = [report.server_info.name, report.server_info.version].filter(Boolean).join(' ');
  const duration = new Intl.NumberFormat(localeTag(locale), { maximumFractionDigits: 0 }).format(report.duration_ms);
  return (
    <section
      aria-labelledby={headingId}
      className={`rounded-lg border p-3 text-sm ${report.ok ? 'border-positive/25 bg-positive/5' : 'border-danger/25 bg-danger/5'}`}
    >
      <div className="flex items-start gap-2">
        {report.ok ? (
          <CheckCircle2 size={16} aria-hidden="true" className="mt-0.5 shrink-0 text-positive" />
        ) : (
          <XCircle size={16} aria-hidden="true" className="mt-0.5 shrink-0 text-danger" />
        )}
        <div className="min-w-0 flex-1">
          <h3 id={headingId} className="font-medium text-fg">
            {report.ok ? t('Connection works') : t('Connection failed')}
          </h3>
          {report.ok ? (
            <dl className="mt-1 grid grid-cols-[auto_1fr] gap-x-3 gap-y-0.5 text-xs text-fg-2">
              {serverName && (
                <>
                  <dt>{t('Server')}</dt>
                  <dd dir="auto" className="min-w-0 break-words text-fg">{serverName}</dd>
                </>
              )}
              {report.protocol_version && (
                <>
                  <dt>{t('Protocol')}</dt>
                  <dd dir="ltr" className="font-mono text-fg">{report.protocol_version}</dd>
                </>
              )}
              <dt>{t('Time')}</dt>
              <dd className="text-fg">{t('{1} ms', { 1: duration })}</dd>
            </dl>
          ) : (
            <>
              <p className="mt-0.5 text-fg-2">{testErrorMessage(report.error_code, t)}</p>
              <RawError text={report.error} />
            </>
          )}
        </div>
        {onDismiss && (
          <Button type="button" variant="ghost" size="icon-xs" onClick={onDismiss} aria-label={t('Close test result')}>
            <X aria-hidden="true" />
          </Button>
        )}
      </div>
      {report.ok && (
        <div className="mt-2">
          <p className="text-xs font-medium text-fg-2">
            {report.tools.length === 0
              ? t('The server offers no tools.')
              : t.plural(report.tools.length, 'The server offers {1} tool:', 'The server offers {1} tools:')}
          </p>
          {report.tools.length > 0 && (
            <ul className="mt-1 max-h-48 space-y-1 overflow-y-auto pe-1">
              {report.tools.map((tool) => (
                <li key={tool.name} className="rounded-md bg-canvas px-2 py-1">
                  <span dir="ltr" className="font-mono text-xs text-fg">{tool.name}</span>
                  {tool.title && tool.title !== tool.name && <span className="ms-2 text-xs text-fg-2">{tool.title}</span>}
                  {tool.description && <p className="line-clamp-2 text-xs text-fg-2" dir="auto">{tool.description}</p>}
                </li>
              ))}
            </ul>
          )}
          {report.skipped_tools.length > 0 && (
            <p className="mt-1 text-xs text-caution">
              {t.plural(
                report.skipped_tools.length,
                'ALP skipped {1} tool it can’t use:',
                'ALP skipped {1} tools it can’t use:',
              )}{' '}
              <span dir="ltr" className="font-mono">{report.skipped_tools.join(', ')}</span>
            </p>
          )}
        </div>
      )}
    </section>
  );
}

/**
 * A server's package after an update check: the result in words and an icon,
 * and the way to update. Managed servers update here; servers from
 * config.toml show the command that updates them.
 */
export function PackageUpdateRow({
  entry,
  serverName,
  updating,
  disabled,
  onUpdate,
}: {
  entry: McpPackageUpdate;
  serverName: string;
  updating: boolean;
  disabled: boolean;
  onUpdate: () => void;
}) {
  const t = useTranslation();
  const offer = packageUpdateOffer(entry);

  let status: ReactNode;
  switch (offer.kind) {
    case 'update':
    case 'command':
      status = (
        <p className="flex flex-wrap items-center gap-x-1.5 gap-y-1 font-medium text-fg">
          <CircleArrowUp size={14} aria-hidden="true" className="shrink-0 text-fg-2" />
          <span>
            {offer.current
              ? t('Version {1} is available. This server uses {2}.', { 1: offer.version, 2: offer.current })
              : t('Version {1} is available.', { 1: offer.version })}
          </span>
          {offer.major && <StatusPill tone="caution">{t('Major update')}</StatusPill>}
        </p>
      );
      break;
    case 'up_to_date':
      status = (
        <p className="flex items-center gap-1.5 text-fg-2">
          <CheckCircle2 size={14} aria-hidden="true" className="shrink-0 text-positive" />
          {offer.current ? t('Up to date · {1}', { 1: offer.current }) : t('Up to date')}
        </p>
      );
      break;
    case 'unpinned':
      status = (
        <p className="flex items-center gap-1.5 text-fg-2">
          <Circle size={14} aria-hidden="true" className="shrink-0" />
          {t('Not pinned to a version')}
        </p>
      );
      break;
    default:
      status = (
        <p className="flex items-start gap-1.5 text-caution">
          <AlertTriangle size={14} aria-hidden="true" className="mt-px shrink-0" />
          <span className="min-w-0 break-words">
            {t('Couldn’t check this package.')}
            {offer.message && (
              <>
                {' '}
                <span dir="auto">{offer.message}</span>
              </>
            )}
          </span>
        </p>
      );
  }

  return (
    <div className="mt-3 flex flex-wrap items-center gap-x-3 gap-y-2 border-t border-line-subtle pt-3 text-xs">
      <div className="min-w-0 flex-1">
        {status}
        <p className="mt-1 text-fg-2">
          {ecosystemName(entry)}
          {' · '}
          <span dir="ltr" className="break-all font-mono">{entry.package}</span>
        </p>
        {offer.kind === 'command' && (
          <p className="mt-1 text-fg-2">
            <LocalizedText
              message={'Run {command} to update.'}
              slots={{
                command: (
                  <code dir="ltr" className="break-all rounded bg-fill-2 px-1 py-px font-mono text-fg select-all">
                    {offer.command}
                  </code>
                ),
              }}
            />
          </p>
        )}
      </div>
      {offer.kind === 'update' && (
        <Button
          type="button"
          variant="outline"
          size="sm"
          disabled={disabled}
          onClick={onUpdate}
          aria-label={t('Update to {1} for {2}', { 1: offer.version, 2: serverName })}
        >
          {updating ? <Loader2 aria-hidden="true" className="animate-spin" /> : <CircleArrowUp aria-hidden="true" />}
          {t('Update to {1}', { 1: offer.version })}
        </Button>
      )}
    </div>
  );
}

/** What the last update check found, when it ran, and whether ALP updates on its own. */
export function UpdateSummary({ check }: { check: McpUpdateCheck }) {
  const t = useTranslation();
  const locale = useLocale();
  const summary = updateSummary(check, locale, t);
  return (
    <div className="flex items-start gap-3 rounded-lg border border-line bg-fill-1 px-3.5 py-3 text-sm">
      <PackageSearch size={16} aria-hidden="true" className="mt-0.5 shrink-0 text-fg-2" />
      <div className="min-w-0 flex-1">
        <p className="text-fg">
          <span className="font-medium">{summary.headline}</span>
          {summary.checkedAt && (
            <>
              {' · '}
              <time dateTime={check.checked_at} className="text-fg-2">{summary.checkedAt}</time>
            </>
          )}
        </p>
        {summary.failures && <p className="mt-0.5 text-caution">{summary.failures}</p>}
        <p className="mt-1 text-xs text-fg-2">
          {summary.automatic} {t('To change this, set auto_update under [tools.mcp] in config.toml.')}
          {summary.minAge && ` ${summary.minAge}`}
        </p>
      </div>
    </div>
  );
}

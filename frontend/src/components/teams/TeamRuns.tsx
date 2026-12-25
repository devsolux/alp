import { useCallback, useEffect, useState } from 'react';
import { Loader2, RefreshCw, Square } from 'lucide-react';
import { useLocale, useTranslation } from '@/lib/i18n';
import { cancelTeamRun, fetchTeamRun, fetchTeamRuns, type TeamRun, type TeamRunDetail } from '@/lib/api';
import { localeTag, relativeTime } from '@/lib/locale';
import { formatTokens } from '@/lib/format';
import { excerpt, pollTeamRun, storedDelegationTree } from '@/lib/team-run';
import { actorText, teamErrorMessage, triggerLabel } from '@/lib/teams';
import { Button } from '@/components/ui/button';
import { Dialog, DialogContent, DialogDescription, DialogTitle } from '@/components/ui/dialog';
import { CopyableId, RunStatusPill } from './TeamParts';
import { DelegationTree } from './DelegationTree';

/** One run of the history: how it ended, what started it, when, and its task. */
export function RunRow({ run, onOpen }: { run: TeamRun; onOpen: (run: TeamRun) => void }) {
  const t = useTranslation();
  const locale = useLocale();
  const started = new Date(run.started_at * 1000);
  return (
    <li>
      <button
        type="button"
        onClick={() => onOpen(run)}
        className="w-full rounded-lg border border-line bg-fill-1 p-3 text-start transition-colors hover:bg-fill-2"
      >
        <span className="flex flex-wrap items-center gap-2">
          <RunStatusPill status={run.status} />
          <span className="text-footnote text-fg-2">{t(triggerLabel(run.trigger))}</span>
          <time dateTime={started.toISOString()} title={started.toLocaleString(localeTag(locale))} className="ms-auto text-footnote text-fg-3">
            {relativeTime(started.getTime(), locale)}
          </time>
        </span>
        <span dir="auto" className="mt-1.5 block text-sm text-fg [overflow-wrap:anywhere]">{excerpt(run.task, 160)}</span>
        <span className="mt-1 block text-footnote text-fg-3">
          {t.plural(run.delegations, '{1} task handed out', '{1} tasks handed out')}
          {' · '}
          {formatTokens(run.tokens_used, locale, t)}
        </span>
      </button>
    </li>
  );
}

/** The team's recent runs. Opening one shows its task, result and delegation tree. */
export function TeamRunsList({
  teamId,
  names,
  refreshKey,
}: {
  teamId: string;
  names: Readonly<Record<string, string>>;
  /** Changes when a run started or ended elsewhere on the page. */
  refreshKey: number;
}) {
  const t = useTranslation();
  const locale = useLocale();
  const [runs, setRuns] = useState<TeamRun[] | null>(null);
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(false);
  const [openRunId, setOpenRunId] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      setRuns(await fetchTeamRuns(teamId));
      setError('');
    } catch (err) {
      setError(teamErrorMessage(err, t, locale));
    } finally {
      setLoading(false);
    }
  }, [locale, t, teamId]);

  useEffect(() => {
    void load();
  }, [load, refreshKey]);

  return (
    <div className="space-y-3">
      <div className="flex items-center justify-between gap-2">
        <p className="text-callout text-fg-2">{t('The most recent runs, newest first.')}</p>
        <Button variant="outline" size="sm" onClick={() => void load()} disabled={loading} focusableWhenDisabled>
          {loading ? <Loader2 aria-hidden="true" className="animate-spin" /> : <RefreshCw aria-hidden="true" />}
          {t('Refresh')}
        </Button>
      </div>
      {error && <p role="alert" className="text-sm text-danger">{error}</p>}
      {runs !== null && runs.length === 0 && (
        <p className="py-6 text-center text-sm text-fg-3">{t('No runs yet. Give the team a task on the Run tab.')}</p>
      )}
      {runs !== null && runs.length > 0 && (
        <ul aria-label={t('Runs')} className="space-y-2">
          {runs.map((run) => <RunRow key={run.id} run={run} onOpen={(item) => setOpenRunId(item.id)} />)}
        </ul>
      )}
      <RunDetailDialog
        runId={openRunId}
        names={names}
        onClose={() => {
          setOpenRunId(null);
          void load();
        }}
      />
    </div>
  );
}

/** A run in full: task, result, reason, budget and every delegation. */
export function RunDetailView({ detail, names }: { detail: TeamRunDetail; names: Readonly<Record<string, string>> }) {
  const t = useTranslation();
  const locale = useLocale();
  const { run, budget } = detail;
  const number = (value: number) => new Intl.NumberFormat(localeTag(locale)).format(value);
  const started = new Date(run.started_at * 1000);
  return (
    <div className="space-y-4 text-sm">
      <div className="flex flex-wrap items-center gap-2">
        <RunStatusPill status={run.status} />
        <span className="text-footnote text-fg-2">{t(triggerLabel(run.trigger))}</span>
        <span className="text-footnote text-fg-3">{actorText(run.actor, t)}</span>
        <time dateTime={started.toISOString()} className="ms-auto text-footnote text-fg-3">{started.toLocaleString(localeTag(locale))}</time>
      </div>
      <section>
        <h3 className="text-xs font-semibold text-fg-2">{t('Task')}</h3>
        <p dir="auto" className="mt-1 whitespace-pre-wrap text-fg [overflow-wrap:anywhere]">{run.task}</p>
      </section>
      {run.reason && (
        <section>
          <h3 className="text-xs font-semibold text-fg-2">{t('Why it ended this way')}</h3>
          <p dir="auto" className="mt-1 text-fg-2 [overflow-wrap:anywhere]">{run.reason}</p>
        </section>
      )}
      <section>
        <h3 className="text-xs font-semibold text-fg-2">{t('Result')}</h3>
        {run.result ? (
          <p dir="auto" className="mt-1 whitespace-pre-wrap text-fg [overflow-wrap:anywhere]">{run.result}</p>
        ) : (
          <p className="mt-1 text-fg-3">{run.status === 'running' ? t('No result yet.') : t('The lead gave no result.')}</p>
        )}
      </section>
      <section>
        <h3 className="text-xs font-semibold text-fg-2">{t('Tokens')}</h3>
        <p className="mt-1 text-fg-2">
          {budget
            ? t('{1} of {2} used, {3} set aside for tasks in progress.', { 1: number(budget.used), 2: number(budget.total), 3: number(budget.reserved) })
            : formatTokens(run.tokens_used, locale, t)}
        </p>
        {budget?.unknown && (
          <p className="mt-1 text-caution">{t('A member’s usage couldn’t be measured, so the run hands out no more tasks.')}</p>
        )}
      </section>
      <section>
        <h3 className="text-xs font-semibold text-fg-2">{t('Tasks handed out')}</h3>
        <div className="mt-2">
          <DelegationTree
            nodes={storedDelegationTree(detail.delegations, names)}
            label={t('Tasks handed out')}
            emptyText={t('No tasks were handed out.')}
          />
        </div>
      </section>
      <section className="space-y-1 text-footnote text-fg-3">
        <p className="flex flex-wrap items-center gap-1.5">{t('Run ID')} <CopyableId value={run.id} label={t('the run ID')} /></p>
        {run.trace_id && (
          <p className="flex flex-wrap items-center gap-1.5">{t('Trace ID')} <CopyableId value={run.trace_id} label={t('the run’s trace ID')} /></p>
        )}
      </section>
    </div>
  );
}

/** The run in a dialog. While it runs, it refreshes every few seconds and can be stopped. */
export function RunDetailDialog({
  runId,
  names,
  onClose,
}: {
  runId: string | null;
  names: Readonly<Record<string, string>>;
  onClose: () => void;
}) {
  const t = useTranslation();
  const locale = useLocale();
  const [detail, setDetail] = useState<TeamRunDetail | null>(null);
  const [error, setError] = useState('');
  const [stopping, setStopping] = useState(false);

  useEffect(() => {
    setDetail(null);
    setError('');
    if (!runId) return;
    const controller = new AbortController();
    fetchTeamRun(runId, controller.signal)
      .then((first) => {
        if (controller.signal.aborted) return;
        setDetail(first);
        if (first.run.status !== 'running') return;
        return pollTeamRun(runId, { fetchRun: fetchTeamRun, signal: controller.signal, onUpdate: setDetail }).then(() => undefined);
      })
      .catch((err) => {
        if (!controller.signal.aborted) setError(teamErrorMessage(err, t, locale));
      });
    return () => controller.abort();
  }, [runId, t, locale]);

  const stop = async () => {
    if (!runId) return;
    setStopping(true);
    try {
      await cancelTeamRun(runId);
    } catch (err) {
      setError(teamErrorMessage(err, t, locale));
    } finally {
      setStopping(false);
    }
  };

  return (
    <Dialog open={runId !== null} onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="max-h-[85vh] overflow-y-auto sm:max-w-2xl">
        <div className="pe-8">
          <DialogTitle>{t('Run details')}</DialogTitle>
          <DialogDescription className="mt-1">
            {t('What the team was asked, what it answered, and every task the lead handed out.')}
          </DialogDescription>
        </div>
        {!detail && !error && (
          <p role="status" className="flex items-center gap-2 text-sm text-fg-2">
            <Loader2 size={14} aria-hidden="true" className="animate-spin" />
            {t('Loading the run…')}
          </p>
        )}
        {error && <p role="alert" className="text-sm text-danger">{error}</p>}
        {detail && <RunDetailView detail={detail} names={names} />}
        {detail?.run.status === 'running' && detail.run.active && (
          <div className="flex justify-end">
            <Button variant="destructive" onClick={() => void stop()} disabled={stopping} focusableWhenDisabled>
              {stopping ? <Loader2 aria-hidden="true" className="animate-spin" /> : <Square aria-hidden="true" />}
              {t('Stop Run')}
            </Button>
          </div>
        )}
      </DialogContent>
    </Dialog>
  );
}

import { useCallback, useEffect, useId, useReducer, useRef, useState } from 'react';
import { Link } from 'react-router';
import { Loader2, Play, Square, Timer } from 'lucide-react';
import { useLocale, useTranslation } from '@/lib/i18n';
import {
  fetchTeamRun,
  startTeamRun,
  streamTeamRun,
  type Team,
  type TeamRun,
  type TeamRunDetail,
} from '@/lib/api';
import { OPERATOR_SETTINGS_PATH, type OperatorAccess } from '@/lib/operator-access';
import { formatTokens } from '@/lib/format';
import {
  delegationStatusLabel,
  flattenDelegations,
  INITIAL_TEAM_RUN,
  liveDelegationTree,
  placeApprovals,
  pollTeamRun,
  runStatusLabel,
  storedDelegationTree,
  teamRunReducer,
  type DelegationNode,
  type TeamRunEvent,
  type TeamRunLive,
} from '@/lib/team-run';
import {
  startMayHaveRun,
  submissionKey,
  TEAM_TASK_MAX,
  teamErrorMessage,
  type SubmissionKey,
} from '@/lib/teams';
import type { Translate } from '@/lib/locale';
import { Button } from '@/components/ui/button';
import { Notice } from '@/components/mcp/McpParts';
import { ApprovalCard } from '@/components/Chat/ApprovalCard';
import { CopyableId, LINK, RunStatusPill } from './TeamParts';
import { DelegationTree } from './DelegationTree';
import { TEXTAREA_CLASS } from './TeamForm';

/** Why guarded actions won't be done in this tab's runs. Nothing when the operator is signed in. */
export function RunApprovalNotice({ operator }: { operator: OperatorAccess }) {
  const t = useTranslation();
  if (operator === 'signed-in' || operator === 'checking') return null;
  return (
    <Notice tone="caution" title={t('Nobody can approve actions in this run')}>
      <p className="mt-0.5">
        {t('Without the operator session, a member’s guarded action, such as sending or changing data in a service, is not done. The run then ends “Review needed” and lists what needs approval.')}
      </p>
      {operator === 'signed-out' && (
        <p className="mt-1">
          <Link to={OPERATOR_SETTINGS_PATH} className={LINK}>{t('Sign In in Settings')}</Link>
        </p>
      )}
    </Notice>
  );
}

/** What the live region says about the latest delegation, or ''. */
export function delegationAnnouncement(state: Pick<TeamRunLive, 'latest' | 'delegations'>, t: Translate): string {
  const latest = state.latest;
  if (!latest) return '';
  const item = state.delegations[latest.id];
  if (!item) return '';
  return latest.kind === 'start'
    ? t('{1} started a task.', { 1: item.agentName })
    : t('{1}: {2}.', { 1: item.agentName, 2: t(delegationStatusLabel(item.status)) });
}

/** How the panel's last run is going. */
type RunView =
  | { kind: 'idle' }
  | { kind: 'stream'; stopped: boolean; closed: boolean }
  | { kind: 'background'; run: TeamRun; detail: TeamRunDetail | null; existing: boolean; polling: boolean; error: string };

function RunSummary({
  status,
  reason,
  tokens,
  delegations,
  traceId,
  result,
}: {
  status: string;
  reason: string;
  tokens: number | null;
  delegations: number | null;
  traceId: string;
  result: string;
}) {
  const t = useTranslation();
  const locale = useLocale();
  return (
    <div className="space-y-2 rounded-lg border border-line bg-elevated p-3 text-sm">
      <div className="flex flex-wrap items-center gap-2">
        <RunStatusPill status={status} />
        {tokens !== null && <span className="text-footnote text-fg-3 tabular-nums">{formatTokens(tokens, locale, t)}</span>}
        {delegations !== null && (
          <span className="text-footnote text-fg-3">{t.plural(delegations, '{1} task handed out', '{1} tasks handed out')}</span>
        )}
      </div>
      {reason && <p dir="auto" className="text-callout text-fg-2 [overflow-wrap:anywhere]">{reason}</p>}
      {result && (
        <div>
          <h4 className="text-xs font-semibold text-fg-2">{t('Result')}</h4>
          <p dir="auto" className="mt-1 whitespace-pre-wrap text-sm text-fg [overflow-wrap:anywhere]">{result}</p>
        </div>
      )}
      {traceId && (
        <p className="flex flex-wrap items-center gap-1.5 text-footnote text-fg-3">
          {t('Trace ID')}
          <CopyableId value={traceId} label={t('the run’s trace ID')} />
        </p>
      )}
    </div>
  );
}

/**
 * Runs the team. A streamed run shows the tasks the lead hands out as they
 * start and end, and approval cards for members' guarded actions; closing
 * the page stops it. A background run keeps going on the server and is
 * checked every few seconds.
 */
export function TeamRunPanel({
  team,
  names,
  operator,
  onRunsChanged,
}: {
  team: Team;
  /** Agent names by ID, for stored delegations. */
  names: Readonly<Record<string, string>>;
  operator: OperatorAccess;
  /** A run started or ended: the history is out of date. */
  onRunsChanged: () => void;
}) {
  const t = useTranslation();
  const locale = useLocale();
  const base = useId().replace(/:/g, '');
  const [task, setTask] = useState('');
  const [taskProblem, setTaskProblem] = useState('');
  const [busy, setBusy] = useState(false);
  const [startError, setStartError] = useState('');
  const [view, setView] = useState<RunView>({ kind: 'idle' });
  const [live, dispatch] = useReducer(teamRunReducer, INITIAL_TEAM_RUN);
  const busyRef = useRef(false);
  const endedRef = useRef(false);
  const pending = useRef<SubmissionKey | null>(null);
  const streamAbort = useRef<AbortController | null>(null);
  const pollAbort = useRef<AbortController | null>(null);

  // Leaving the page closes the stream, which cancels the run, and stops polling.
  useEffect(() => () => {
    streamAbort.current?.abort();
    pollAbort.current?.abort();
  }, []);

  /**
   * One key per submission: a second click while the first is in flight reuses
   * it, and so does a retry of a background start whose answer never arrived,
   * so the server returns the run it may already have started.
   */
  const keyFor = (text: string): string => {
    pending.current = submissionKey(pending.current, text);
    return pending.current.key;
  };

  const poll = useCallback((run: TeamRun, existing: boolean) => {
    pollAbort.current?.abort();
    const controller = new AbortController();
    pollAbort.current = controller;
    setView({ kind: 'background', run, detail: null, existing, polling: run.status === 'running', error: '' });
    if (run.status !== 'running') return;
    pollTeamRun(run.id, {
      fetchRun: fetchTeamRun,
      signal: controller.signal,
      onUpdate: (detail) => setView((state) => (state.kind === 'background' ? { ...state, run: detail.run, detail } : state)),
    })
      .then(() => {
        setView((state) => (state.kind === 'background' ? { ...state, polling: false } : state));
        onRunsChanged();
      })
      .catch((error) => {
        if (controller.signal.aborted) return;
        setView((state) => (state.kind === 'background' ? { ...state, polling: false, error: teamErrorMessage(error, t, locale) } : state));
      });
  }, [locale, onRunsChanged, t]);

  const checkTask = (): string | null => {
    const text = task.trim();
    if (!text) {
      setTaskProblem(t('Enter a task for the team.'));
      document.getElementById(`${base}-task`)?.focus();
      return null;
    }
    setTaskProblem('');
    return text;
  };

  const runStreamed = async () => {
    if (busyRef.current) return;
    const text = checkTask();
    if (text === null) return;
    busyRef.current = true;
    endedRef.current = false;
    const key = keyFor(text);
    pollAbort.current?.abort();
    const controller = new AbortController();
    streamAbort.current = controller;
    dispatch({ type: 'reset' });
    setBusy(true);
    setStartError('');
    setView({ kind: 'stream', stopped: false, closed: false });
    try {
      const started = await streamTeamRun(team.id, text, {
        signal: controller.signal,
        idempotencyKey: key,
        onEvent: (event: TeamRunEvent) => {
          if (event.type === 'done' || event.type === 'error' || event.type === 'team_run_end') endedRef.current = true;
          dispatch(event);
        },
      });
      if (started.existing && started.run) poll(started.run, true);
      else if (!endedRef.current) setView({ kind: 'stream', stopped: false, closed: true });
    } catch (error) {
      if (controller.signal.aborted) setView({ kind: 'stream', stopped: true, closed: false });
      else {
        setView({ kind: 'idle' });
        setStartError(teamErrorMessage(error, t, locale));
      }
    } finally {
      busyRef.current = false;
      pending.current = null;
      streamAbort.current = null;
      setBusy(false);
      onRunsChanged();
    }
  };

  const runInBackground = async () => {
    if (busyRef.current) return;
    const text = checkTask();
    if (text === null) return;
    busyRef.current = true;
    const key = keyFor(text);
    let unanswered = false;
    setBusy(true);
    setStartError('');
    try {
      const started = await startTeamRun(team.id, text, key);
      if (started.run) poll(started.run, started.existing);
      onRunsChanged();
    } catch (error) {
      unanswered = startMayHaveRun(error);
      setStartError(teamErrorMessage(error, t, locale));
    } finally {
      busyRef.current = false;
      if (!unanswered) pending.current = null;
      setBusy(false);
    }
  };

  const streaming = view.kind === 'stream' && busy;
  const finalStatus = live.status;
  const ended = (status: string) => t('The run ended: {1}.', { 1: t(runStatusLabel(status)) });
  // One live region for the whole panel, present from the start, so screen readers hear each change once.
  const announcement = view.kind === 'stream'
    ? view.stopped
      ? t('You stopped the run. Tasks already handed out may still finish.')
      : finalStatus
        ? ended(finalStatus)
        : delegationAnnouncement(live, t)
    : view.kind === 'background'
      ? view.run.status !== 'running'
        ? ended(view.run.status)
        : view.polling
          ? t('Running in the background. ALP checks on it every few seconds.')
          : t('Still running. Check Runs later for the result.')
      : '';
  const tree: DelegationNode[] = live.detail
    ? storedDelegationTree(live.detail.delegations, { ...names, ...agentNamesOf(live) })
    : liveDelegationTree(live);
  // Each member's requests show in its task; the lead's own stay above the tree.
  const approvals = placeApprovals(live, new Set(flattenDelegations(tree).map((node) => node.id)));
  const approvalsLive = streaming && !live.ended;
  const runnable = team.status === 'active';

  return (
    <div className="space-y-4">
      <RunApprovalNotice operator={operator} />
      {!runnable && (
        <Notice tone="neutral" title={t('This team doesn’t run now')}>
          <p className="mt-0.5">
            {team.status === 'paused' ? t('Resume the team to run it.') : t('An archived team doesn’t run.')}
          </p>
        </Notice>
      )}

      <form
        noValidate
        onSubmit={(event) => {
          event.preventDefault();
          void runStreamed();
        }}
        className="space-y-2"
      >
        <label htmlFor={`${base}-task`} className="text-sm font-medium text-fg">{t('Task')}</label>
        <textarea
          id={`${base}-task`}
          value={task}
          rows={4}
          maxLength={TEAM_TASK_MAX}
          dir="auto"
          disabled={!runnable}
          onChange={(event) => setTask(event.target.value)}
          aria-invalid={taskProblem ? true : undefined}
          aria-describedby={taskProblem ? `${base}-task-problem ${base}-task-hint` : `${base}-task-hint`}
          className={TEXTAREA_CLASS}
        />
        {taskProblem && <p id={`${base}-task-problem`} className="text-footnote text-danger">{taskProblem}</p>}
        <p id={`${base}-task-hint`} className="text-footnote text-fg-3">
          {t('What the lead should get done. It decides which members to ask. A run you watch here stops if you leave the page; a background run keeps going.')}
        </p>
        <div className="flex flex-wrap items-center gap-2">
          {streaming ? (
            <Button type="button" variant="destructive" onClick={() => streamAbort.current?.abort()}>
              <Square aria-hidden="true" />
              {t('Stop')}
            </Button>
          ) : (
            <Button type="submit" disabled={busy || !runnable} focusableWhenDisabled>
              {busy ? <Loader2 aria-hidden="true" className="animate-spin" /> : <Play aria-hidden="true" />}
              {t('Run')}
            </Button>
          )}
          <Button type="button" variant="outline" disabled={busy || !runnable} focusableWhenDisabled onClick={() => void runInBackground()}>
            <Timer aria-hidden="true" />
            {t('Run in Background')}
          </Button>
        </div>
      </form>

      {startError && <p role="alert" className="text-sm text-danger">{startError}</p>}
      <p role="status" className="sr-only">{announcement}</p>

      {view.kind === 'stream' && (
        <section aria-labelledby={`${base}-live-heading`} aria-busy={streaming} className="space-y-3">
          <h3 id={`${base}-live-heading`} className="text-sm font-semibold text-fg">{t('This run')}</h3>
          {streaming && !live.ended && (
            <p className="flex flex-wrap items-center gap-2 text-callout text-fg-2">
              <Loader2 size={14} aria-hidden="true" className="animate-spin text-tint" />
              {t('Running…')}
              {live.runningTools > 0 && live.lastTool && (
                <span className="text-fg-3">{t('Using {1}', { 1: live.lastTool })}</span>
              )}
            </p>
          )}
          {approvals.run.length > 0 && (
            <div className="space-y-2">
              {approvals.run.map((approval) => (
                <ApprovalCard key={approval.id} approval={approval} live={approvalsLive} />
              ))}
            </div>
          )}
          <DelegationTree
            nodes={tree}
            label={t('Tasks handed out')}
            emptyText={streaming ? t('The lead is planning the work…') : t('No tasks were handed out.')}
            approvals={{ byDelegation: approvals.byDelegation, live: approvalsLive }}
          />
          {live.error !== null && <p role="alert" className="text-sm text-danger" dir="auto">{live.error || t('The run failed.')}</p>}
          {view.stopped && <p className="text-sm text-fg-2">{t('You stopped the run. Tasks already handed out may still finish.')}</p>}
          {view.closed && (
            <p role="alert" className="text-sm text-caution">
              {t('The connection to the run closed before it finished, so the run was cancelled. Check Runs for what it got done.')}
            </p>
          )}
          {finalStatus && (
            <RunSummary
              status={finalStatus}
              reason={live.reason}
              tokens={live.tokens}
              delegations={live.delegationCount}
              traceId={live.detail?.run.trace_id ?? ''}
              result={live.detail?.run.result ?? ''}
            />
          )}
        </section>
      )}

      {view.kind === 'background' && (
        <section aria-labelledby={`${base}-bg-heading`} aria-busy={view.polling} className="space-y-3">
          <h3 id={`${base}-bg-heading`} className="text-sm font-semibold text-fg">{t('Background run')}</h3>
          {view.existing && <p className="text-callout text-fg-2">{t('This run had already started. Showing it.')}</p>}
          {view.run.status === 'running' ? (
            <p className="flex items-center gap-2 text-callout text-fg-2">
              {view.polling && <Loader2 size={14} aria-hidden="true" className="animate-spin text-tint" />}
              {view.polling
                ? t('Running in the background. ALP checks on it every few seconds.')
                : t('Still running. Check Runs later for the result.')}
            </p>
          ) : (
            <RunSummary
              status={view.run.status}
              reason={view.run.reason}
              tokens={view.run.tokens_used}
              delegations={view.run.delegations}
              traceId={view.run.trace_id}
              result={view.run.result}
            />
          )}
          {view.error && <p role="alert" className="text-sm text-danger">{view.error}</p>}
          {view.detail && (
            <DelegationTree
              nodes={storedDelegationTree(view.detail.delegations, names)}
              label={t('Tasks handed out')}
              emptyText={view.run.status === 'running' ? t('The lead is planning the work…') : t('No tasks were handed out.')}
            />
          )}
        </section>
      )}
    </div>
  );
}

/** Agent names the stream told about, for the stored tree of a linked team's members. */
function agentNamesOf(live: TeamRunLive): Record<string, string> {
  const out: Record<string, string> = {};
  for (const item of Object.values(live.delegations)) out[item.agentId] = item.agentName;
  return out;
}

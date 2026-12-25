import { useCallback, useEffect, useId, useMemo, useRef, useState, type KeyboardEvent, type ReactNode } from 'react';
import { Link } from 'react-router';
import {
  Archive,
  ChevronLeft,
  Download,
  FileUp,
  History,
  LayoutList,
  Loader2,
  Pause,
  Pencil,
  Play,
  Plus,
  RefreshCw,
  Users,
} from 'lucide-react';
import { toast } from 'sonner';
import { LocalizedText, useLocale, useTranslation } from '@/lib/i18n';
import {
  ApiError,
  exportTeam,
  fetchManagedAgents,
  fetchTeam,
  fetchTeams,
  TEAM_RUN_LIMITS,
  type ManagedAgent,
  type Team,
  type TeamDetail,
  type TeamList,
  type TeamListEntry,
  type TeamPlan,
  type TeamStatus,
} from '@/lib/api';
import { localeDirection, localeTag, relativeTime } from '@/lib/locale';
import { saveTextFile } from '@/lib/download';
import {
  actorText,
  createTeamRequest,
  isEmptyUpdate,
  RUN_LIMIT_LABELS,
  scheduleText,
  tabForKey,
  teamErrorMessage,
  teamFileName,
  teamUpdateRequest,
  type TeamFormState,
} from '@/lib/teams';
import { excerpt } from '@/lib/team-run';
import { Button } from '@/components/ui/button';
import { Notice } from '@/components/mcp/McpParts';
import { Switch } from '@/components/settings/controls';
import { usePlanReview } from '@/components/agents/PlanReview';
import { LINK, RunScopeView, TeamStatusPill } from '@/components/teams/TeamParts';
import { TeamFormDialog } from '@/components/teams/TeamForm';
import { TeamImportDialog } from '@/components/teams/TeamImportDialog';
import { TeamRunPanel } from '@/components/teams/TeamRunPanel';
import { useOperatorAccess, type OperatorAccess } from '@/lib/operator-access';
import { OperatorChangesNotice } from '@/components/operator/OperatorNotice';
import { TeamRunsList } from '@/components/teams/TeamRuns';
import { createTeamChange, editTeamChange, teamStatusChange } from '@/components/teams/team-changes';

const INSET_FOCUS = 'focus-visible:outline-offset-[-2px]';

export type TeamsLoad =
  | { kind: 'loading' }
  | { kind: 'error'; message: string; disabled: boolean }
  | { kind: 'ready'; list: TeamList };

// ---------------------------------------------------------------------------
// List
// ---------------------------------------------------------------------------

export function TeamCard({ team, onOpen }: { team: TeamListEntry; onOpen: (team: TeamListEntry) => void }) {
  const t = useTranslation();
  const lead = team.agents[team.lead_agent_id] ?? team.lead_agent_id;
  const members = team.members.filter((member) => member.agent_id !== team.lead_agent_id).length;
  return (
    <li>
      <button
        type="button"
        onClick={() => onOpen(team)}
        className="flex h-full w-full flex-col gap-1.5 rounded-lg border border-line bg-fill-1 p-4 text-start transition-colors hover:border-line-strong hover:bg-fill-2"
      >
        <span className="flex w-full items-center gap-2">
          <Users size={16} aria-hidden="true" className="shrink-0 text-agent" />
          <span className="min-w-0 flex-1 truncate font-medium text-fg"><bdi>{team.name}</bdi></span>
          <TeamStatusPill status={team.status} />
        </span>
        {team.description && (
          <span dir="auto" className="line-clamp-2 text-callout text-fg-2">{excerpt(team.description, 160)}</span>
        )}
        <span className="text-callout text-fg-2">
          <LocalizedText message="Lead: {name}" slots={{ name: <bdi>{lead}</bdi> }} />
        </span>
        <span className="text-footnote text-fg-3">
          {t.plural(members, '{1} member', '{1} members')}
          {' · '}
          {scheduleText(team.schedule, t)}
        </span>
      </button>
    </li>
  );
}

/** The list of teams, the archived toggle, and the empty state with its two actions. */
export function TeamsListView({
  load,
  agentCount,
  showArchived,
  onShowArchived,
  onCreate,
  onImport,
  onOpen,
  onRetry,
  operator,
}: {
  load: TeamsLoad;
  /** Managed agents that can join a team. */
  agentCount: number;
  showArchived: boolean;
  onShowArchived: (show: boolean) => void;
  onCreate: () => void;
  onImport: () => void;
  onOpen: (team: TeamListEntry) => void;
  onRetry: () => void;
  /** Creating and changing teams needs the operator session. */
  operator: OperatorAccess;
}) {
  const t = useTranslation();
  const switchId = useId();
  const teams = load.kind === 'ready' ? load.list.teams : [];
  const disabled = load.kind === 'error' && load.disabled;
  // Nothing could be saved on a server without operator sessions.
  const locked = disabled || operator === 'unavailable';
  const actions = (
    <div className="flex flex-wrap items-center gap-2">
      <Button variant="outline" onClick={onImport} disabled={locked} focusableWhenDisabled>
        <FileUp aria-hidden="true" />
        {t('Import Template')}
      </Button>
      <Button onClick={onCreate} disabled={locked || agentCount === 0} focusableWhenDisabled>
        <Plus aria-hidden="true" />
        {t('Create Team')}
      </Button>
    </div>
  );
  return (
    <div className="flex-1 overflow-y-auto px-6 py-10">
      <div className="mx-auto max-w-5xl">
        <header className="mb-6">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <h1 className="text-lg font-semibold text-fg">{t('Teams')}</h1>
            {teams.length > 0 && actions}
          </div>
          <p className="mt-2 max-w-2xl text-sm text-fg-2">
            {t('A team is a lead agent and the agents it hands parts of a task to, each with only the tools you choose.')}
          </p>
          {!disabled && (
            <div className="mt-3 flex items-center gap-2">
              <Switch id={switchId} checked={showArchived} onCheckedChange={onShowArchived} />
              <label htmlFor={switchId} className="text-callout text-fg-2">{t('Show archived teams')}</label>
            </div>
          )}
        </header>

        {!disabled && (
          <div className="mb-6">
            <OperatorChangesNotice
              operator={operator}
              signInTitle={t('Sign in as the operator to change teams')}
              signInText={t('Creating, importing, editing, pausing and archiving teams needs the operator session. You can still view teams and run them.')}
              unavailableTitle={t('Teams can’t be changed from here')}
              unavailableText={t('This server doesn’t offer operator sessions. You can view and run teams; create and change them with the alp team commands on the server.')}
            />
          </div>
        )}

        {load.kind === 'loading' && (
          <p role="status" className="flex items-center gap-2 text-sm text-fg-3">
            <Loader2 size={14} aria-hidden="true" className="animate-spin" />
            {t('Loading teams…')}
          </p>
        )}

        {load.kind === 'error' && (
          disabled ? (
            <Notice tone="neutral" title={t('Teams are turned off')}>
              <p className="mt-0.5">{load.message}</p>
            </Notice>
          ) : (
            <div role="alert" className="space-y-2">
              <p className="text-sm text-danger">{load.message}</p>
              <Button variant="outline" size="sm" onClick={onRetry}>
                <RefreshCw aria-hidden="true" />
                {t('Try Again')}
              </Button>
            </div>
          )
        )}

        {load.kind === 'ready' && teams.length > 0 && (
          <ul aria-label={t('Teams')} className="grid grid-cols-[repeat(auto-fill,minmax(260px,1fr))] gap-3">
            {teams.map((team) => <TeamCard key={team.id} team={team} onOpen={onOpen} />)}
          </ul>
        )}

        {load.kind === 'ready' && teams.length === 0 && (
          <div className="py-16 text-center">
            <Users size={48} aria-hidden="true" className="mx-auto mb-4 text-fg-3" />
            <h2 className="mb-2 font-medium text-fg-2">{showArchived ? t('No teams') : t('No teams yet')}</h2>
            <p className="mx-auto mb-6 max-w-md text-sm text-fg-3">
              {t('Give a team one task, and its lead splits the work among agents that each use only the tools you allow.')}
            </p>
            <div className="flex justify-center">{actions}</div>
            {agentCount === 0 && (
              <p className="mt-4 text-sm text-fg-3">
                {t('A team is made of agents, and there are none yet.')}{' '}
                <Link to="/agents" className={LINK}>{t('Create an agent')}</Link>
              </p>
            )}
          </div>
        )}
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Detail
// ---------------------------------------------------------------------------

export type TeamTab = 'overview' | 'run' | 'runs' | 'history';

export const TEAM_TABS: readonly { id: TeamTab; label: string; icon: typeof Users }[] = [
  { id: 'overview', label: 'Overview', icon: Users },
  { id: 'run', label: 'Run', icon: Play },
  { id: 'runs', label: 'Runs', icon: LayoutList },
  { id: 'history', label: 'Changes', icon: History },
];

function TeamTabList({ base, active, onChange }: { base: string; active: TeamTab; onChange: (tab: TeamTab) => void }) {
  const t = useTranslation();
  const direction = localeDirection(useLocale());
  const ids = TEAM_TABS.map((tab) => tab.id);
  const onKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    const next = tabForKey(event.key, ids, active, direction);
    if (next === null) return;
    event.preventDefault();
    onChange(next);
    document.getElementById(`${base}-tab-${next}`)?.focus();
  };
  return (
    <div role="tablist" aria-label={t('Team sections')} onKeyDown={onKeyDown} className="mb-6 flex gap-1 overflow-x-auto rounded-lg bg-fill-1 p-1">
      {TEAM_TABS.map(({ id, label, icon: Icon }) => {
        const selected = id === active;
        return (
          <button
            key={id}
            id={`${base}-tab-${id}`}
            type="button"
            role="tab"
            aria-selected={selected}
            aria-controls={`${base}-panel-${id}`}
            tabIndex={selected ? 0 : -1}
            onClick={() => onChange(id)}
            className={`flex shrink-0 items-center gap-1.5 whitespace-nowrap rounded-md px-3 py-2 text-xs transition-colors ${INSET_FOCUS} ${
              selected ? 'bg-canvas font-medium text-fg shadow-sm' : 'text-fg-2 hover:bg-fill-2 hover:text-fg'
            }`}
          >
            <Icon size={13} aria-hidden="true" />
            {t(label)}
          </button>
        );
      })}
    </div>
  );
}

function Fact({ term, children }: { term: string; children: ReactNode }) {
  return (
    <>
      <dt className="text-fg-3">{term}</dt>
      <dd className="min-w-0 text-fg [overflow-wrap:anywhere]">{children}</dd>
    </>
  );
}

/** The team's settings, effective limits and run scope. */
export function TeamOverview({ detail }: { detail: TeamDetail }) {
  const t = useTranslation();
  const locale = useLocale();
  const { team } = detail;
  const number = (value: number) => new Intl.NumberFormat(localeTag(locale)).format(value);
  const lead = detail.agents[team.lead_agent_id] ?? team.lead_agent_id;
  return (
    <div className="space-y-6">
      {team.description && <p dir="auto" className="text-sm text-fg-2">{team.description}</p>}
      <section aria-labelledby="team-settings-heading" className="space-y-2">
        <h2 id="team-settings-heading" className="text-sm font-semibold text-fg">{t('Settings')}</h2>
        <dl className="grid grid-cols-[minmax(0,max-content)_minmax(0,1fr)] gap-x-4 gap-y-2 rounded-lg border border-line bg-fill-1 p-3 text-sm">
          <Fact term={t('Lead')}><bdi>{lead}</bdi></Fact>
          <Fact term={t('Schedule')}>
            <span dir="auto">{scheduleText(team.schedule, t)}</span>
            {team.schedule.type !== 'manual' && team.schedule.task && (
              <span dir="auto" className="mt-0.5 block text-callout text-fg-2">{t('Task: {1}', { 1: excerpt(team.schedule.task, 200) })}</span>
            )}
          </Fact>
          <Fact term={t('Remote models')}>
            {team.settings.allow_remote_models
              ? t('Allowed: delegated text can go to a cloud provider')
              : t('Not allowed: members on a cloud model can’t take tasks')}
          </Fact>
          {team.settings.instructions && (
            <Fact term={t('Instructions for the lead')}>
              <span dir="auto" className="whitespace-pre-wrap">{team.settings.instructions}</span>
            </Fact>
          )}
        </dl>
      </section>
      <section aria-labelledby="team-limits-heading" className="space-y-2">
        <h2 id="team-limits-heading" className="text-sm font-semibold text-fg">{t('Limits for each run')}</h2>
        <dl className="grid grid-cols-[minmax(0,max-content)_minmax(0,1fr)] gap-x-4 gap-y-2 rounded-lg border border-line bg-fill-1 p-3 text-sm">
          {TEAM_RUN_LIMITS.map((key) => (
            <Fact key={key} term={t(RUN_LIMIT_LABELS[key])}>
              <span className="tabular-nums">{number(detail.limits[key])}</span>
              {typeof team.settings[key] === 'number' && (
                <span className="ms-2 text-footnote text-fg-3">{t('set for this team')}</span>
              )}
            </Fact>
          ))}
        </dl>
      </section>
      <RunScopeView scope={detail.scope} headingLevel={2} />
    </div>
  );
}

/** Who changed the team and what, newest first, and the members changes removed. */
export function TeamChanges({ detail }: { detail: TeamDetail }) {
  const t = useTranslation();
  const locale = useLocale();
  const removed = detail.history.filter((member) => !member.active);
  return (
    <div className="space-y-6">
      <section aria-labelledby="team-revisions-heading" className="space-y-2">
        <h2 id="team-revisions-heading" className="text-sm font-semibold text-fg">{t('Change log')}</h2>
        {detail.revisions.length === 0 ? (
          <p className="text-sm text-fg-3">{t('No changes recorded yet.')}</p>
        ) : (
          <ol className="space-y-2">
            {detail.revisions.map((revision) => {
              const when = new Date(revision.created_at * 1000);
              return (
                <li key={revision.revision} className="rounded-lg border border-line bg-fill-1 p-3 text-sm">
                  <p className="flex flex-wrap items-center gap-x-2 gap-y-0.5">
                    <span className="font-medium text-fg">{t('Revision {1}', { 1: revision.revision })}</span>
                    <span className="text-footnote text-fg-2">{actorText(revision.actor, t)}</span>
                    <time dateTime={when.toISOString()} title={when.toLocaleString(localeTag(locale))} className="ms-auto text-footnote text-fg-3">
                      {relativeTime(when.getTime(), locale)}
                    </time>
                  </p>
                  {revision.changes.length > 0 && (
                    <ul className="mt-1.5 list-disc space-y-0.5 ps-5 text-callout text-fg-2">
                      {revision.changes.map((line, index) => <li key={index} dir="auto" className="[overflow-wrap:anywhere]">{line}</li>)}
                    </ul>
                  )}
                </li>
              );
            })}
          </ol>
        )}
      </section>
      <section aria-labelledby="team-removed-heading" className="space-y-2">
        <h2 id="team-removed-heading" className="text-sm font-semibold text-fg">{t('Removed members')}</h2>
        {removed.length === 0 ? (
          <p className="text-sm text-fg-3">{t('No member has been removed.')}</p>
        ) : (
          <ul className="flex flex-wrap gap-2">
            {removed.map((member) => (
              <li key={member.agent_id} className="rounded-full bg-fill-2 px-2.5 py-1 text-callout text-fg-2">
                <bdi>{detail.agents[member.agent_id] ?? member.agent_id}</bdi>
              </li>
            ))}
          </ul>
        )}
      </section>
    </div>
  );
}

function TeamDetailPanel({
  teamId,
  version,
  agentNames,
  operator,
  onBack,
  onEdit,
  onStatus,
  onLoaded,
}: {
  teamId: string;
  /** Changes when the team changed and should load again. */
  version: number;
  agentNames: Readonly<Record<string, string>>;
  operator: OperatorAccess;
  onBack: () => void;
  onEdit: (team: Team) => void;
  onStatus: (team: Team, status: TeamStatus) => void;
  onLoaded: (detail: TeamDetail) => void;
}) {
  const t = useTranslation();
  const locale = useLocale();
  const base = useId().replace(/:/g, '');
  const [detail, setDetail] = useState<TeamDetail | null>(null);
  const [error, setError] = useState('');
  const [tab, setTab] = useState<TeamTab>('overview');
  const [runsKey, setRunsKey] = useState(0);
  const [exporting, setExporting] = useState(false);

  useEffect(() => {
    let cancelled = false;
    fetchTeam(teamId)
      .then((next) => {
        if (cancelled) return;
        setDetail(next);
        setError('');
        onLoaded(next);
      })
      .catch((err) => {
        if (!cancelled) setError(teamErrorMessage(err, t, locale));
      });
    return () => {
      cancelled = true;
    };
  }, [teamId, version, t, locale, onLoaded]);

  const names = useMemo(() => ({ ...agentNames, ...(detail?.agents ?? {}) }), [agentNames, detail]);
  const onRunsChanged = useCallback(() => setRunsKey((key) => key + 1), []);

  const doExport = async (team: Team) => {
    setExporting(true);
    try {
      const text = await exportTeam(team.id);
      const file = teamFileName(team.name);
      if (await saveTextFile(file, text, 'application/toml')) toast.success(t('Saved {1}', { 1: file }));
    } catch (err) {
      toast.error(t('Couldn’t export the team'), { description: teamErrorMessage(err, t, locale) });
    } finally {
      setExporting(false);
    }
  };

  const back = (
    <Button variant="ghost" size="sm" onClick={onBack} aria-label={t('Back to Teams')} className="mb-4 -ms-2 gap-1">
      <ChevronLeft aria-hidden="true" className="size-4 rtl:-scale-x-100" />
      {t('Teams')}
    </Button>
  );

  if (!detail) {
    return (
      <div className="flex-1 overflow-y-auto px-6 py-10">
        <div className="mx-auto max-w-5xl">
          {back}
          {error ? (
            <p role="alert" className="text-sm text-danger">{error}</p>
          ) : (
            <p role="status" className="flex items-center gap-2 text-sm text-fg-3">
              <Loader2 size={14} aria-hidden="true" className="animate-spin" />
              {t('Loading the team…')}
            </p>
          )}
        </div>
      </div>
    );
  }

  const { team } = detail;
  const archived = team.status === 'archived';
  return (
    <div className="flex-1 overflow-y-auto px-6 py-10">
      <div className="mx-auto max-w-5xl">
        {back}
        <div className="mb-6 flex flex-wrap items-start justify-between gap-3">
          <div className="min-w-0">
            <h1 className="flex items-center gap-2 text-xl font-semibold text-fg">
              <Users size={22} aria-hidden="true" className="shrink-0 text-agent" />
              <bdi className="min-w-0 truncate">{team.name}</bdi>
            </h1>
            <div className="mt-1 flex flex-wrap items-center gap-2">
              <TeamStatusPill status={team.status} />
              <span className="text-footnote text-fg-3">{t.plural(team.members.length, '{1} agent', '{1} agents')}</span>
            </div>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <Button variant="outline" size="sm" onClick={() => onEdit(team)} disabled={archived}>
              <Pencil aria-hidden="true" />
              {t('Edit')}
            </Button>
            {team.status === 'active' && (
              <Button variant="outline" size="sm" onClick={() => onStatus(team, 'paused')}>
                <Pause aria-hidden="true" />
                {t('Pause')}
              </Button>
            )}
            {team.status === 'paused' && (
              <Button variant="outline" size="sm" onClick={() => onStatus(team, 'active')}>
                <Play aria-hidden="true" />
                {t('Resume')}
              </Button>
            )}
            <Button variant="outline" size="sm" onClick={() => void doExport(team)} disabled={exporting} focusableWhenDisabled>
              {exporting ? <Loader2 aria-hidden="true" className="animate-spin" /> : <Download aria-hidden="true" />}
              {t('Export')}
            </Button>
            {!archived && (
              <Button variant="destructive" size="sm" onClick={() => onStatus(team, 'archived')}>
                <Archive aria-hidden="true" />
                {t('Archive')}
              </Button>
            )}
          </div>
        </div>

        <TeamTabList base={base} active={tab} onChange={setTab} />

        {TEAM_TABS.map(({ id }) => (
          <div
            key={id}
            id={`${base}-panel-${id}`}
            role="tabpanel"
            aria-labelledby={`${base}-tab-${id}`}
            hidden={id !== tab}
            tabIndex={0}
            className={INSET_FOCUS}
          >
            {id === 'overview' && tab === 'overview' && <TeamOverview detail={detail} />}
            {/* The run panel stays mounted, so switching tabs doesn't stop a streamed run. */}
            {id === 'run' && <TeamRunPanel team={team} names={names} operator={operator} onRunsChanged={onRunsChanged} />}
            {id === 'runs' && tab === 'runs' && <TeamRunsList teamId={team.id} names={names} refreshKey={runsKey} />}
            {id === 'history' && tab === 'history' && <TeamChanges detail={detail} />}
          </div>
        ))}
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Page
// ---------------------------------------------------------------------------

export function TeamsPage() {
  const t = useTranslation();
  const locale = useLocale();
  const operator = useOperatorAccess();
  const [load, setLoad] = useState<TeamsLoad>({ kind: 'loading' });
  const [showArchived, setShowArchived] = useState(false);
  const [agents, setAgents] = useState<ManagedAgent[]>([]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [detailVersion, setDetailVersion] = useState(0);
  /** undefined: closed; null: a new team; a team: editing it. */
  const [formTeam, setFormTeam] = useState<Team | null | undefined>(undefined);
  const [importOpen, setImportOpen] = useState(false);
  const loadId = useRef(0);
  const pendingName = useRef('');

  const reload = useCallback(async () => {
    const id = ++loadId.current;
    try {
      const [list, managed] = await Promise.all([
        fetchTeams(showArchived),
        fetchManagedAgents().catch(() => null),
      ]);
      if (id !== loadId.current) return;
      setLoad({ kind: 'ready', list });
      if (managed) setAgents(managed);
    } catch (err) {
      if (id !== loadId.current) return;
      const disabled = err instanceof ApiError && err.code === 'teams_disabled';
      setLoad({ kind: 'error', message: teamErrorMessage(err, t, locale), disabled });
    }
  }, [showArchived, t, locale]);

  useEffect(() => {
    void reload();
  }, [reload]);

  const activeAgents = useMemo(() => agents.filter((agent) => agent.status !== 'archived'), [agents]);
  const agentNames = useMemo(() => Object.fromEntries(agents.map((agent) => [agent.id, agent.name])), [agents]);
  const list = load.kind === 'ready' ? load.list : null;

  const review = usePlanReview<TeamPlan>({
    onApplied: async (plan) => {
      const name = plan.spec?.name ?? pendingName.current;
      const messages: Record<TeamPlan['action'], string> = {
        create: t('Created “{1}”', { 1: name }),
        update: t('Saved “{1}”', { 1: name }),
        pause: t('Paused “{1}”', { 1: name }),
        resume: t('Resumed “{1}”', { 1: name }),
        archive: t('Archived “{1}”', { 1: name }),
      };
      toast.success(messages[plan.action]);
      setFormTeam(undefined);
      if (plan.action === 'create') setSelectedId(plan.team_id);
      if (plan.action === 'archive') setSelectedId(null);
      setDetailVersion((version) => version + 1);
      await reload();
    },
    onConflict: async () => {
      setDetailVersion((version) => version + 1);
      await reload();
    },
  });

  const submitForm = (form: TeamFormState) => {
    pendingName.current = form.name.trim();
    if (formTeam) {
      const update = teamUpdateRequest(formTeam, form);
      if (isEmptyUpdate(update)) {
        toast(t('Nothing changed.'));
        setFormTeam(undefined);
        return;
      }
      review.start(editTeamChange(formTeam, update, t, locale));
    } else {
      review.start(createTeamChange(createTeamRequest(form), t, locale));
    }
  };

  const changeStatus = (team: Team, status: TeamStatus) => {
    pendingName.current = team.name;
    review.start(teamStatusChange(team, status, t, locale));
  };

  // The form keeps the team it was opened with fresh after a conflict reload.
  const onLoaded = useCallback((detail: TeamDetail) => {
    setFormTeam((current) => (current && current.id === detail.team.id ? detail.team : current));
  }, []);

  return (
    <>
      {selectedId ? (
        <TeamDetailPanel
          teamId={selectedId}
          version={detailVersion}
          agentNames={agentNames}
          operator={operator}
          onBack={() => setSelectedId(null)}
          onEdit={(team) => setFormTeam(team)}
          onStatus={changeStatus}
          onLoaded={onLoaded}
        />
      ) : (
        <TeamsListView
          load={load}
          agentCount={activeAgents.length}
          showArchived={showArchived}
          onShowArchived={setShowArchived}
          onCreate={() => setFormTeam(null)}
          onImport={() => setImportOpen(true)}
          onOpen={(team) => setSelectedId(team.id)}
          onRetry={() => void reload()}
          operator={operator}
        />
      )}
      {formTeam !== undefined && (
        <TeamFormDialog
          key={formTeam?.id ?? 'new'}
          team={formTeam}
          agents={activeAgents}
          teams={list?.teams ?? []}
          limits={list?.limits ?? null}
          reviewing={review.state.step !== 'closed'}
          onCancel={() => setFormTeam(undefined)}
          onSubmit={submitForm}
        >
          {review.dialog}
        </TeamFormDialog>
      )}
      <TeamImportDialog
        open={importOpen}
        agents={activeAgents}
        onClose={() => setImportOpen(false)}
        onImported={(team) => {
          setImportOpen(false);
          toast.success(t('Imported “{1}”', { 1: team.name }));
          setSelectedId(team.id);
          void reload();
        }}
      />
      {formTeam === undefined && review.dialog}
    </>
  );
}

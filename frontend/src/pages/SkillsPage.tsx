import { useCallback, useEffect, useId, useRef, useState, type FormEvent, type ReactNode } from 'react';
import { Link, useNavigate } from 'react-router';
import { BookOpen, Download, Loader2, Lock, Pencil, Plus, RefreshCw, Search, Trash2 } from 'lucide-react';
import { toast } from 'sonner';
import { useTranslation } from '@/lib/i18n';
import {
  ApiError,
  fetchOperatorSessionStatus,
  fetchSkill,
  fetchSkills,
  fetchSkillSources,
  refreshSkillCatalog,
  removeSkill,
  searchSkillCatalog,
  type SkillAgentRef,
  type SkillCatalogEntry,
  type SkillCatalogSearch,
  type SkillInstallTarget,
  type SkillList,
  type SkillPackage,
  type SkillRefreshOutcome,
  type SkillSource,
} from '@/lib/api';
import { useOperatorSession } from '@/lib/operator-session';
import { Button } from '@/components/ui/button';
import { ConfirmDialog } from '@/components/ui/confirm-dialog';
import { Input } from '@/components/ui/input';
import { Notice, StatusPill } from '@/components/mcp/McpParts';
import { SkillDetailDialog, SkillEditorDialog, SkillInstallDialog, installResultNotes } from '@/components/skills/SkillDialogs';
import { assignedAgents, skillDescription, skillErrorMessage, skillKindLabel } from '@/components/skills/skills-ui';
import { OPERATOR_SETTINGS_PATH, type OperatorAccess } from '@/lib/operator-access';

const LINK = 'text-tint underline underline-offset-2 hover:text-tint-hover';

export type SkillsLoad = 'loading' | 'error' | 'ready';

/** A failed removal, kept on the skill's card until the next try. */
export interface RemoveFailure {
  skillId: string;
  message: string;
  /** For 409 `assigned`: the agents that still use the skill. */
  agents: SkillAgentRef[];
}

/** The catalog search: what was searched and what came back. */
export interface CatalogState {
  query: string;
  source: string;
  sources: SkillSource[];
  result: SkillCatalogSearch | null;
  searching: boolean;
  refreshing: boolean;
  error: string;
  outcomes: SkillRefreshOutcome[];
}

export const EMPTY_CATALOG: CatalogState = {
  query: '',
  source: '',
  sources: [],
  result: null,
  searching: false,
  refreshing: false,
  error: '',
  outcomes: [],
};

/** Why changes are off and how to turn them on. Nothing when the operator is signed in. */
export function OperatorNotice({ operator }: { operator: OperatorAccess }) {
  const t = useTranslation();
  if (operator === 'signed-in' || operator === 'checking') return null;
  if (operator === 'unavailable') {
    return (
      <Notice tone="neutral" title={t('Skills can’t be changed from here')}>
        <p className="mt-0.5">
          {t('This server doesn’t offer operator sessions. You can browse and search skills; install, write and remove them with the alp skill commands on the server.')}
        </p>
      </Notice>
    );
  }
  return (
    <Notice tone="caution" title={t('Sign in as the operator to change skills')}>
      <p className="mt-0.5">
        {t('Skills change what agents can do, so installing, writing, editing and removing them needs the operator session. You can still browse and search.')}
      </p>
      <p className="mt-1">
        <Link to={OPERATOR_SETTINGS_PATH} className={LINK}>{t('Sign In in Settings')}</Link>
      </p>
    </Notice>
  );
}

/** The sign-in hint inside a dialog whose action needs the operator. */
export function SignInHint({ operator }: { operator: OperatorAccess }) {
  const t = useTranslation();
  if (operator === 'unavailable') return <p>{t('This server doesn’t offer operator sessions, so skills can’t be changed from here.')}</p>;
  return (
    <p className="flex flex-wrap items-center gap-1.5">
      <Lock size={14} aria-hidden="true" />
      {t('Sign in as the operator to do this.')}{' '}
      <Link to={OPERATOR_SETTINGS_PATH} className={LINK}>{t('Sign In in Settings')}</Link>
    </p>
  );
}

function AgentLinks({ agents, onOpenAgent }: { agents: readonly SkillAgentRef[]; onOpenAgent: (agent: SkillAgentRef) => void }) {
  const t = useTranslation();
  return (
    <ul className="inline-flex flex-wrap gap-x-2 gap-y-0.5">
      {agents.map((agent) => (
        <li key={agent.id}>
          <button type="button" onClick={() => onOpenAgent(agent)} aria-label={t('Open {1}’s skills', { 1: agent.name })} className={LINK}>
            <bdi>{agent.name}</bdi>
          </button>
        </li>
      ))}
    </ul>
  );
}

/** One installed package: what it is, whether it can run, who uses it, and its actions. */
export function InstalledSkillCard({
  pkg,
  agents,
  canChange,
  removeFailure,
  onView,
  onEdit,
  onRemove,
  onOpenAgent,
}: {
  pkg: SkillPackage;
  /** Agents that use it; undefined while loading, null when unknown. */
  agents: SkillAgentRef[] | null | undefined;
  canChange: boolean;
  removeFailure: RemoveFailure | null;
  onView: () => void;
  onEdit: () => void;
  onRemove: () => void;
  onOpenAgent: (agent: SkillAgentRef) => void;
}) {
  const t = useTranslation();
  const base = `skill-${useId().replace(/:/g, '')}`;
  return (
    <li aria-labelledby={`${base}-name`} className="rounded-xl border border-line bg-elevated p-4">
      <div className="flex flex-wrap items-start gap-3">
        <span aria-hidden="true" className="flex size-8 shrink-0 items-center justify-center rounded-lg bg-fill-1 text-fg-2">
          <BookOpen size={16} />
        </span>
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-2">
            <h3 id={`${base}-name`} className="text-sm font-semibold text-fg"><bdi>{pkg.name}</bdi></h3>
            <span className="text-xs text-fg-2">{skillKindLabel(pkg.kind, t)}</span>
            {pkg.version && <span className="text-xs text-fg-3">{t('Version {1}', { 1: pkg.version })}</span>}
          </div>
          <p dir="ltr" className="break-all text-start font-mono text-xs text-fg-3">{pkg.id}</p>
          {pkg.description && <p dir="auto" className="mt-1 text-sm text-fg-2">{skillDescription(pkg, t)}</p>}
          <div className="mt-2 flex flex-wrap items-center gap-1.5">
            {pkg.eligible ? (
              <StatusPill tone="positive">{t('Ready to assign')}</StatusPill>
            ) : (
              <StatusPill tone="danger">{t('Can’t run')}</StatusPill>
            )}
            {pkg.has_scripts && <StatusPill tone="neutral">{t('Has scripts')}</StatusPill>}
          </div>
          {pkg.problems.length > 0 && (
            <ul aria-label={t('Problems with this skill')} className="mt-2 list-disc space-y-0.5 ps-5 text-xs text-fg-2">
              {pkg.problems.map((problem, index) => <li key={index} dir="auto">{problem}</li>)}
            </ul>
          )}
          <div className="mt-2 text-xs text-fg-2">
            {agents === undefined ? (
              <span>{t('Checking which agents use it…')}</span>
            ) : agents === null ? null : agents.length === 0 ? (
              <span>{t('No agent uses it.')}</span>
            ) : (
              <span className="inline-flex flex-wrap items-baseline gap-1.5">
                {t('Used by')}
                <AgentLinks agents={agents} onOpenAgent={onOpenAgent} />
              </span>
            )}
          </div>
        </div>
        <div className="flex shrink-0 flex-wrap items-center gap-2">
          <Button variant="outline" size="sm" onClick={onView} aria-label={t('View {1}', { 1: pkg.name })}>{t('View')}</Button>
          {pkg.editable && (
            <Button variant="outline" size="sm" onClick={onEdit} disabled={!canChange} focusableWhenDisabled aria-label={t('Edit {1}', { 1: pkg.name })}>
              <Pencil aria-hidden="true" />
              {t('Edit')}
            </Button>
          )}
          {pkg.removable && (
            <Button
              variant="outline"
              size="sm"
              onClick={onRemove}
              disabled={!canChange}
              focusableWhenDisabled
              aria-label={t('Remove {1}…', { 1: pkg.name })}
              className="text-danger"
            >
              <Trash2 aria-hidden="true" />
              {t('Remove…')}
            </Button>
          )}
        </div>
      </div>
      {removeFailure && (
        <div role="alert" className="mt-3 rounded-lg border border-danger/25 bg-danger/8 px-3 py-2 text-sm">
          <p className="font-medium text-fg">{t('Couldn’t remove {1}', { 1: pkg.name })}</p>
          <p className="text-fg-2">{removeFailure.message}</p>
          {removeFailure.agents.length > 0 && (
            <div className="mt-1 flex flex-wrap items-baseline gap-1.5 text-fg-2">
              {t('Unassign it from:')}
              <AgentLinks agents={removeFailure.agents} onOpenAgent={onOpenAgent} />
            </div>
          )}
        </div>
      )}
    </li>
  );
}

/** One catalog result. */
function CatalogEntryRow({ entry, onInstall }: { entry: SkillCatalogEntry; onInstall: () => void }) {
  const t = useTranslation();
  const base = `catalog-${useId().replace(/:/g, '')}`;
  return (
    <li aria-labelledby={`${base}-name`} className="flex flex-wrap items-start gap-3 rounded-lg border border-line bg-elevated px-3 py-2.5">
      <div className="min-w-0 flex-1">
        <div className="flex flex-wrap items-center gap-2">
          <h3 id={`${base}-name`} className="text-sm font-medium text-fg"><bdi>{entry.name}</bdi></h3>
          <span dir="ltr" className="font-mono text-xs text-fg-3">{entry.source}{entry.category ? `/${entry.category}` : ''}</span>
          {entry.installed && <StatusPill tone="positive">{t('Installed')}</StatusPill>}
        </div>
        {entry.description && <p dir="auto" className="mt-0.5 line-clamp-2 text-xs text-fg-2">{entry.description}</p>}
        {!entry.installable && <p className="mt-0.5 text-xs text-caution">{t('This entry can’t be installed.')}</p>}
      </div>
      <Button
        variant="outline"
        size="sm"
        onClick={onInstall}
        disabled={!entry.installable}
        aria-label={entry.installed ? t('Check {1} for an update…', { 1: entry.name }) : t('Install {1}…', { 1: entry.name })}
      >
        <Download aria-hidden="true" />
        {entry.installed ? t('Check for Update…') : t('Install…')}
      </Button>
    </li>
  );
}

/** Search the saved catalogs and refresh them. Refresh is the only download. */
export function CatalogSection({
  catalog,
  canChange,
  onQueryChange,
  onSourceChange,
  onSearch,
  onRefresh,
  onInstall,
}: {
  catalog: CatalogState;
  canChange: boolean;
  onQueryChange: (query: string) => void;
  onSourceChange: (source: string) => void;
  onSearch: () => void;
  onRefresh: () => void;
  onInstall: (entry: SkillCatalogEntry) => void;
}) {
  const t = useTranslation();
  const base = `skill-catalog-${useId().replace(/:/g, '')}`;
  const result = catalog.result;
  const stale = result?.sources.filter((source) => source.needs_refresh).map((source) => source.source) ?? [];
  const failed = catalog.outcomes.filter((outcome) => outcome.status !== 'refreshed');
  const submit = (event: FormEvent) => {
    event.preventDefault();
    onSearch();
  };

  return (
    <section aria-labelledby={`${base}-heading`} className="space-y-3">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h2 id={`${base}-heading`} className="text-base font-semibold text-fg">{t('Find skills')}</h2>
          <p id={`${base}-network`} className="mt-0.5 max-w-2xl text-sm text-fg-2">
            {t('Search reads the catalogs saved on this computer. Only Refresh Catalogs downloads them from their sources; nothing else on this page goes online.')}
          </p>
        </div>
        <Button
          variant="outline"
          onClick={onRefresh}
          disabled={!canChange || catalog.refreshing || catalog.sources.length === 0}
          focusableWhenDisabled
          aria-describedby={`${base}-network`}
        >
          {catalog.refreshing ? <Loader2 aria-hidden="true" className="animate-spin" /> : <RefreshCw aria-hidden="true" />}
          {catalog.refreshing ? t('Refreshing…') : t('Refresh Catalogs')}
        </Button>
      </div>

      {catalog.sources.length === 0 && (
        <p className="text-sm text-fg-2">{t('No catalog source is set up. Add one under [skills] in config.toml to find skills here.')}</p>
      )}

      <form role="search" aria-label={t('Search the skill catalogs')} onSubmit={submit} className="flex flex-wrap items-end gap-2">
        <div className="min-w-48 flex-1">
          <label htmlFor={`${base}-query`} className="mb-1 block text-xs text-fg-2">{t('Search')}</label>
          <Input
            id={`${base}-query`}
            type="search"
            value={catalog.query}
            placeholder={t('Name, category or description')}
            onChange={(event) => onQueryChange(event.target.value)}
          />
        </div>
        {catalog.sources.length > 1 && (
          <div>
            <label htmlFor={`${base}-source`} className="mb-1 block text-xs text-fg-2">{t('Source')}</label>
            <select
              id={`${base}-source`}
              value={catalog.source}
              onChange={(event) => onSourceChange(event.target.value)}
              className="h-8 rounded-lg border border-line-strong bg-field px-2 text-sm text-fg"
            >
              <option value="">{t('All sources')}</option>
              {catalog.sources.map((source) => <option key={source.id} value={source.id}>{source.id}</option>)}
            </select>
          </div>
        )}
        <Button type="submit" disabled={catalog.searching}>
          {catalog.searching ? <Loader2 aria-hidden="true" className="animate-spin" /> : <Search aria-hidden="true" />}
          {t('Search')}
        </Button>
      </form>

      <div role="status" aria-live="polite" className="space-y-2">
        {catalog.error && <p className="text-sm text-danger">{catalog.error}</p>}
        {failed.length > 0 && (
          <ul aria-label={t('Catalogs that didn’t refresh')} className="space-y-1 text-sm">
            {failed.map((outcome) => (
              <li key={outcome.source} className={outcome.cache_usable ? 'text-caution' : 'text-danger'}>
                {outcome.cache_usable
                  ? t('{1} couldn’t refresh; ALP keeps searching the catalog it saved before.', { 1: outcome.source })
                  : t('{1} couldn’t refresh.', { 1: outcome.source })}{' '}
                {(outcome.error?.message || outcome.message) && <span dir="auto" className="text-fg-2">{outcome.error?.message || outcome.message}</span>}
              </li>
            ))}
          </ul>
        )}
        {stale.length > 0 && (
          <p className="text-sm text-fg-2">
            {t('No catalog is saved yet for {1}. Choose Refresh Catalogs to download it.', { 1: stale.join(', ') })}
          </p>
        )}
        {result && !catalog.searching && (
          result.entries.length === 0 ? (
            <p className="text-sm text-fg-2">{result.query ? t('No skills match “{1}”.', { 1: result.query }) : t('The saved catalogs are empty.')}</p>
          ) : (
            <p className="sr-only">{t.plural(result.entries.length, '{1} skill found.', '{1} skills found.')}</p>
          )
        )}
      </div>

      {result && result.entries.length > 0 && (
        <ul aria-label={t('Catalog results')} className="space-y-2">
          {result.entries.map((entry) => (
            <CatalogEntryRow key={`${entry.source}/${entry.category}/${entry.name}`} entry={entry} onInstall={() => onInstall(entry)} />
          ))}
        </ul>
      )}
      {result?.truncated && (
        <p className="text-xs text-fg-2">{t('Showing the first results. Search for something more specific to see others.')}</p>
      )}
    </section>
  );
}

/** The Skills page without its data loading: every state is a prop. */
export function SkillsPageView({
  load,
  error,
  list,
  agentsBySkill,
  operator,
  filter,
  removeFailure,
  catalog,
  onRetry,
  onFilterChange,
  onCreate,
  onView,
  onEdit,
  onRemove,
  onOpenAgent,
  catalogHandlers,
}: {
  load: SkillsLoad;
  error?: string;
  list: SkillList | null;
  agentsBySkill: Record<string, SkillAgentRef[] | null>;
  operator: OperatorAccess;
  filter: string;
  removeFailure: RemoveFailure | null;
  catalog: CatalogState;
  onRetry: () => void;
  onFilterChange: (filter: string) => void;
  onCreate: () => void;
  onView: (pkg: SkillPackage) => void;
  onEdit: (pkg: SkillPackage) => void;
  onRemove: (pkg: SkillPackage) => void;
  onOpenAgent: (agent: SkillAgentRef) => void;
  catalogHandlers: Omit<Parameters<typeof CatalogSection>[0], 'catalog' | 'canChange'>;
}) {
  const t = useTranslation();
  const base = `skills-${useId().replace(/:/g, '')}`;
  const canChange = operator === 'signed-in';
  const needle = filter.trim().toLowerCase();
  const skills = (list?.skills ?? []).filter(
    (pkg) => !needle || [pkg.name, pkg.id, skillDescription(pkg, t), ...pkg.tags].some((text) => text.toLowerCase().includes(needle)),
  );

  let installed: ReactNode;
  if (load === 'loading') {
    installed = (
      <p role="status" className="flex items-center gap-2 text-sm text-fg-2">
        <Loader2 size={16} aria-hidden="true" className="animate-spin text-tint" />
        {t('Loading skills…')}
      </p>
    );
  } else if (load === 'error' || !list) {
    installed = (
      <div role="alert" className="flex flex-col items-start gap-2 rounded-xl border border-line bg-elevated p-4">
        <p className="text-sm font-medium text-fg">{t('Couldn’t load the skills.')}</p>
        {error && <p className="text-sm text-fg-2">{error}</p>}
        <Button variant="outline" size="sm" onClick={onRetry}>{t('Try Again')}</Button>
      </div>
    );
  } else if (list.skills.length === 0) {
    installed = (
      <div className="rounded-xl border border-dashed border-line px-4 py-8 text-center">
        <BookOpen size={28} aria-hidden="true" className="mx-auto mb-2 text-fg-3" />
        <p className="text-sm font-medium text-fg-2">{t('No skills are installed')}</p>
        <p className="mt-1 text-xs text-fg-3">{t('Write one, or find one in a catalog below.')}</p>
      </div>
    );
  } else {
    installed = (
      <>
        <div className="max-w-sm">
          <label htmlFor={`${base}-filter`} className="sr-only">{t('Filter installed skills')}</label>
          <Input
            id={`${base}-filter`}
            type="search"
            value={filter}
            placeholder={t('Filter installed skills')}
            onChange={(event) => onFilterChange(event.target.value)}
          />
        </div>
        {skills.length === 0 ? (
          <p role="status" className="text-sm text-fg-2">{t('No installed skill matches “{1}”.', { 1: filter.trim() })}</p>
        ) : (
          <ul className="space-y-3">
            {skills.map((pkg) => (
              <InstalledSkillCard
                key={pkg.id}
                pkg={pkg}
                agents={agentsBySkill[pkg.id]}
                canChange={canChange}
                removeFailure={removeFailure?.skillId === pkg.id ? removeFailure : null}
                onView={() => onView(pkg)}
                onEdit={() => onEdit(pkg)}
                onRemove={() => onRemove(pkg)}
                onOpenAgent={onOpenAgent}
              />
            ))}
          </ul>
        )}
      </>
    );
  }

  return (
    <div className="flex-1 overflow-y-auto px-6 py-10">
      <div className="mx-auto max-w-5xl space-y-6">
        <header>
          <div className="flex flex-wrap items-center justify-between gap-3">
            <h1 className="text-lg font-semibold text-fg">{t('Skills')}</h1>
            <Button onClick={onCreate} disabled={!canChange} focusableWhenDisabled>
              <Plus aria-hidden="true" />
              {t('New Skill')}
            </Button>
          </div>
          <p className="mt-2 max-w-2xl text-sm text-fg-2">
            {t('A skill is a package of instructions and steps for a kind of task. Agents use only the skills you assign them on their Skills tab.')}
          </p>
        </header>

        <OperatorNotice operator={operator} />
        {list && !list.enabled && (
          <Notice tone="caution" title={t('Skills are turned off')}>
            <p className="mt-0.5">{t('This server’s config turns skills off, so agents don’t use them. You can still manage them here.')}</p>
          </Notice>
        )}

        <section aria-labelledby={`${base}-installed`} className="space-y-3">
          <h2 id={`${base}-installed`} className="text-base font-semibold text-fg">{t('Installed skills')}</h2>
          {installed}
        </section>

        <CatalogSection catalog={catalog} canChange={canChange} {...catalogHandlers} />
      </div>
    </div>
  );
}

/** Runs `work` on each item with at most `limit` running at once. */
async function eachLimited<T>(items: readonly T[], limit: number, work: (item: T) => Promise<void>): Promise<void> {
  let next = 0;
  const runners = Array.from({ length: Math.min(limit, items.length) }, async () => {
    while (next < items.length) {
      const item = items[next++];
      await work(item);
    }
  });
  await Promise.all(runners);
}

export function SkillsPage() {
  const t = useTranslation();
  const navigate = useNavigate();
  const signedInToken = useOperatorSession((state) => state.session?.token ?? null);
  const [load, setLoad] = useState<SkillsLoad>('loading');
  const [error, setError] = useState('');
  const [list, setList] = useState<SkillList | null>(null);
  const [agentsBySkill, setAgentsBySkill] = useState<Record<string, SkillAgentRef[] | null>>({});
  const [operator, setOperator] = useState<OperatorAccess>('checking');
  const [filter, setFilter] = useState('');
  const [removeFailure, setRemoveFailure] = useState<RemoveFailure | null>(null);
  const [catalog, setCatalog] = useState<CatalogState>(EMPTY_CATALOG);
  const [detailId, setDetailId] = useState<string | null>(null);
  const [editor, setEditor] = useState<{ open: boolean; skillId: string | null }>({ open: false, skillId: null });
  const [installTarget, setInstallTarget] = useState<SkillInstallTarget | null>(null);
  const [removeTarget, setRemoveTarget] = useState<SkillPackage | null>(null);
  const loadId = useRef(0);

  const reload = useCallback(async (initial = false) => {
    const id = ++loadId.current;
    if (initial) setLoad('loading');
    try {
      const next = await fetchSkills();
      if (id !== loadId.current) return;
      setList(next);
      setLoad('ready');
      setAgentsBySkill({});
      // GET /v1/skills doesn't say who uses a package; each package's info does.
      await eachLimited(next.skills, 4, async (pkg) => {
        let agents: SkillAgentRef[] | null = null;
        try {
          agents = (await fetchSkill(pkg.id)).agents;
        } catch {
          agents = null;
        }
        if (id === loadId.current) setAgentsBySkill((state) => ({ ...state, [pkg.id]: agents }));
      });
    } catch (err) {
      if (id !== loadId.current) return;
      if (initial) {
        setError(skillErrorMessage(err, t));
        setLoad('error');
      } else {
        toast.error(t('Couldn’t load the skills.'), { description: skillErrorMessage(err, t) });
      }
    }
  }, [t]);

  useEffect(() => {
    void reload(true);
    fetchSkillSources()
      .then(({ sources }) => setCatalog((state) => ({ ...state, sources })))
      .catch(() => {});
  }, [reload]);

  // Again whenever this tab signs in or out.
  useEffect(() => {
    let cancelled = false;
    fetchOperatorSessionStatus()
      .then((status) => {
        if (cancelled) return;
        setOperator(!status.available ? 'unavailable' : status.active ? 'signed-in' : 'signed-out');
      })
      .catch(() => !cancelled && setOperator('signed-out'));
    return () => {
      cancelled = true;
    };
  }, [signedInToken]);

  /** A change the server refused for want of the operator session: the notice says so at once. */
  const noteOperator = (err: unknown) => {
    if (err instanceof ApiError && err.code === 'operator_required') setOperator('signed-out');
  };

  const search = async () => {
    setCatalog((state) => ({ ...state, searching: true, error: '' }));
    try {
      const result = await searchSkillCatalog(catalog.query.trim(), catalog.source || null);
      setCatalog((state) => ({ ...state, result, searching: false }));
    } catch (err) {
      setCatalog((state) => ({ ...state, searching: false, error: skillErrorMessage(err, t) }));
    }
  };

  const refresh = async () => {
    setCatalog((state) => ({ ...state, refreshing: true, error: '', outcomes: [] }));
    try {
      const { outcomes } = await refreshSkillCatalog(catalog.source || null);
      setCatalog((state) => ({ ...state, refreshing: false, outcomes }));
      const refreshed = outcomes.filter((outcome) => outcome.status === 'refreshed').length;
      if (refreshed > 0) toast.success(t.plural(refreshed, 'Refreshed {1} catalog.', 'Refreshed {1} catalogs.'));
      await search();
    } catch (err) {
      setCatalog((state) => ({ ...state, refreshing: false, error: skillErrorMessage(err, t) }));
      noteOperator(err);
    }
  };

  const remove = async (pkg: SkillPackage) => {
    setRemoveFailure(null);
    try {
      await removeSkill(pkg.id);
      toast.success(t('Removed {1}', { 1: pkg.name }));
      await reload();
    } catch (err) {
      noteOperator(err);
      setRemoveFailure({ skillId: pkg.id, message: skillErrorMessage(err, t), agents: assignedAgents(err) });
    }
  };

  const openAgent = (agent: SkillAgentRef) => {
    setDetailId(null);
    navigate('/agents', { state: { agentId: agent.id, tab: 'skills' } });
  };

  const canChange = operator === 'signed-in';
  const signInHint = <SignInHint operator={operator} />;

  return (
    <>
      <SkillsPageView
        load={load}
        error={error}
        list={list}
        agentsBySkill={agentsBySkill}
        operator={operator}
        filter={filter}
        removeFailure={removeFailure}
        catalog={catalog}
        onRetry={() => void reload(true)}
        onFilterChange={setFilter}
        onCreate={() => setEditor({ open: true, skillId: null })}
        onView={(pkg) => setDetailId(pkg.id)}
        onEdit={(pkg) => setEditor({ open: true, skillId: pkg.id })}
        onRemove={(pkg) => setRemoveTarget(pkg)}
        onOpenAgent={openAgent}
        catalogHandlers={{
          onQueryChange: (query) => setCatalog((state) => ({ ...state, query })),
          onSourceChange: (source) => setCatalog((state) => ({ ...state, source })),
          onSearch: () => void search(),
          onRefresh: () => void refresh(),
          onInstall: (entry) => setInstallTarget({ source: entry.source, name: entry.name, category: entry.category || null }),
        }}
      />
      <SkillDetailDialog skillId={detailId} onClose={() => setDetailId(null)} onOpenAgent={openAgent} />
      <SkillInstallDialog
        target={installTarget}
        canChange={canChange}
        signInHint={signInHint}
        onClose={() => setInstallTarget(null)}
        onInstalled={(result) => {
          setInstallTarget(null);
          const notes = installResultNotes(result);
          toast.success(t('Installed {1}', { 1: result.package?.name ?? result.package_id }), {
            description: notes.length ? notes.join(' ') : undefined,
          });
          void reload();
          if (catalog.result) void search();
        }}
      />
      <SkillEditorDialog
        open={editor.open}
        skillId={editor.skillId}
        canChange={canChange}
        signInHint={signInHint}
        onClose={() => setEditor((state) => ({ ...state, open: false }))}
        onSaved={(result) => {
          setEditor((state) => ({ ...state, open: false }));
          toast.success(t('Saved {1}', { 1: result.package?.name ?? result.package_id }), {
            description: result.warnings.length ? result.warnings.join(' ') : undefined,
          });
          void reload();
        }}
      />
      {/* removeTarget is set before the dialog opens; the fallback only covers the first, closed render. */}
      <ConfirmDialog
        open={removeTarget !== null}
        onOpenChange={(open) => !open && setRemoveTarget(null)}
        title={removeTarget ? t('Remove {1}?', { 1: removeTarget.name }) : t('Remove Skill')}
        description={t('ALP deletes the skill’s files from this computer. A skill that agents still use can’t be removed.')}
        confirmLabel={t('Remove Skill')}
        destructive
        onConfirm={async () => {
          if (removeTarget) await remove(removeTarget);
        }}
      />
    </>
  );
}

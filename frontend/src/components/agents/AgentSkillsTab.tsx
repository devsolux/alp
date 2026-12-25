import { useCallback, useEffect, useId, useMemo, useRef, useState } from 'react';
import { Link } from 'react-router';
import { BookOpen, Loader2, Plus, Undo2 } from 'lucide-react';
import { toast } from 'sonner';
import { useTranslation } from '@/lib/i18n';
import {
  changeAgentGrants,
  fetchAgentAccess,
  fetchAgentMcpServers,
  fetchSkills,
  previewAgentGrants,
  type AgentAccess,
  type AgentMcpView,
  type AgentSkillGrantChange,
  type AgentSkillStatus,
  type SkillPackage,
} from '@/lib/api';
import {
  effectiveSkillGrant,
  emptyGrantDraft,
  grantDraftRequest,
  grantDraftSize,
  skillSlots,
  suggestedSlotServer,
  withGrantChange,
  withoutGrantChange,
  type GrantDraft,
  type GrantNames,
  type SlotServer,
} from '@/lib/agent-plan';
import type { Translate } from '@/lib/locale';
import { skillDescription } from '@/components/skills/skills-ui';
import { Button } from '@/components/ui/button';
import { Switch } from '@/components/settings/controls';
import { Notice, RawError, StatusPill } from '@/components/mcp/McpParts';
import type { Tone } from '@/components/mcp/mcp-ui';
import { apiErrorMessage } from '@/components/mcp/mcp-ui';
import { GrantReviewBar, PendingBadge } from './GrantControls';
import { configGrantId } from './AgentMcpServersTab';
import { usePlanReview } from './PlanReview';

export type AgentSkillsLoad = 'loading' | 'error' | 'ready';

const SELECT =
  'w-full max-w-xs rounded-md border border-line-strong bg-field px-2 py-1 text-sm text-fg disabled:cursor-not-allowed disabled:opacity-60';

/** The servers a skill slot can use, from the agent's MCP view. */
export function slotServers(view: AgentMcpView | null): SlotServer[] {
  if (!view) return [];
  return [
    ...view.attachments.map((item) => ({ id: item.server_id, name: item.server_name, granted: true })),
    ...view.available_servers.map((item) => ({ id: item.server_id, name: item.server_name, granted: false })),
    ...view.config_servers.map((server) => ({
      id: `config:${configGrantId(server.name)}`,
      name: server.name,
      granted: server.grant !== null,
    })),
  ];
}

/** A skill's readiness for this agent, as a label, a tone and what it means. */
export function skillStateCopy(
  status: AgentSkillStatus | undefined,
  t: Translate,
): { label: string; tone: Tone; description: string } | null {
  if (!status) return null;
  switch (status.state) {
    case 'ready':
      return { label: t('Ready'), tone: 'positive', description: t('The agent has everything this skill needs.') };
    case 'degraded':
      return {
        label: t('Missing optional access'),
        tone: 'caution',
        description: t('The skill runs, but some optional tools or services aren’t available to this agent.'),
      };
    case 'unverified':
      return {
        label: t('Not checked yet'),
        tone: 'neutral',
        description: t('ALP doesn’t know the MCP server’s tools yet, so it checks each call when the skill runs.'),
      };
    default:
      return {
        label: t('Can’t run'),
        tone: 'danger',
        description: status.active
          ? t('The agent is missing something this skill requires.')
          : t('The skill is off for this agent.'),
      };
  }
}

/** One assigned or available skill. */
function SkillGrantCard({
  skillId,
  pkg,
  status,
  saved,
  change,
  servers,
  canChange,
  onChange,
  onUndo,
  onAssign,
}: {
  skillId: string;
  pkg: SkillPackage | undefined;
  status: AgentSkillStatus | undefined;
  saved: { active: boolean; slots: Record<string, string> } | null;
  change: AgentSkillGrantChange | undefined;
  servers: readonly SlotServer[];
  canChange: boolean;
  onChange: (change: Omit<AgentSkillGrantChange, 'id'>) => void;
  onUndo: () => void;
  onAssign: () => void;
}) {
  const t = useTranslation();
  const base = `agent-skill-${useId().replace(/:/g, '')}`;
  const grant = effectiveSkillGrant(saved, change);
  const pendingKind = grant.revoking ? 'remove' : grant.adding ? 'add' : grant.pending ? 'change' : null;
  const name = pkg?.name ?? skillId;
  const slots = skillSlots(pkg?.requirements);
  const state = saved && !grant.pending ? skillStateCopy(status, t) : null;
  const packageProblems = pkg?.problems ?? status?.package_problems ?? [];

  return (
    <li aria-labelledby={`${base}-name`} className="rounded-xl border border-line bg-elevated p-4">
      <div className="flex flex-wrap items-start gap-3">
        <span aria-hidden="true" className="flex size-8 shrink-0 items-center justify-center rounded-lg bg-fill-1 text-fg-2">
          <BookOpen size={16} />
        </span>
        <div className="min-w-0 flex-1">
          <h3 id={`${base}-name`} className="text-sm font-semibold text-fg"><bdi>{name}</bdi></h3>
          <p dir="ltr" className="mt-0.5 break-all text-start font-mono text-xs text-fg-3">{skillId}</p>
          {pkg?.description && <p dir="auto" className="mt-1 text-xs text-fg-2">{skillDescription(pkg, t)}</p>}
          {!pkg && (
            <p className="mt-1 text-xs text-caution">{t('This skill isn’t installed any more. Unassign it, or install it again on the Skills page.')}</p>
          )}
          <div className="mt-2 flex flex-wrap items-center gap-1.5">
            {pendingKind && <PendingBadge kind={pendingKind} />}
            {state && <StatusPill tone={state.tone}>{state.label}</StatusPill>}
            {state && <span className="w-full text-xs text-fg-2">{state.description}</span>}
            {state && status?.reason && <RawError text={status.reason} />}
          </div>
        </div>
        <div className="flex shrink-0 flex-wrap items-center gap-2">
          {grant.assigned && (
            <>
              <label htmlFor={`${base}-active`} className="text-xs text-fg-2">{t('On for this agent')}</label>
              <Switch
                id={`${base}-active`}
                checked={grant.active}
                disabled={!canChange}
                onCheckedChange={(active) => onChange({ active })}
              />
            </>
          )}
          {pendingKind ? (
            <Button variant="outline" size="sm" onClick={onUndo} disabled={!canChange} aria-label={t('Undo the change to {1}', { 1: name })}>
              <Undo2 aria-hidden="true" />
              {t('Undo')}
            </Button>
          ) : grant.assigned ? (
            <Button variant="outline" size="sm" onClick={() => onChange({ remove: true })} disabled={!canChange} aria-label={t('Unassign {1}', { 1: name })}>
              {t('Unassign')}
            </Button>
          ) : (
            <Button size="sm" onClick={onAssign} disabled={!canChange} aria-label={t('Assign {1}', { 1: name })}>
              <Plus aria-hidden="true" />
              {t('Assign')}
            </Button>
          )}
        </div>
      </div>

      {packageProblems.length > 0 && (
        <ul aria-label={t('Problems with this skill')} className="mt-3 space-y-1 rounded-lg border border-danger/25 bg-danger/8 px-3 py-2 text-xs text-fg-2">
          {packageProblems.map((problem, index) => (
            <li key={index} dir="auto" className="[overflow-wrap:anywhere]">{problem}</li>
          ))}
        </ul>
      )}

      {saved && !grant.pending && status && status.problems.length > 0 && (
        <ul aria-label={t('What the skill is missing')} className="mt-3 space-y-1 text-xs text-fg-2">
          {status.problems.map((problem, index) => (
            <li key={index} className="flex flex-wrap items-baseline gap-1.5">
              <span className={problem.required ? 'font-medium text-danger' : 'font-medium text-caution'}>
                {problem.required ? t('Required') : t('Optional')}
              </span>
              <span dir="ltr" className="font-mono text-fg">{problem.name}</span>
              <span dir="auto">{problem.reason}</span>
            </li>
          ))}
        </ul>
      )}

      {grant.assigned && slots.length > 0 && (
        <fieldset className="mt-4 space-y-2 border-t border-line-subtle pt-3">
          <legend className="sr-only">{t('MCP servers for {1}', { 1: name })}</legend>
          <p className="text-xs text-fg-2">
            {t('The skill calls MCP tools through named slots. Choose the server each slot uses.')}
          </p>
          {slots.map(({ slot, required }) => {
            const selectId = `${base}-slot-${slot}`;
            const value = grant.slots[slot] ?? '';
            const chosen = servers.find((server) => server.id === value);
            return (
              <div key={slot} className="flex flex-wrap items-center gap-x-3 gap-y-1">
                <label htmlFor={selectId} className="min-w-32 text-sm text-fg">
                  <span dir="ltr" className="font-mono">{slot}</span>
                  <span className="ms-1.5 text-xs text-fg-2">{required ? t('Required') : t('Optional')}</span>
                </label>
                <select
                  id={selectId}
                  value={value}
                  disabled={!canChange}
                  aria-describedby={chosen && !chosen.granted ? `${selectId}-hint` : undefined}
                  onChange={(event) => onChange({ slots: { [slot]: event.target.value || null } })}
                  className={SELECT}
                >
                  <option value="">{t('No server')}</option>
                  {value && !chosen && <option value={value}>{value}</option>}
                  {servers.map((server) => (
                    <option key={server.id} value={server.id}>
                      {server.granted ? server.name : t('{1} (not granted)', { 1: server.name })}
                    </option>
                  ))}
                </select>
                {chosen && !chosen.granted && (
                  <p id={`${selectId}-hint`} className="w-full text-xs text-caution">
                    {t('Grant {1} on the MCP Servers tab too, or the skill can’t reach its tools.', { 1: chosen.name })}
                  </p>
                )}
              </div>
            );
          })}
        </fieldset>
      )}
      {grant.revoking && (
        <p className="mt-3 text-xs text-fg-2">{t('The agent stops using this skill when you apply the change.')}</p>
      )}
    </li>
  );
}

/** The agent's Skills tab without its data loading: every state is a prop. */
export function AgentSkillsView({
  load,
  error,
  access,
  packages,
  servers = [],
  draft = emptyGrantDraft(),
  reviewing = false,
  onRetry,
  onChange,
  onUndo,
  onAssign,
  onReview,
  onDiscard,
}: {
  load: AgentSkillsLoad;
  error?: string;
  access: AgentAccess | null;
  /** Installed packages; null when they couldn't be listed. */
  packages: SkillPackage[] | null;
  servers?: readonly SlotServer[];
  draft?: GrantDraft;
  reviewing?: boolean;
  onRetry: () => void;
  onChange: (change: AgentSkillGrantChange) => void;
  onUndo: (id: string) => void;
  onAssign: (pkg: SkillPackage) => void;
  onReview: () => void;
  onDiscard: () => void;
}) {
  const t = useTranslation();
  const headingId = `agent-skills-${useId().replace(/:/g, '')}`;

  if (load === 'loading' || (load === 'ready' && !access)) {
    return (
      <div role="status" className="flex items-center gap-3 p-4 text-sm text-fg-2">
        <Loader2 aria-hidden="true" size={16} className="animate-spin text-tint" />
        {t('Loading skills…')}
      </div>
    );
  }
  if (load === 'error' || !access) {
    return (
      <div role="alert" className="flex flex-col items-start gap-2 rounded-xl border border-line bg-elevated p-4">
        <p className="text-sm font-medium text-fg">{t('Couldn’t load this agent’s skills.')}</p>
        {error && <p className="text-callout text-fg-2">{error}</p>}
        <Button variant="outline" size="sm" onClick={onRetry}>{t('Try Again')}</Button>
      </div>
    );
  }

  const archived = access.agent.status === 'archived';
  const canChange = !archived && !reviewing;
  const byId = new Map((packages ?? []).map((pkg) => [pkg.id, pkg]));
  const statusById = new Map(access.skills.map((status) => [status.skill_id, status]));
  const assigned = access.grants.skills;
  const assignedIds = new Set(assigned.map((item) => item.skill_id));
  const pendingAdds = (packages ?? []).filter((pkg) => !assignedIds.has(pkg.id) && draft.skills[pkg.id] && !draft.skills[pkg.id].remove);
  const available = (packages ?? []).filter((pkg) => !assignedIds.has(pkg.id) && !pendingAdds.includes(pkg));

  const card = (skillId: string, saved: { active: boolean; slots: Record<string, string> } | null) => {
    const pkg = byId.get(skillId);
    return (
      <SkillGrantCard
        key={skillId}
        skillId={skillId}
        pkg={pkg}
        status={statusById.get(skillId)}
        saved={saved}
        change={draft.skills[skillId]}
        servers={servers}
        canChange={canChange}
        onChange={(change) => onChange({ id: skillId, ...change })}
        onUndo={() => onUndo(skillId)}
        onAssign={() => pkg && onAssign(pkg)}
      />
    );
  };

  return (
    <div className="space-y-4">
      <p className="text-sm text-fg-2">
        {t('Skills give this agent instructions and steps for a kind of task. It uses only the skills you assign here.')}{' '}
        <Link to="/skills" className="text-tint underline underline-offset-2 hover:text-tint-hover">
          {t('Install and write skills on the Skills page.')}
        </Link>
      </p>

      {archived && (
        <Notice tone="neutral" title={t('This agent is archived')}>
          <p>{t('You can’t change the skills of an archived agent.')}</p>
        </Notice>
      )}

      <section aria-labelledby={`${headingId}-assigned`} className="space-y-3">
        <h2 id={`${headingId}-assigned`} className="text-sm font-semibold text-fg">{t('Assigned skills')}</h2>
        {assigned.length === 0 && pendingAdds.length === 0 ? (
          <div className="rounded-xl border border-dashed border-line px-4 py-6 text-center">
            <BookOpen size={24} aria-hidden="true" className="mx-auto mb-2 text-fg-3" />
            <p className="text-sm font-medium text-fg-2">{t('No skill is assigned to this agent')}</p>
            <p className="mt-1 text-xs text-fg-3">{t('Assign an installed skill below.')}</p>
          </div>
        ) : (
          <ul className="space-y-3">
            {assigned.map((item) => card(item.skill_id, { active: item.active, slots: item.slots }))}
            {pendingAdds.map((pkg) => card(pkg.id, null))}
          </ul>
        )}
      </section>

      <section aria-labelledby={`${headingId}-available`} className="space-y-3">
        <h2 id={`${headingId}-available`} className="text-sm font-semibold text-fg">{t('Installed skills')}</h2>
        {packages === null ? (
          <p role="alert" className="text-sm text-fg-2">{t('Couldn’t list the installed skills.')}</p>
        ) : available.length === 0 ? (
          <p className="text-sm text-fg-2">{t('Every installed skill is assigned to this agent.')}</p>
        ) : (
          <ul className="space-y-2">{available.map((pkg) => card(pkg.id, null))}</ul>
        )}
      </section>

      <GrantReviewBar count={grantDraftSize(draft)} disabled={reviewing || archived} onReview={onReview} onDiscard={onDiscard} />
    </div>
  );
}

/** Names for the plan: skill and server names instead of IDs. */
export function skillGrantNames(packages: readonly SkillPackage[] | null, servers: readonly SlotServer[]): GrantNames {
  return (kind, id) => {
    if (kind === 'skills') return packages?.find((pkg) => pkg.id === id)?.name;
    if (kind === 'mcp') return servers.find((server) => server.id === id)?.name;
    return undefined;
  };
}

/** The change that assigns `pkg`, with each slot bound to the one server named like it. */
export function assignSkillChange(pkg: SkillPackage, servers: readonly SlotServer[]): AgentSkillGrantChange {
  const slots: Record<string, string> = {};
  for (const { slot } of skillSlots(pkg.requirements)) {
    const server = suggestedSlotServer(slot, servers);
    if (server) slots[slot] = server;
  }
  return Object.keys(slots).length ? { id: pkg.id, active: true, slots } : { id: pkg.id, active: true };
}

/**
 * The agent detail tab for skills: assign and unassign installed skills,
 * turn them on or off and bind their MCP slots. Changes collect as a draft;
 * Review Changes shows the server's plan and Apply saves them together.
 */
export function AgentSkillsTab({ agentId }: { agentId: string }) {
  const t = useTranslation();
  const [load, setLoad] = useState<AgentSkillsLoad>('loading');
  const [error, setError] = useState('');
  const [access, setAccess] = useState<AgentAccess | null>(null);
  const [packages, setPackages] = useState<SkillPackage[] | null>(null);
  const [mcpView, setMcpView] = useState<AgentMcpView | null>(null);
  const [draft, setDraft] = useState<GrantDraft>(emptyGrantDraft);
  const current = useRef(agentId);

  const reload = useCallback(async (initial = false) => {
    const requested = agentId;
    if (initial) setLoad('loading');
    const [nextAccess, nextSkills, nextMcp] = await Promise.allSettled([
      fetchAgentAccess(requested),
      fetchSkills(),
      fetchAgentMcpServers(requested),
    ]);
    if (current.current !== requested) return;
    if (nextAccess.status === 'rejected') {
      if (initial) {
        setError(apiErrorMessage(nextAccess.reason, t));
        setLoad('error');
      } else {
        toast.error(t('Couldn’t load this agent’s skills.'), { description: apiErrorMessage(nextAccess.reason, t) });
      }
      return;
    }
    setAccess(nextAccess.value);
    setPackages(nextSkills.status === 'fulfilled' ? nextSkills.value.skills : null);
    setMcpView(nextMcp.status === 'fulfilled' ? nextMcp.value : null);
    setLoad('ready');
  }, [agentId, t]);

  useEffect(() => {
    current.current = agentId;
    setAccess(null);
    setDraft(emptyGrantDraft());
    void reload(true);
    return () => {
      current.current = '';
    };
  }, [agentId, reload]);

  const servers = useMemo(() => slotServers(mcpView), [mcpView]);

  const review = usePlanReview({
    onApplied: async () => {
      setDraft(emptyGrantDraft());
      toast.success(t('Saved the agent’s skills.'));
      await reload();
    },
    onConflict: () => reload(),
  });

  const startReview = () => {
    if (!access) return;
    const request = grantDraftRequest(draft);
    review.start({
      title: t('Review skill changes'),
      description: t('ALP checked these changes. Nothing changes until you apply them.'),
      applyLabel: t('Apply Changes'),
      revision: access.agent.revision,
      names: skillGrantNames(packages, servers),
      preview: (revision) => previewAgentGrants(agentId, request, revision),
      apply: (plan) => changeAgentGrants(agentId, request, plan.expected_revision),
    });
  };

  return (
    <>
      <AgentSkillsView
        load={load}
        error={error}
        access={access}
        packages={packages}
        servers={servers}
        draft={draft}
        reviewing={review.state.step === 'loading' || review.state.step === 'applying'}
        onRetry={() => void reload(true)}
        onChange={(change) => setDraft((state) => withGrantChange(state, 'skills', change))}
        onUndo={(id) => setDraft((state) => withoutGrantChange(state, 'skills', id))}
        onAssign={(pkg) => setDraft((state) => withGrantChange(state, 'skills', assignSkillChange(pkg, servers)))}
        onReview={startReview}
        onDiscard={() => setDraft(emptyGrantDraft())}
      />
      {review.dialog}
    </>
  );
}

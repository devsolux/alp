import { useCallback, useEffect, useId, useMemo, useRef, useState, type ReactNode } from 'react';
import { Link } from 'react-router';
import { Loader2, Plus, RefreshCw, Trash2 } from 'lucide-react';
import { useLocale, useTranslation } from '@/lib/i18n';
import {
  fetchTeamToolOptions,
  TEAM_RUN_LIMITS,
  type ManagedAgent,
  type Team,
  type TeamLimits,
  type TeamListEntry,
  type TeamScheduleType,
  type TeamToolOption,
} from '@/lib/api';
import {
  durationText,
  emptyTeamForm,
  MIN_INTERVAL_SECONDS,
  parseLimit,
  RUN_LIMIT_HINTS,
  RUN_LIMIT_LABELS,
  TEAM_DESCRIPTION_MAX,
  TEAM_INSTRUCTIONS_MAX,
  TEAM_NAME_MAX,
  TEAM_TASK_MAX,
  teamErrorMessage,
  teamFormFromTeam,
  teamFormProblems,
  toggledTool,
  withLead,
  withMember,
  withMemberChange,
  withoutMember,
  type FormProblem,
  type TeamFormField,
  type TeamFormState,
  type TeamMemberDraft,
} from '@/lib/teams';
import { cn } from '@/lib/utils';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Dialog, DialogContent, DialogDescription, DialogTitle } from '@/components/ui/dialog';
import { FIELD_CLASS, SELECT_CLASS, Switch } from '@/components/settings/controls';
import { LINK } from './TeamParts';
import { localeTag } from '@/lib/locale';

export const TEXTAREA_CLASS =
  'w-full rounded-lg border border-line-strong bg-field px-2.5 py-1.5 text-sm text-fg outline-none placeholder:text-fg-3 focus-visible:border-ring focus-visible:ring-2 focus-visible:ring-ring/40 aria-invalid:border-destructive';

/** The tools an agent holds now, loaded once per agent while the form is open. */
export type ToolOptionsState =
  | { status: 'loading' }
  | { status: 'ready'; tools: TeamToolOption[] }
  | { status: 'error'; message: string };

function useToolOptions() {
  const t = useTranslation();
  const locale = useLocale();
  const [options, setOptions] = useState<Record<string, ToolOptionsState>>({});
  const requested = useRef(new Set<string>());
  const load = useCallback((agentId: string, force = false) => {
    if (!agentId || (!force && requested.current.has(agentId))) return;
    requested.current.add(agentId);
    setOptions((state) => ({ ...state, [agentId]: { status: 'loading' } }));
    fetchTeamToolOptions(agentId)
      .then((tools) => {
        // Admin and control tools are never offered to a member.
        const offered = tools.filter((tool) => tool.name && !tool.admin);
        setOptions((state) => ({ ...state, [agentId]: { status: 'ready', tools: offered } }));
      })
      .catch((error) => {
        setOptions((state) => ({ ...state, [agentId]: { status: 'error', message: teamErrorMessage(error, t, locale) } }));
      });
  }, [t, locale]);
  return { options, load };
}

/** The ids of the problem and hint under a field, for aria-describedby. */
function describedBy(...ids: Array<string | false | undefined>): string | undefined {
  const list = ids.filter(Boolean) as string[];
  return list.length ? list.join(' ') : undefined;
}

function ProblemText({ id, problem }: { id: string; problem: FormProblem | undefined }) {
  const t = useTranslation();
  if (!problem) return null;
  return <p id={id} className="mt-1 text-footnote text-danger">{t(problem.source, problem.values)}</p>;
}

function Hint({ id, children }: { id: string; children: ReactNode }) {
  return <p id={id} className="mt-1 text-footnote text-fg-3">{children}</p>;
}

/**
 * Checkboxes for the tools a delegated task may use, from the tools the
 * agent holds now. A chosen tool the agent no longer holds stays listed, so
 * it can be removed.
 */
export function ToolScopePicker({
  id,
  legend,
  hint,
  state,
  selected,
  onChange,
  onRetry,
}: {
  id: string;
  legend: string;
  hint: string;
  state: ToolOptionsState | undefined;
  selected: readonly string[];
  onChange: (tools: string[]) => void;
  onRetry: () => void;
}) {
  const t = useTranslation();
  const [filter, setFilter] = useState('');
  const tools = state?.status === 'ready' ? state.tools : [];
  const offered = new Set(tools.map((tool) => tool.name));
  const gone = selected.filter((name) => state?.status === 'ready' && !offered.has(name));
  const query = filter.trim().toLowerCase();
  const shown = query
    ? tools.filter((tool) => tool.name.toLowerCase().includes(query) || tool.description.toLowerCase().includes(query))
    : tools;
  return (
    <fieldset aria-describedby={`${id}-hint`} className="min-w-0 rounded-lg border border-line p-3">
      <legend className="px-1 text-xs font-medium text-fg">{legend}</legend>
      <p id={`${id}-hint`} className="text-footnote text-fg-3">
        {hint}{' '}
        {state?.status === 'ready' && t('{1} of {2} chosen.', { 1: selected.length, 2: tools.length + gone.length })}
      </p>
      {(!state || state.status === 'loading') && (
        <p role="status" className="mt-2 flex items-center gap-2 text-callout text-fg-2">
          <Loader2 size={14} aria-hidden="true" className="animate-spin" />
          {t('Loading the agent’s tools…')}
        </p>
      )}
      {state?.status === 'error' && (
        <div className="mt-2 flex flex-wrap items-center gap-2">
          <p role="alert" className="text-callout text-danger">{state.message}</p>
          <Button variant="outline" size="sm" onClick={onRetry}>
            <RefreshCw aria-hidden="true" />
            {t('Try Again')}
          </Button>
        </div>
      )}
      {state?.status === 'ready' && tools.length === 0 && gone.length === 0 && (
        <p className="mt-2 text-callout text-fg-2">
          {t('This agent holds no tools it can use in a team. Grant it skills, MCP servers or connectors on the Agents page.')}
        </p>
      )}
      {state?.status === 'ready' && tools.length > 10 && (
        <Input
          type="search"
          value={filter}
          onChange={(event) => setFilter(event.target.value)}
          aria-label={t('Filter tools')}
          placeholder={t('Filter tools')}
          className="mt-2"
        />
      )}
      {(shown.length > 0 || gone.length > 0) && (
        <ul className="mt-2 max-h-56 space-y-1 overflow-y-auto pe-1">
          {gone.map((name) => (
            <li key={`gone-${name}`} className="flex items-start gap-2">
              <input
                id={`${id}-gone-${name}`}
                type="checkbox"
                checked
                onChange={() => onChange(toggledTool(selected, name, false))}
                aria-describedby={`${id}-gone-${name}-note`}
                className="mt-0.5 size-4 shrink-0 accent-tint"
              />
              <span className="min-w-0">
                <label htmlFor={`${id}-gone-${name}`} dir="ltr" className="font-mono text-callout text-fg">{name}</label>
                <span id={`${id}-gone-${name}-note`} className="block text-footnote text-caution">
                  {t('The agent doesn’t hold this tool now.')}
                </span>
              </span>
            </li>
          ))}
          {shown.map((tool) => {
            const inputId = `${id}-tool-${tool.name}`;
            return (
              <li key={tool.name} className="flex items-start gap-2">
                <input
                  id={inputId}
                  type="checkbox"
                  checked={selected.includes(tool.name)}
                  onChange={(event) => onChange(toggledTool(selected, tool.name, event.target.checked))}
                  aria-describedby={tool.description ? `${inputId}-description` : undefined}
                  className="mt-0.5 size-4 shrink-0 accent-tint"
                />
                <span className="min-w-0">
                  <label htmlFor={inputId} dir="ltr" className="font-mono text-callout text-fg">{tool.name}</label>
                  {tool.description && (
                    <span id={`${inputId}-description`} dir="auto" className="block truncate text-footnote text-fg-3" title={tool.description}>
                      {tool.description}
                    </span>
                  )}
                </span>
              </li>
            );
          })}
        </ul>
      )}
    </fieldset>
  );
}

function MemberEditor({
  base,
  member,
  name,
  linkable,
  toolState,
  problem,
  onChange,
  onRemove,
  onRetryTools,
}: {
  base: string;
  member: TeamMemberDraft;
  name: string;
  /** Teams this member leads, to hand tasks on to. */
  linkable: readonly TeamListEntry[];
  toolState: ToolOptionsState | undefined;
  problem: FormProblem | undefined;
  onChange: (change: Partial<Omit<TeamMemberDraft, 'agentId'>>) => void;
  onRemove: () => void;
  onRetryTools: () => void;
}) {
  const t = useTranslation();
  const id = `${base}-member-${member.agentId}`;
  return (
    <li>
      <fieldset className="min-w-0 space-y-3 rounded-lg border border-line bg-fill-1 p-3">
        <legend className="sr-only"><bdi>{name}</bdi></legend>
        <div className="flex items-center gap-2">
          <p aria-hidden="true" className="min-w-0 flex-1 truncate text-sm font-medium text-fg"><bdi>{name}</bdi></p>
          <Button variant="ghost" size="sm" onClick={onRemove} aria-label={t('Remove {1} from the team', { 1: name })}>
            <Trash2 aria-hidden="true" />
            {t('Remove')}
          </Button>
        </div>
        <div>
          <label htmlFor={`${id}-description`} className="text-xs font-medium text-fg">{t('What it does')}</label>
          <Input
            id={`${id}-description`}
            value={member.description}
            maxLength={TEAM_DESCRIPTION_MAX}
            onChange={(event) => onChange({ description: event.target.value })}
            aria-invalid={problem ? true : undefined}
            aria-describedby={describedBy(problem && `${id}-problem`, `${id}-description-hint`)}
            dir="auto"
            className="mt-1"
          />
          <ProblemText id={`${id}-problem`} problem={problem} />
          <Hint id={`${id}-description-hint`}>{t('The lead reads this when it decides whom to ask.')}</Hint>
        </div>
        <ToolScopePicker
          id={`${id}-tools`}
          legend={t('Tools it may use')}
          hint={t('A task handed to this member can use only these tools.')}
          state={toolState}
          selected={member.tools}
          onChange={(tools) => onChange({ tools })}
          onRetry={onRetryTools}
        />
        <div className="flex items-start gap-3">
          <div className="min-w-0 flex-1">
            <label htmlFor={`${id}-context`} className="text-xs font-medium text-fg">{t('Receives the lead’s context')}</label>
            <p id={`${id}-context-hint`} className="mt-0.5 text-footnote text-fg-3">
              {t('The member also gets the background the lead passes on. Without it, it sees only its task.')}
            </p>
          </div>
          <Switch
            id={`${id}-context`}
            checked={member.shareContext}
            describedBy={`${id}-context-hint`}
            onCheckedChange={(shareContext) => onChange({ shareContext })}
          />
        </div>
        {(linkable.length > 0 || member.leadsTeamId) && (
          <div>
            <label htmlFor={`${id}-link`} className="text-xs font-medium text-fg">{t('Hands tasks on to')}</label>
            <select
              id={`${id}-link`}
              value={member.leadsTeamId}
              onChange={(event) => onChange({ leadsTeamId: event.target.value })}
              aria-describedby={`${id}-link-hint`}
              className={cn(SELECT_CLASS, 'mt-1 w-full')}
            >
              <option value="">{t('No team')}</option>
              {linkable.map((team) => <option key={team.id} value={team.id}>{team.name}</option>)}
              {member.leadsTeamId && !linkable.some((team) => team.id === member.leadsTeamId) && (
                <option value={member.leadsTeamId}>{member.leadsTeamId}</option>
              )}
            </select>
            <Hint id={`${id}-link-hint`}>
              {t('This member leads another team. Linked, it can hand parts of its task to that team’s members.')}
            </Hint>
          </div>
        )}
      </fieldset>
    </li>
  );
}

const SCHEDULE_TYPES: readonly { value: TeamScheduleType; label: string }[] = [
  { value: 'manual', label: 'Only when you run it' },
  { value: 'interval', label: 'Every few seconds, minutes or hours' },
  { value: 'cron', label: 'On a cron schedule' },
];

const FIELD_IDS = (base: string, field: TeamFormField): string => {
  if (field.startsWith('limit:')) return `${base}-limit-${field.slice(6)}`;
  if (field.startsWith('member:')) return `${base}-member-${field.slice(7)}-description`;
  switch (field) {
    case 'name': return `${base}-name`;
    case 'description': return `${base}-description`;
    case 'lead': return `${base}-lead`;
    case 'members': return `${base}-add-member`;
    case 'instructions': return `${base}-instructions`;
    case 'scheduleValue': return `${base}-schedule-value`;
    default: return `${base}-schedule-task`;
  }
};

/**
 * Creates or edits a team. Submitting asks for the server's plan; nothing is
 * saved until the plan is applied.
 */
export function TeamFormDialog({
  team,
  agents,
  teams,
  limits,
  reviewing,
  onCancel,
  onSubmit,
  children,
}: {
  /** The team to edit, or null to create one. */
  team: Team | null;
  /** Managed agents that can join: not archived. */
  agents: readonly ManagedAgent[];
  /** Every team, for the teams a member can hand tasks on to. */
  teams: readonly TeamListEntry[];
  /** The instance limits. */
  limits: TeamLimits | null;
  /** The plan is being reviewed: the form waits. */
  reviewing: boolean;
  onCancel: () => void;
  onSubmit: (form: TeamFormState) => void;
  /** The plan review. Nested in this dialog, so it opens on top of the form and returns focus to it. */
  children?: ReactNode;
}) {
  const t = useTranslation();
  const locale = useLocale();
  const base = useId().replace(/:/g, '');
  const [form, setForm] = useState<TeamFormState>(() => (team ? teamFormFromTeam(team) : emptyTeamForm()));
  const [showProblems, setShowProblems] = useState(false);
  const [newMember, setNewMember] = useState('');
  const { options, load } = useToolOptions();
  const number = (value: number) => new Intl.NumberFormat(localeTag(locale)).format(value);

  const names = useMemo(() => Object.fromEntries(agents.map((agent) => [agent.id, agent.name])), [agents]);
  const nameOf = (agentId: string) => names[agentId] ?? agentId;

  useEffect(() => {
    load(form.leadId);
    for (const member of form.members) load(member.agentId);
  }, [form.leadId, form.members, load]);

  const problems = teamFormProblems(form, limits, locale);
  const visible = showProblems ? problems : {};
  const problemCount = Object.keys(problems).length;

  const linkableFor = (agentId: string) =>
    teams.filter((item) => item.lead_agent_id === agentId && item.status !== 'archived' && item.id !== team?.id);

  const candidates = agents.filter((agent) => agent.id !== form.leadId && !form.members.some((member) => member.agentId === agent.id));

  const submit = () => {
    if (problemCount > 0) {
      setShowProblems(true);
      const first = Object.keys(problems)[0] as TeamFormField;
      requestAnimationFrame(() => document.getElementById(FIELD_IDS(base, first))?.focus());
      return;
    }
    onSubmit(form);
  };

  const update = (change: Partial<TeamFormState>) => setForm((state) => ({ ...state, ...change }));

  return (
    <Dialog
      open
      disablePointerDismissal
      onOpenChange={(open) => {
        if (!open && !reviewing) onCancel();
      }}
    >
      <DialogContent className="max-h-[85vh] overflow-y-auto sm:max-w-2xl">
        <div className="pe-8">
          <DialogTitle>{team ? t('Edit “{1}”', { 1: team.name }) : t('New Team')}</DialogTitle>
          <DialogDescription className="mt-1">
            {t('Choose a lead and the agents it can hand parts of a task to. You see the plan before anything is saved.')}
          </DialogDescription>
        </div>

        {agents.length === 0 && (
          <p className="rounded-lg border border-line bg-fill-1 px-3 py-2 text-sm text-fg-2">
            {t('A team is made of agents, and there are none yet.')}{' '}
            <Link to="/agents" className={LINK}>{t('Create an agent')}</Link>
          </p>
        )}

        <form
          noValidate
          className="space-y-5"
          onSubmit={(event) => {
            event.preventDefault();
            submit();
          }}
        >
          <div className="space-y-3">
            <div>
              <label htmlFor={`${base}-name`} className="text-xs font-medium text-fg">{t('Name')}</label>
              <Input
                id={`${base}-name`}
                value={form.name}
                maxLength={TEAM_NAME_MAX}
                required
                dir="auto"
                autoComplete="off"
                onChange={(event) => update({ name: event.target.value })}
                aria-invalid={visible.name ? true : undefined}
                aria-describedby={describedBy(visible.name && `${base}-name-problem`)}
                className="mt-1"
              />
              <ProblemText id={`${base}-name-problem`} problem={visible.name} />
            </div>
            <div>
              <label htmlFor={`${base}-description`} className="text-xs font-medium text-fg">{t('Description')}</label>
              <textarea
                id={`${base}-description`}
                value={form.description}
                rows={2}
                maxLength={TEAM_DESCRIPTION_MAX}
                dir="auto"
                onChange={(event) => update({ description: event.target.value })}
                aria-invalid={visible.description ? true : undefined}
                aria-describedby={describedBy(visible.description && `${base}-description-problem`, `${base}-description-hint`)}
                className={cn(TEXTAREA_CLASS, 'mt-1')}
              />
              <ProblemText id={`${base}-description-problem`} problem={visible.description} />
              <Hint id={`${base}-description-hint`}>{t('Optional. What the team is for.')}</Hint>
            </div>
          </div>

          <section aria-labelledby={`${base}-lead-heading`} className="space-y-3">
            <h3 id={`${base}-lead-heading`} className="text-sm font-semibold text-fg">{t('Lead')}</h3>
            <div>
              <label htmlFor={`${base}-lead`} className="text-xs font-medium text-fg">{t('Lead agent')}</label>
              <select
                id={`${base}-lead`}
                value={form.leadId}
                onChange={(event) => setForm((state) => withLead(state, event.target.value))}
                aria-invalid={visible.lead ? true : undefined}
                aria-describedby={describedBy(visible.lead && `${base}-lead-problem`, `${base}-lead-hint`)}
                className={cn(SELECT_CLASS, 'mt-1 w-full')}
              >
                <option value="">{t('Choose an agent')}</option>
                {agents.map((agent) => <option key={agent.id} value={agent.id}>{agent.name}</option>)}
                {form.leadId && !names[form.leadId] && <option value={form.leadId}>{form.leadId}</option>}
              </select>
              <ProblemText id={`${base}-lead-problem`} problem={visible.lead} />
              <Hint id={`${base}-lead-hint`}>{t('The lead plans the work, hands parts of it to the members and puts their results together.')}</Hint>
            </div>
            {form.leadId && (
              <ToolScopePicker
                id={`${base}-lead-tools`}
                legend={t('The lead’s own tools')}
                hint={t('Optional. The lead can always hand out tasks.')}
                state={options[form.leadId]}
                selected={form.leadTools}
                onChange={(leadTools) => update({ leadTools })}
                onRetry={() => load(form.leadId, true)}
              />
            )}
          </section>

          <section aria-labelledby={`${base}-members-heading`} className="space-y-3">
            <div>
              <h3 id={`${base}-members-heading`} className="text-sm font-semibold text-fg">{t('Members')}</h3>
              <p className="mt-0.5 text-footnote text-fg-3">
                {limits
                  ? t('Each member works only with the tools you choose. A team has at most {1} agents, the lead included.', { 1: number(limits.max_members) })
                  : t('Each member works only with the tools you choose.')}
              </p>
            </div>
            {form.members.length > 0 && (
              <ul className="space-y-3">
                {form.members.map((member) => (
                  <MemberEditor
                    key={member.agentId}
                    base={base}
                    member={member}
                    name={nameOf(member.agentId)}
                    linkable={linkableFor(member.agentId)}
                    toolState={options[member.agentId]}
                    problem={visible[`member:${member.agentId}`]}
                    onChange={(change) => setForm((state) => withMemberChange(state, member.agentId, change))}
                    onRemove={() => setForm((state) => withoutMember(state, member.agentId))}
                    onRetryTools={() => load(member.agentId, true)}
                  />
                ))}
              </ul>
            )}
            <div className="flex flex-wrap items-end gap-2">
              <div className="min-w-0 flex-1">
                <label htmlFor={`${base}-add-member`} className="text-xs font-medium text-fg">{t('Add a member')}</label>
                <select
                  id={`${base}-add-member`}
                  value={newMember}
                  onChange={(event) => setNewMember(event.target.value)}
                  disabled={candidates.length === 0}
                  aria-invalid={visible.members ? true : undefined}
                  aria-describedby={describedBy(visible.members && `${base}-members-problem`)}
                  className={cn(SELECT_CLASS, 'mt-1 w-full')}
                >
                  <option value="">{candidates.length ? t('Choose an agent') : t('No more agents to add')}</option>
                  {candidates.map((agent) => <option key={agent.id} value={agent.id}>{agent.name}</option>)}
                </select>
              </div>
              <Button
                variant="outline"
                disabled={!newMember}
                onClick={() => {
                  setForm((state) => withMember(state, newMember));
                  setNewMember('');
                }}
              >
                <Plus aria-hidden="true" />
                {t('Add Member')}
              </Button>
            </div>
            <ProblemText id={`${base}-members-problem`} problem={visible.members} />
          </section>

          <section aria-labelledby={`${base}-settings-heading`} className="space-y-3">
            <h3 id={`${base}-settings-heading`} className="text-sm font-semibold text-fg">{t('Run settings')}</h3>
            <div className="flex items-start gap-3 rounded-lg border border-line bg-fill-1 p-3">
              <div className="min-w-0 flex-1">
                <label htmlFor={`${base}-remote`} className="text-sm font-medium text-fg">{t('Allow remote models')}</label>
                <p id={`${base}-remote-hint`} className="mt-0.5 text-footnote text-fg-2">
                  {t('A member whose model runs at a cloud provider gets its task, and the lead’s context if it receives it, sent to that provider. That text leaves this computer. When this is off, such members can’t take tasks.')}
                </p>
              </div>
              <Switch
                id={`${base}-remote`}
                checked={form.allowRemoteModels}
                describedBy={`${base}-remote-hint`}
                onCheckedChange={(allowRemoteModels) => update({ allowRemoteModels })}
              />
            </div>
            <div>
              <label htmlFor={`${base}-instructions`} className="text-xs font-medium text-fg">{t('Instructions for the lead')}</label>
              <textarea
                id={`${base}-instructions`}
                value={form.instructions}
                rows={3}
                maxLength={TEAM_INSTRUCTIONS_MAX}
                dir="auto"
                onChange={(event) => update({ instructions: event.target.value })}
                aria-invalid={visible.instructions ? true : undefined}
                aria-describedby={describedBy(visible.instructions && `${base}-instructions-problem`, `${base}-instructions-hint`)}
                className={cn(TEXTAREA_CLASS, 'mt-1')}
              />
              <ProblemText id={`${base}-instructions-problem`} problem={visible.instructions} />
              <Hint id={`${base}-instructions-hint`}>{t('Optional. How the lead should split the work, for example whom to ask for what.')}</Hint>
            </div>
            <fieldset className="min-w-0">
              <legend className="text-xs font-medium text-fg">{t('Limits for each run')}</legend>
              <p className="mt-0.5 text-footnote text-fg-3">
                {t('Leave a field empty to use this server’s limit. A team can lower a limit, not raise it.')}
              </p>
              <div className="mt-2 grid gap-3 sm:grid-cols-2">
                {TEAM_RUN_LIMITS.map((key) => {
                  const id = `${base}-limit-${key}`;
                  const field = `limit:${key}` as const;
                  const max = limits?.[key];
                  return (
                    <div key={key} className="min-w-0">
                      <label htmlFor={id} className="text-xs font-medium text-fg">{t(RUN_LIMIT_LABELS[key])}</label>
                      <input
                        id={id}
                        type="number"
                        inputMode="numeric"
                        min={1}
                        max={max}
                        step={1}
                        value={form.limits[key]}
                        placeholder={typeof max === 'number' ? number(max) : undefined}
                        onChange={(event) => setForm((state) => ({ ...state, limits: { ...state.limits, [key]: event.target.value } }))}
                        aria-invalid={visible[field] ? true : undefined}
                        aria-describedby={describedBy(visible[field] && `${id}-problem`, `${id}-hint`)}
                        className={cn(FIELD_CLASS, 'mt-1 w-full aria-invalid:border-destructive')}
                      />
                      <ProblemText id={`${id}-problem`} problem={visible[field]} />
                      <Hint id={`${id}-hint`}>
                        {t(RUN_LIMIT_HINTS[key])}{' '}
                        {typeof max === 'number' && t('Up to {1}; empty uses {1}.', { 1: number(max) })}
                      </Hint>
                    </div>
                  );
                })}
              </div>
            </fieldset>
          </section>

          <section aria-labelledby={`${base}-schedule-heading`} className="space-y-3">
            <h3 id={`${base}-schedule-heading`} className="text-sm font-semibold text-fg">{t('Schedule')}</h3>
            <div>
              <label htmlFor={`${base}-schedule-type`} className="text-xs font-medium text-fg">{t('When it runs')}</label>
              <select
                id={`${base}-schedule-type`}
                value={form.scheduleType}
                onChange={(event) => update({ scheduleType: event.target.value as TeamScheduleType, scheduleValue: '' })}
                aria-describedby={`${base}-schedule-hint`}
                className={cn(SELECT_CLASS, 'mt-1 w-full')}
              >
                {SCHEDULE_TYPES.map((option) => <option key={option.value} value={option.value}>{t(option.label)}</option>)}
              </select>
              <Hint id={`${base}-schedule-hint`}>
                {t('Nobody can approve actions in a scheduled run, so a member’s guarded action is not done and the run ends “Review needed”.')}
              </Hint>
            </div>
            {form.scheduleType === 'interval' && (
              <div>
                <label htmlFor={`${base}-schedule-value`} className="text-xs font-medium text-fg">{t('Every how many seconds')}</label>
                <input
                  id={`${base}-schedule-value`}
                  type="number"
                  inputMode="numeric"
                  min={MIN_INTERVAL_SECONDS}
                  step={1}
                  value={form.scheduleValue}
                  onChange={(event) => update({ scheduleValue: event.target.value })}
                  aria-invalid={visible.scheduleValue ? true : undefined}
                  aria-describedby={describedBy(visible.scheduleValue && `${base}-schedule-value-problem`, `${base}-schedule-value-hint`)}
                  className={cn(FIELD_CLASS, 'mt-1 w-full aria-invalid:border-destructive')}
                />
                <ProblemText id={`${base}-schedule-value-problem`} problem={visible.scheduleValue} />
                <Hint id={`${base}-schedule-value-hint`}>
                  {parseLimit(form.scheduleValue) !== null && (parseLimit(form.scheduleValue) ?? 0) >= MIN_INTERVAL_SECONDS
                    ? t('Runs every {1}.', { 1: durationText(parseLimit(form.scheduleValue) ?? 0, t) })
                    : t('At least {1} seconds. 3600 is an hour, 86400 a day.', { 1: number(MIN_INTERVAL_SECONDS) })}
                </Hint>
              </div>
            )}
            {form.scheduleType === 'cron' && (
              <div>
                <label htmlFor={`${base}-schedule-value`} className="text-xs font-medium text-fg">{t('Cron expression')}</label>
                <input
                  id={`${base}-schedule-value`}
                  value={form.scheduleValue}
                  dir="ltr"
                  spellCheck={false}
                  autoComplete="off"
                  placeholder="0 9 * * 1"
                  onChange={(event) => update({ scheduleValue: event.target.value })}
                  aria-invalid={visible.scheduleValue ? true : undefined}
                  aria-describedby={describedBy(visible.scheduleValue && `${base}-schedule-value-problem`, `${base}-schedule-value-hint`)}
                  className={cn(FIELD_CLASS, 'mt-1 w-full font-mono aria-invalid:border-destructive')}
                />
                <ProblemText id={`${base}-schedule-value-problem`} problem={visible.scheduleValue} />
                <Hint id={`${base}-schedule-value-hint`}>
                  {t('Five fields: minute, hour, day of month, month and day of week, in the server’s time zone. “0 9 * * 1” is Mondays at 9:00.')}
                </Hint>
              </div>
            )}
            {form.scheduleType !== 'manual' && (
              <div>
                <label htmlFor={`${base}-schedule-task`} className="text-xs font-medium text-fg">{t('Task to run')}</label>
                <textarea
                  id={`${base}-schedule-task`}
                  value={form.scheduleTask}
                  rows={3}
                  maxLength={TEAM_TASK_MAX}
                  dir="auto"
                  onChange={(event) => update({ scheduleTask: event.target.value })}
                  aria-invalid={visible.scheduleTask ? true : undefined}
                  aria-describedby={describedBy(visible.scheduleTask && `${base}-schedule-task-problem`)}
                  className={cn(TEXTAREA_CLASS, 'mt-1')}
                />
                <ProblemText id={`${base}-schedule-task-problem`} problem={visible.scheduleTask} />
              </div>
            )}
          </section>

          {showProblems && problemCount > 0 && (
            <p role="alert" className="text-sm text-danger">
              {t.plural(problemCount, 'Fix {1} field before you continue.', 'Fix {1} fields before you continue.')}
            </p>
          )}

          <div className="flex flex-col-reverse gap-2 sm:flex-row sm:justify-end">
            <Button variant="outline" size="lg" className="px-4" onClick={onCancel} disabled={reviewing}>
              {t('Cancel')}
            </Button>
            <Button type="submit" size="lg" className="px-4" disabled={reviewing || agents.length === 0} focusableWhenDisabled>
              {reviewing && <Loader2 aria-hidden="true" className="animate-spin" />}
              {team ? t('Review Changes') : t('Review Team')}
            </Button>
          </div>
        </form>
      </DialogContent>
      {children}
    </Dialog>
  );
}

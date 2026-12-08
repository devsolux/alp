import {
  ApiError,
  MAX_TEAM_TEMPLATE_BYTES,
  TEAM_RUN_LIMITS,
  type CreateTeamInput,
  type Team,
  type TeamImportPreview,
  type TeamLimits,
  type TeamMemberInput,
  type TeamRunLimit,
  type TeamSchedule,
  type TeamScheduleType,
  type TeamSettings,
  type TeamStatus,
  type TeamUpdate,
} from '@/lib/api';
import { logicalArrowKey, type Direction, type Locale, type Translate } from '@/lib/locale';

// ---------------------------------------------------------------------------
// Teams page: the form, the requests it sends, and the wording
// ---------------------------------------------------------------------------
//
// Everything here is pure, so the request bodies, the checks and the
// wording are tested without a DOM. The server checks every change again;
// these checks only catch mistakes before the plan is asked for.

/** The most characters of a name, description, instructions and task (the server's limits). */
export const TEAM_NAME_MAX = 80;
export const TEAM_DESCRIPTION_MAX = 2000;
export const TEAM_INSTRUCTIONS_MAX = 4000;
export const TEAM_TASK_MAX = 4000;
export const MEMBER_TOOLS_MAX = 128;
export const MIN_INTERVAL_SECONDS = 60;

export interface TeamMemberDraft {
  agentId: string;
  /** What the member does, as the lead sees it. */
  description: string;
  tools: string[];
  /** The member also receives the lead's background context. */
  shareContext: boolean;
  /** The team this member leads, to delegate on to; '' for none. */
  leadsTeamId: string;
}

export interface TeamFormState {
  name: string;
  description: string;
  leadId: string;
  /** The lead's own tools, besides `delegate`. */
  leadTools: string[];
  /** Kept from the lead's membership; the form doesn't edit it. */
  leadDescription: string;
  members: TeamMemberDraft[];
  allowRemoteModels: boolean;
  instructions: string;
  /** Text of each run limit; '' uses the instance limit. */
  limits: Record<TeamRunLimit, string>;
  scheduleType: TeamScheduleType;
  /** Seconds for `interval`, a five-field expression for `cron`. */
  scheduleValue: string;
  scheduleTask: string;
}

const noLimits = (): Record<TeamRunLimit, string> =>
  Object.fromEntries(TEAM_RUN_LIMITS.map((key) => [key, ''])) as Record<TeamRunLimit, string>;

export function emptyTeamForm(): TeamFormState {
  return {
    name: '',
    description: '',
    leadId: '',
    leadTools: [],
    leadDescription: '',
    members: [],
    allowRemoteModels: false,
    instructions: '',
    limits: noLimits(),
    scheduleType: 'manual',
    scheduleValue: '',
    scheduleTask: '',
  };
}

/** The form for editing `team` as it is now. */
export function teamFormFromTeam(team: Team): TeamFormState {
  const lead = team.members.find((member) => member.agent_id === team.lead_agent_id);
  const limits = noLimits();
  for (const key of TEAM_RUN_LIMITS) {
    const value = team.settings[key];
    if (typeof value === 'number' && Number.isFinite(value)) limits[key] = String(value);
  }
  return {
    name: team.name,
    description: team.description,
    leadId: team.lead_agent_id,
    leadTools: [...(lead?.tool_scope ?? [])],
    leadDescription: lead?.description ?? '',
    members: team.members
      .filter((member) => member.agent_id !== team.lead_agent_id && member.active !== false)
      .map((member) => ({
        agentId: member.agent_id,
        description: member.description,
        tools: [...member.tool_scope],
        shareContext: member.share_context,
        leadsTeamId: member.leads_team_id ?? '',
      })),
    allowRemoteModels: team.settings.allow_remote_models === true,
    instructions: team.settings.instructions ?? '',
    limits,
    scheduleType: team.schedule.type,
    scheduleValue: team.schedule.type === 'manual' ? '' : team.schedule.value,
    scheduleTask: team.schedule.task,
  };
}

/**
 * The form with `agentId` as the lead. An agent that was a member leaves the
 * member list and keeps its tools as the lead's.
 */
export function withLead(form: TeamFormState, agentId: string): TeamFormState {
  if (agentId === form.leadId) return form;
  const member = form.members.find((item) => item.agentId === agentId);
  return {
    ...form,
    leadId: agentId,
    leadTools: member ? [...member.tools] : [],
    leadDescription: member ? member.description : '',
    members: form.members.filter((item) => item.agentId !== agentId),
  };
}

export function withMember(form: TeamFormState, agentId: string): TeamFormState {
  if (!agentId || agentId === form.leadId || form.members.some((item) => item.agentId === agentId)) return form;
  return {
    ...form,
    members: [...form.members, { agentId, description: '', tools: [], shareContext: false, leadsTeamId: '' }],
  };
}

export function withoutMember(form: TeamFormState, agentId: string): TeamFormState {
  return { ...form, members: form.members.filter((item) => item.agentId !== agentId) };
}

export function withMemberChange(form: TeamFormState, agentId: string, change: Partial<Omit<TeamMemberDraft, 'agentId'>>): TeamFormState {
  return {
    ...form,
    members: form.members.map((item) => (item.agentId === agentId ? { ...item, ...change } : item)),
  };
}

/** `tools` with `tool` added or removed, sorted as the server stores scopes. */
export function toggledTool(tools: readonly string[], tool: string, on: boolean): string[] {
  const next = new Set(tools);
  if (on) next.add(tool);
  else next.delete(tool);
  return [...next].sort();
}

// ---------------------------------------------------------------------------
// Checks
// ---------------------------------------------------------------------------

/** A problem with a field: an English source for t() and its values. */
export interface FormProblem {
  source: string;
  values?: Record<string, string | number>;
}

export type TeamFormField =
  | 'name'
  | 'description'
  | 'lead'
  | 'members'
  | 'instructions'
  | 'scheduleValue'
  | 'scheduleTask'
  | `limit:${TeamRunLimit}`
  | `member:${string}`;

/** A whole number above zero, or null. */
export function parseLimit(text: string): number | null {
  const value = text.trim();
  if (!/^\d+$/.test(value)) return null;
  const number = Number(value);
  return Number.isSafeInteger(number) && number > 0 ? number : null;
}

/** Five fields separated by spaces; the server checks the expression itself. */
export function looksLikeCron(value: string): boolean {
  return value.trim().split(/\s+/).filter(Boolean).length === 5;
}

/** Characters as the server counts them (code points), so an emoji counts once. */
const charCount = (text: string): number => Array.from(text).length;

/** What to fix before asking for the plan. Empty when the form can be checked by the server. */
export function teamFormProblems(
  form: TeamFormState,
  limits: TeamLimits | null,
  locale: Locale = 'en',
): Partial<Record<TeamFormField, FormProblem>> {
  const number = (value: number) => new Intl.NumberFormat(locale).format(value);
  const problems: Partial<Record<TeamFormField, FormProblem>> = {};
  const name = form.name.trim();
  if (!name) problems.name = { source: 'Enter a name for the team.' };
  else if (charCount(name) > TEAM_NAME_MAX) {
    problems.name = { source: 'Use at most {1} characters.', values: { 1: number(TEAM_NAME_MAX) } };
  }
  if (charCount(form.description) > TEAM_DESCRIPTION_MAX) {
    problems.description = { source: 'Use at most {1} characters.', values: { 1: number(TEAM_DESCRIPTION_MAX) } };
  }
  if (!form.leadId) problems.lead = { source: 'Choose the agent that leads the team.' };
  const total = form.members.length + (form.leadId ? 1 : 0);
  if (limits && total > limits.max_members) {
    problems.members = {
      source: 'A team has at most {1} agents, the lead included.',
      values: { 1: number(limits.max_members) },
    };
  }
  for (const member of form.members) {
    if (charCount(member.description) > TEAM_DESCRIPTION_MAX) {
      problems[`member:${member.agentId}`] = { source: 'Use at most {1} characters.', values: { 1: number(TEAM_DESCRIPTION_MAX) } };
    } else if (member.tools.length > MEMBER_TOOLS_MAX) {
      problems[`member:${member.agentId}`] = { source: 'Choose at most {1} tools.', values: { 1: number(MEMBER_TOOLS_MAX) } };
    }
  }
  if (charCount(form.instructions) > TEAM_INSTRUCTIONS_MAX) {
    problems.instructions = { source: 'Use at most {1} characters.', values: { 1: number(TEAM_INSTRUCTIONS_MAX) } };
  }
  for (const key of TEAM_RUN_LIMITS) {
    const text = form.limits[key].trim();
    if (!text) continue;
    const value = parseLimit(text);
    const max = limits?.[key];
    if (value === null || (typeof max === 'number' && value > max)) {
      problems[`limit:${key}`] = typeof max === 'number'
        ? { source: 'Enter a whole number from 1 to {1}, or leave it empty.', values: { 1: number(max) } }
        : { source: 'Enter a whole number above 0, or leave it empty.' };
    }
  }
  if (form.scheduleType === 'interval') {
    const seconds = parseLimit(form.scheduleValue);
    if (seconds === null || seconds < MIN_INTERVAL_SECONDS) {
      problems.scheduleValue = { source: 'Enter at least {1} seconds.', values: { 1: number(MIN_INTERVAL_SECONDS) } };
    }
  } else if (form.scheduleType === 'cron' && !looksLikeCron(form.scheduleValue)) {
    problems.scheduleValue = { source: 'Enter five fields: minute, hour, day of month, month and day of week.' };
  }
  if (form.scheduleType !== 'manual') {
    if (!form.scheduleTask.trim()) problems.scheduleTask = { source: 'Enter the task the schedule runs.' };
    else if (charCount(form.scheduleTask) > TEAM_TASK_MAX) {
      problems.scheduleTask = { source: 'Use at most {1} characters.', values: { 1: number(TEAM_TASK_MAX) } };
    }
  }
  return problems;
}

// ---------------------------------------------------------------------------
// Requests
// ---------------------------------------------------------------------------

/** Every membership the form describes, the lead first. */
export function memberInputs(form: TeamFormState): TeamMemberInput[] {
  const lead: TeamMemberInput = {
    agent: form.leadId,
    description: form.leadDescription,
    tools: [...form.leadTools].sort(),
    share_context: false,
    leads_team: null,
  };
  return [
    lead,
    ...form.members.map((member) => ({
      agent: member.agentId,
      description: member.description.trim(),
      tools: [...member.tools].sort(),
      share_context: member.shareContext,
      leads_team: member.leadsTeamId || null,
    })),
  ];
}

function formSettings(form: TeamFormState): TeamSettings {
  const settings: TeamSettings = {};
  if (form.allowRemoteModels) settings.allow_remote_models = true;
  if (form.instructions.trim()) settings.instructions = form.instructions.trim();
  for (const key of TEAM_RUN_LIMITS) {
    const value = parseLimit(form.limits[key]);
    if (value !== null) settings[key] = value;
  }
  return settings;
}

function formSchedule(form: TeamFormState): TeamSchedule {
  if (form.scheduleType === 'manual') return { type: 'manual', value: '', task: '' };
  return { type: form.scheduleType, value: form.scheduleValue.trim(), task: form.scheduleTask.trim() };
}

/** The request that creates the team the form describes. */
export function createTeamRequest(form: TeamFormState): CreateTeamInput {
  const input: CreateTeamInput = {
    name: form.name.trim(),
    lead: form.leadId,
    members: memberInputs(form),
    description: form.description.trim(),
  };
  const settings = formSettings(form);
  if (Object.keys(settings).length) input.settings = settings;
  if (form.scheduleType !== 'manual') input.schedule = formSchedule(form);
  return input;
}

const sameJson = (a: unknown, b: unknown): boolean => JSON.stringify(a) === JSON.stringify(b);

/** The memberships of `team` as `memberInputs` writes them, to compare. */
function currentInputs(team: Team): TeamMemberInput[] {
  const lead = team.members.find((member) => member.agent_id === team.lead_agent_id);
  const others = team.members.filter((member) => member.agent_id !== team.lead_agent_id && member.active !== false);
  return [
    {
      agent: team.lead_agent_id,
      description: lead?.description ?? '',
      tools: [...(lead?.tool_scope ?? [])].sort(),
      share_context: false,
      leads_team: null,
    },
    ...others.map((member) => ({
      agent: member.agent_id,
      description: member.description,
      tools: [...member.tool_scope].sort(),
      share_context: member.share_context,
      leads_team: member.leads_team_id ?? null,
    })),
  ];
}

const byAgent = (items: TeamMemberInput[]) => [...items].sort((a, b) => a.agent.localeCompare(b.agent));

/**
 * The change that turns `team` into what the form describes: only what
 * differs. Members go as the whole list; a cleared setting goes as null.
 */
export function teamUpdateRequest(team: Team, form: TeamFormState): TeamUpdate {
  const update: TeamUpdate = {};
  const name = form.name.trim();
  if (name !== team.name) update.name = name;
  const description = form.description.trim();
  if (description !== team.description) update.description = description;
  if (form.leadId !== team.lead_agent_id) update.lead = form.leadId;
  const members = memberInputs(form);
  if (!sameJson(byAgent(members), byAgent(currentInputs(team)))) update.members = members;

  const before = team.settings;
  const after = formSettings(form);
  const settings: NonNullable<TeamUpdate['settings']> = {};
  for (const key of ['allow_remote_models', 'instructions', ...TEAM_RUN_LIMITS] as const) {
    const old = key === 'allow_remote_models' ? before[key] === true || undefined : before[key];
    const next = after[key];
    if (sameJson(old ?? null, next ?? null)) continue;
    (settings as Record<string, unknown>)[key] = next ?? null;
  }
  if (Object.keys(settings).length) update.settings = settings;

  const schedule = formSchedule(form);
  const current: TeamSchedule = team.schedule.type === 'manual'
    ? { type: 'manual', value: '', task: '' }
    : { type: team.schedule.type, value: team.schedule.value, task: team.schedule.task };
  if (!sameJson(schedule, current)) update.schedule = schedule;
  return update;
}

export function isEmptyUpdate(update: TeamUpdate): boolean {
  return Object.keys(update).length === 0;
}

// ---------------------------------------------------------------------------
// Wording
// ---------------------------------------------------------------------------

/** English sources for t(): each team status. */
export const TEAM_STATUS_LABELS: Readonly<Record<TeamStatus, string>> = {
  active: 'Active',
  paused: 'Paused',
  archived: 'Archived',
};

export function teamStatusLabel(status: string): string {
  return Object.prototype.hasOwnProperty.call(TEAM_STATUS_LABELS, status)
    ? TEAM_STATUS_LABELS[status as TeamStatus]
    : status;
}

/** English sources for t(): each run limit, as people know it. */
export const RUN_LIMIT_LABELS: Readonly<Record<TeamRunLimit, string>> = {
  max_depth: 'Delegation depth',
  max_delegations: 'Delegations per run',
  max_active_delegations: 'Delegations at once',
  run_timeout_seconds: 'Time limit per run (seconds)',
  run_token_budget: 'Token budget per run',
  delegation_token_reservation: 'Tokens per delegation',
};

/** English sources for t(): what each run limit bounds. */
export const RUN_LIMIT_HINTS: Readonly<Record<TeamRunLimit, string>> = {
  max_depth: 'How many levels a task can be handed down: lead → member → member of a linked team.',
  max_delegations: 'Tasks the lead and members can hand out in one run.',
  max_active_delegations: 'Member tasks that can run at the same time.',
  run_timeout_seconds: 'How long one run may take, approvals included.',
  run_token_budget: 'Tokens all members of one run may use together.',
  delegation_token_reservation: 'Tokens set aside for each task, and the most one member reply may use.',
};

/** "2 h 30 min" for a number of seconds. */
export function durationText(totalSeconds: number, t: Translate): string {
  const hours = Math.floor(totalSeconds / 3600);
  const minutes = Math.floor((totalSeconds % 3600) / 60);
  const seconds = totalSeconds % 60;
  const parts: string[] = [];
  if (hours > 0) parts.push(t('{1} h', { 1: hours }));
  if (minutes > 0) parts.push(t('{1} min', { 1: minutes }));
  if (seconds > 0 || parts.length === 0) parts.push(t('{1} s', { 1: seconds }));
  return parts.join(' ');
}

/** The schedule in words: “Manual”, “Every 1 h”, “Cron: 0 9 * * 1”. */
export function scheduleText(schedule: Pick<TeamSchedule, 'type' | 'value'>, t: Translate): string {
  if (schedule.type === 'interval') {
    const seconds = parseLimit(String(schedule.value));
    return seconds === null ? t('Every {1}', { 1: schedule.value }) : t('Every {1}', { 1: durationText(seconds, t) });
  }
  if (schedule.type === 'cron') return t('Cron: {1}', { 1: schedule.value });
  return t('Manual');
}

/** The data a member receives, in words. */
export function scopeDataText(data: readonly string[], t: Translate): string {
  return data.includes('lead context') ? t('The task and the lead’s context') : t('The task only');
}

/** Where an agent's model runs, in words. */
export function providerText(agent: { remote: boolean; provider: string }, t: Translate): string {
  return agent.remote ? t('At {1}', { 1: agent.provider }) : t('On this computer');
}

/** Who made a change or started a run, in words; an unknown actor as it is. */
export function actorText(actor: string, t: Translate): string {
  const kind = actor.split(':', 1)[0];
  switch (kind) {
    case 'api':
      return t('An API client');
    case 'operator':
      return t('The operator');
    case 'cli':
      return t('The command line');
    case 'chat':
      return t('Chat');
    case 'scheduler':
      return t('The schedule');
    default:
      return actor;
  }
}

/** English sources for t(): what started a run. */
export const TRIGGER_LABELS: Readonly<Record<string, string>> = {
  api: 'Web or API',
  cli: 'Command line',
  chat: 'Chat',
  schedule: 'Schedule',
};

export function triggerLabel(trigger: string): string {
  return Object.prototype.hasOwnProperty.call(TRIGGER_LABELS, trigger) ? TRIGGER_LABELS[trigger] : trigger;
}

/** What to say when a teams request failed. Revision conflicts are handled by the review. */
export function teamErrorMessage(error: unknown, t: Translate, locale: Locale = 'en'): string {
  if (!(error instanceof ApiError)) {
    return error instanceof Error && error.message ? error.message : t('Something went wrong. Try again.');
  }
  switch (error.code) {
    case 'unreachable':
      return t('Couldn’t reach the ALP server. Check that it’s running, then try again.');
    case 'teams_disabled':
      return t('Teams are turned off on this server. Turn them on in the [teams] section of config.toml, then restart the ALP server.');
    case 'operator_required':
      return t('Sign in as the operator to do this.');
    case 'operator_unavailable':
      return t('This server doesn’t offer operator sessions, so this can’t be changed from here.');
    case 'agents_unavailable':
      return t('Agent management is turned off on this server, so teams can’t run.');
    case 'team_not_found':
      return t('This team no longer exists.');
    case 'team_archived':
      return t('This team is archived, so it can’t be changed or run.');
    case 'name_taken':
      return t('Another team already has this name. Choose a different name.');
    case 'team_not_active':
      return t('The team is paused. Resume it, then run it again.');
    case 'busy':
      return error.status === 429
        ? t('Too many team runs are running. Try again when one finishes.')
        : error.message || t('Something went wrong. Try again.');
    case 'idempotency_conflict':
      return t('This request was already used to start a different run. Try again.');
    case 'task_required':
      return t('Enter a task for the team.');
    case 'task_too_long':
      return t('A task has at most {1} characters.', { 1: new Intl.NumberFormat(locale).format(TEAM_TASK_MAX) });
    case 'not_running':
      return t('The run has already ended.');
    case 'run_not_found':
      return t('This run no longer exists.');
    case 'template_not_found':
      return t('ALP doesn’t have this template.');
    case 'invalid_template':
      return t('ALP can’t read this template: {1}', { 1: error.message });
    default:
      return error.message || t('Something went wrong. Try again.');
  }
}

// ---------------------------------------------------------------------------
// Templates
// ---------------------------------------------------------------------------

/** The member keys of a template preview: the template's order when known, else as the server sent them. */
export function importMemberKeys(preview: TeamImportPreview, templateKeys: readonly string[] = []): string[] {
  const keys = [...templateKeys];
  for (const key of [...Object.keys(preview.mapping), ...preview.missing_agents.map((item) => item.key)]) {
    if (!keys.includes(key)) keys.push(key);
  }
  return keys;
}

/** The mapping to send: the person's choices only; an unchosen key keeps the server's match. */
export function importMapping(choices: Readonly<Record<string, string>>): Record<string, string> {
  return Object.fromEntries(Object.entries(choices).filter(([, agentId]) => agentId));
}

/** The agent a key maps to now: the person's choice, else the server's match, else ''. */
export function mappedAgent(preview: TeamImportPreview | null, choices: Readonly<Record<string, string>>, key: string): string {
  return choices[key] || preview?.mapping[key] || '';
}

/** The size of `text` in bytes, as the server counts it. */
export function byteLength(text: string): number {
  return new TextEncoder().encode(text).length;
}

/** Why a template can't be sent, or null. */
export function templateTextProblem(text: string): FormProblem | null {
  if (!text.trim()) return { source: 'Paste a template or choose a file.' };
  if (byteLength(text) > MAX_TEAM_TEMPLATE_BYTES) return { source: 'A template is at most 256 KiB.' };
  return null;
}

/** The Agents page tab where `service` is granted: `mcp:` servers or `connector:` connectors. */
export function serviceTab(service: string): 'mcp' | 'connectors' {
  return service.startsWith('connector:') ? 'connectors' : 'mcp';
}

/**
 * `<team name>.toml`, safe on every file system. Bidirectional controls are
 * dropped, so the name reads as what it is; the desktop app refuses them.
 */
export function teamFileName(name: string): string {
  const cleaned = name
    .replace(/[\u200e\u200f\u202a-\u202e\u2066-\u2069]/g, '')
    .replace(/[\\/:*?"<>|\u0000-\u001f\u007f-\u009f]+/g, '-')
    .replace(/\s+/g, ' ')
    .replace(/^[\s.-]+|[\s.-]+$/g, '');
  // Cut by character, not UTF-16 unit, so an emoji is never split in half.
  const safe = Array.from(cleaned).slice(0, 100).join('').replace(/[\s.-]+$/, '');
  return `${safe || 'team'}.toml`;
}

// ---------------------------------------------------------------------------
// Runs
// ---------------------------------------------------------------------------

/** A new key for one run request: a retried request with it returns the same run. */
export function newIdempotencyKey(
  random: (bytes: Uint8Array<ArrayBuffer>) => Uint8Array<ArrayBuffer> = (bytes) => crypto.getRandomValues(bytes),
): string {
  const bytes = random(new Uint8Array(16));
  return `web-${Array.from(bytes, (byte) => byte.toString(16).padStart(2, '0')).join('')}`;
}

/** The idempotency key of the submission in flight, and the task it is for. */
export interface SubmissionKey {
  task: string;
  key: string;
}

/** The key for submitting `task`: the pending one when it is for the same task, else a new one. */
export function submissionKey(
  pending: SubmissionKey | null,
  task: string,
  newKey: () => string = newIdempotencyKey,
): SubmissionKey {
  return pending && pending.task === task ? pending : { task, key: newKey() };
}

/**
 * Whether a failed start may have started the run anyway: no answer came
 * back. Retrying it with the same key then returns that run instead of a
 * second one.
 */
export function startMayHaveRun(error: unknown): boolean {
  return error instanceof ApiError && error.code === 'unreachable';
}

// ---------------------------------------------------------------------------
// Tabs
// ---------------------------------------------------------------------------

/**
 * The tab a key press selects in a horizontal tab list, in the reading
 * direction of the interface, or null for other keys. Arrows wrap; Home and
 * End jump to the ends.
 */
export function tabForKey<T extends string>(key: string, tabs: readonly T[], active: T, direction: Direction): T | null {
  const count = tabs.length;
  const current = tabs.indexOf(active);
  if (count === 0) return null;
  switch (logicalArrowKey(key, direction)) {
    case 'ArrowRight':
      return tabs[(current + 1) % count];
    case 'ArrowLeft':
      return tabs[(current - 1 + count) % count];
    case 'Home':
      return tabs[0];
    case 'End':
      return tabs[count - 1];
    default:
      return null;
  }
}

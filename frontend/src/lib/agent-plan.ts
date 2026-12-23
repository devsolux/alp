import {
  ApiError,
  type AgentConfigField,
  type AgentConfigPatch,
  type AgentConnectorGrantChange,
  type AgentGrantChanges,
  type AgentGrantKind,
  type AgentPlan,
  type AgentPlanGrant,
  type AgentSkillGrantChange,
  type AgentToolGrantChange,
} from '@/lib/api';
import type { Translate } from '@/lib/locale';

// ---------------------------------------------------------------------------
// Managed-agent changes: config patches, grant drafts and plans
// ---------------------------------------------------------------------------
//
// Every change to a managed agent is previewed first (`dry_run`), shown as
// the server's plan, then applied with the revision the plan was made for.
// Everything here is pure, so the wording and the request bodies are tested
// without a DOM.

/** True when the agent changed since the edit or plan was prepared. */
export function isRevisionConflict(error: unknown): boolean {
  return error instanceof ApiError && error.status === 409 && error.code === 'revision_conflict';
}

const sameValue = (a: unknown, b: unknown): boolean => JSON.stringify(a ?? null) === JSON.stringify(b ?? null);

/**
 * The PATCH that turns `current` into `next`: only the fields that change.
 * An emptied text field clears the setting (`null`).
 */
export function configPatch(
  current: Readonly<Record<string, unknown>>,
  next: Readonly<Partial<Record<AgentConfigField, unknown>>>,
): AgentConfigPatch {
  const patch: AgentConfigPatch = {};
  for (const [key, raw] of Object.entries(next) as [AgentConfigField, unknown][]) {
    const value = typeof raw === 'string' ? raw.trim() : raw;
    const before = current[key];
    if (value === '' || value === undefined || value === null) {
      if (before !== undefined && before !== null && before !== '') patch[key] = null;
      continue;
    }
    if (!sameValue(before, value)) patch[key] = value;
  }
  return patch;
}

// ---------------------------------------------------------------------------
// Grant drafts
// ---------------------------------------------------------------------------

/** Unsaved grant changes, by kind and ID. */
export interface GrantDraft {
  skills: Record<string, AgentSkillGrantChange>;
  mcp: Record<string, AgentToolGrantChange>;
  config_mcp: Record<string, AgentToolGrantChange>;
  connectors: Record<string, AgentConnectorGrantChange>;
}

type ChangeOf<K extends AgentGrantKind> = GrantDraft[K][string];

export function emptyGrantDraft(): GrantDraft {
  return { skills: {}, mcp: {}, config_mcp: {}, connectors: {} };
}

/**
 * `draft` with `change` merged into the pending change for its ID. A
 * removal replaces whatever was pending; a later change after a pending
 * removal replaces the removal.
 */
export function withGrantChange<K extends AgentGrantKind>(draft: GrantDraft, kind: K, change: ChangeOf<K>): GrantDraft {
  const previous = draft[kind][change.id] as ChangeOf<K> | undefined;
  const merged = change.remove || !previous || previous.remove ? change : { ...previous, ...change };
  return { ...draft, [kind]: { ...draft[kind], [change.id]: merged } };
}

/** `draft` without the pending change for `id`. */
export function withoutGrantChange(draft: GrantDraft, kind: AgentGrantKind, id: string): GrantDraft {
  if (!(id in draft[kind])) return draft;
  const next = { ...draft[kind] };
  delete next[id];
  return { ...draft, [kind]: next };
}

export function grantDraftSize(draft: GrantDraft): number {
  return (Object.keys(draft) as AgentGrantKind[]).reduce((sum, kind) => sum + Object.keys(draft[kind]).length, 0);
}

/** The request body for the pending changes; kinds without changes are left out. */
export function grantDraftRequest(draft: GrantDraft): AgentGrantChanges {
  const request: AgentGrantChanges = {};
  for (const kind of ['skills', 'mcp', 'config_mcp', 'connectors'] as const) {
    const changes = Object.values(draft[kind]);
    if (changes.length) (request as Record<string, unknown>)[kind] = changes;
  }
  return request;
}

/** A tool grant as the server stores it (null: every permitted tool), or null when not granted. */
export interface ToolGrantState {
  active: boolean;
  tools: string[] | null;
  search?: boolean;
}

/** What a row shows: the saved grant with the pending change applied. */
export interface EffectiveGrant extends ToolGrantState {
  granted: boolean;
  /** The row has an unsaved change. */
  pending: boolean;
  /** The pending change revokes the grant. */
  revoking: boolean;
  /** The pending change grants it for the first time. */
  adding: boolean;
}

export function effectiveGrant(
  saved: ToolGrantState | null,
  change: AgentToolGrantChange | AgentConnectorGrantChange | undefined,
): EffectiveGrant {
  if (!change) {
    return saved
      ? { ...saved, granted: true, pending: false, revoking: false, adding: false }
      : { active: false, tools: null, granted: false, pending: false, revoking: false, adding: false };
  }
  if (change.remove) {
    return { ...(saved ?? { active: false, tools: null }), granted: false, pending: true, revoking: true, adding: false };
  }
  const base: ToolGrantState = saved ?? { active: true, tools: null, search: true };
  const search = 'search' in change && change.search !== undefined ? change.search : base.search;
  return {
    active: change.active ?? base.active,
    tools: change.tools !== undefined ? change.tools : base.tools,
    ...(search !== undefined ? { search } : {}),
    granted: true,
    pending: true,
    revoking: false,
    adding: !saved,
  };
}

// ---------------------------------------------------------------------------
// Plan wording
// ---------------------------------------------------------------------------

/** English sources for t(): the config fields as people know them. */
export const CONFIG_FIELD_LABELS: Readonly<Record<AgentConfigField, string>> = {
  instruction: 'Instruction',
  system_prompt: 'System prompt',
  model: 'Model',
  temperature: 'Temperature',
  top_p: 'Top-p',
  top_k: 'Top-k',
  min_p: 'Min-p',
  repetition_penalty: 'Repetition penalty',
  frequency_penalty: 'Frequency penalty',
  presence_penalty: 'Presence penalty',
  stop: 'Texts that end an answer',
  max_tokens: 'Maximum answer length',
  max_turns: 'Maximum steps per run',
  timeout_seconds: 'Time limit per run',
  schedule_type: 'Schedule',
  schedule_value: 'Schedule value',
  timezone: 'Time zone',
  max_total_tokens: 'Token budget',
  max_stall_retries: 'Retries when stalled',
  tools: 'Tools',
  mcp_tools: 'MCP tools',
  connector_tools: 'Connector tools',
  learning_enabled: 'Learning',
  learning_schedule: 'Learning schedule',
  router_policy: 'Router policy',
  memory_extraction: 'Memory extraction',
  observation_compression: 'Observation compression',
  retrieval_strategy: 'Retrieval strategy',
  task_decomposition: 'Task decomposition',
  icon: 'Icon',
};

const MAX_VALUE_CHARS = 120;

/** A setting's value in a plan line. */
export function planValue(value: unknown, t: Translate): string {
  if (value === null || value === undefined || value === '') return t('not set');
  if (typeof value === 'boolean') return value ? t('On') : t('Off');
  if (typeof value === 'number') return String(value);
  if (typeof value === 'string') {
    const short = value.length > MAX_VALUE_CHARS ? `${value.slice(0, MAX_VALUE_CHARS)}…` : value;
    return `“${short}”`;
  }
  if (Array.isArray(value)) {
    if (value.length === 0) return t('none');
    return value.map((item) => (typeof item === 'string' ? item : JSON.stringify(item))).join(', ');
  }
  const json = JSON.stringify(value);
  return json.length > MAX_VALUE_CHARS ? `${json.slice(0, MAX_VALUE_CHARS)}…` : json;
}

function fieldLabel(key: string, t: Translate): string {
  return Object.prototype.hasOwnProperty.call(CONFIG_FIELD_LABELS, key)
    ? t(CONFIG_FIELD_LABELS[key as AgentConfigField])
    : key;
}

const asRecord = (value: unknown): Record<string, unknown> | null =>
  value && typeof value === 'object' && !Array.isArray(value) ? (value as Record<string, unknown>) : null;

/** The names a plan shows for grant IDs, when the caller knows them. */
export type GrantNames = (kind: AgentGrantKind, id: string) => string | undefined;

function grantTarget(grant: Pick<AgentPlanGrant, 'kind' | 'id'>, t: Translate, names?: GrantNames): string {
  const name = names?.(grant.kind, grant.id) ?? grant.id;
  switch (grant.kind) {
    case 'skills':
      return t('skill {1}', { 1: name });
    case 'mcp':
      return t('MCP server {1}', { 1: name });
    case 'config_mcp':
      return t('MCP server {1} from config.toml', { 1: name });
    default:
      return t('connector {1}', { 1: name });
  }
}

function toolsText(tools: string[] | null, t: Translate): string {
  if (tools === null) return t('every tool it permits');
  if (tools.length === 0) return t('no tools');
  return t.plural(tools.length, '{1} tool', '{1} tools');
}

/** The details of one grant change: tools, on or off, search and slots. */
function grantDetails(after: AgentPlanGrant['after'], t: Translate): string[] {
  const details: string[] = [];
  if (after.active !== undefined) details.push(after.active ? t('on') : t('off'));
  if (after.tools !== undefined) details.push(toolsText(after.tools, t));
  if (after.search !== undefined) details.push(after.search ? t('searches its data') : t('doesn’t search its data'));
  for (const [slot, server] of Object.entries(after.slots ?? {})) {
    details.push(server ? t('slot {1} uses {2}', { 1: slot, 2: server }) : t('slot {1} unbound', { 1: slot }));
  }
  return details;
}

function grantLine(grant: AgentPlanGrant, t: Translate, names?: GrantNames): string {
  const target = grantTarget(grant, t, names);
  const line = grant.op === 'add'
    ? t('Grant {1}', { 1: target })
    : grant.op === 'remove'
      ? t('Revoke {1}', { 1: target })
      : t('Change {1}', { 1: target });
  const details = grant.op === 'remove' ? [] : grantDetails(grant.after ?? {}, t);
  return details.length ? `${line} (${details.join(', ')})` : line;
}

/** Lines of the settings part of a plan. */
function diffLines(plan: AgentPlan, t: Translate): string[] {
  const lines: string[] = [];
  const diff = plan.diff ?? {};
  const pair = (value: unknown) => asRecord(value);
  if (plan.action === 'create') {
    lines.push(t('Create the agent {1}', { 1: `“${plan.name}”` }));
    const config = asRecord(pair(diff.config)?.after) ?? {};
    for (const [key, value] of Object.entries(config)) {
      lines.push(t('{1}: {2}', { 1: fieldLabel(key, t), 2: planValue(value, t) }));
    }
    return lines;
  }
  if (plan.action === 'archive') {
    lines.push(t('Archive the agent {1}', { 1: `“${plan.name}”` }));
    return lines;
  }
  const name = pair(diff.name);
  if (name) lines.push(t('Name: {1} → {2}', { 1: planValue(name.before, t), 2: planValue(name.after, t) }));
  const type = pair(diff.agent_type);
  if (type) lines.push(t('Agent type: {1} → {2}', { 1: planValue(type.before, t), 2: planValue(type.after, t) }));
  for (const [key, change] of Object.entries(asRecord(diff.config) ?? {})) {
    const values = asRecord(change);
    if (!values) continue;
    lines.push(t('{1}: {2} → {3}', { 1: fieldLabel(key, t), 2: planValue(values.before, t), 3: planValue(values.after, t) }));
  }
  return lines;
}

/** How each unbound MCP slot of a skill could be bound. */
function suggestionLines(plan: AgentPlan, t: Translate, names?: GrantNames): string[] {
  const lines: string[] = [];
  for (const [skill, slots] of Object.entries(plan.suggestions ?? {})) {
    for (const [slot, hint] of Object.entries(slots ?? {})) {
      if (hint?.suggested) {
        const server = names?.('mcp', hint.suggested) ?? hint.suggested;
        lines.push(t('Skill {1}: slot {2} could use {3}', { 1: skill, 2: slot, 3: server }));
      } else {
        lines.push(t('Skill {1}: choose a server for slot {2}', { 1: skill, 2: slot }));
      }
    }
  }
  return lines;
}

export interface PlanText {
  /** One line per setting and grant that changes. */
  changes: string[];
  /** The server's warnings, as it wrote them. */
  warnings: string[];
  /** Unbound skill slots and how to bind them. */
  hints: string[];
  /** The plan changes nothing. */
  empty: boolean;
}

/** A plan as lines to read before applying it. */
export function agentPlanText(plan: AgentPlan, t: Translate, names?: GrantNames): PlanText {
  const changes = [...diffLines(plan, t), ...(plan.grants ?? []).map((grant) => grantLine(grant, t, names))];
  return {
    changes,
    warnings: [...(plan.warnings ?? [])],
    hints: suggestionLines(plan, t, names),
    empty: plan.empty || changes.length === 0,
  };
}

// ---------------------------------------------------------------------------
// Skill assignments
// ---------------------------------------------------------------------------

/** A skill assignment as stored, or null when the skill isn't assigned. */
export interface SkillGrantState {
  active: boolean;
  /** Slot → server ID. */
  slots: Readonly<Record<string, string>>;
}

/** What a skill row shows: the saved assignment with the pending change applied. */
export interface EffectiveSkillGrant extends SkillGrantState {
  assigned: boolean;
  pending: boolean;
  revoking: boolean;
  adding: boolean;
}

export function effectiveSkillGrant(
  saved: SkillGrantState | null,
  change: AgentSkillGrantChange | undefined,
): EffectiveSkillGrant {
  if (!change) {
    return saved
      ? { ...saved, assigned: true, pending: false, revoking: false, adding: false }
      : { active: false, slots: {}, assigned: false, pending: false, revoking: false, adding: false };
  }
  if (change.remove) {
    return { ...(saved ?? { active: false, slots: {} }), assigned: false, pending: true, revoking: true, adding: false };
  }
  const slots: Record<string, string> = { ...(saved?.slots ?? {}) };
  for (const [slot, server] of Object.entries(change.slots ?? {})) {
    if (server) slots[slot] = server;
    else delete slots[slot];
  }
  return {
    active: change.active ?? saved?.active ?? true,
    slots,
    assigned: true,
    pending: true,
    revoking: false,
    adding: !saved,
  };
}

/** An MCP server a skill slot can use: a managed ID or `config:<lower-case name>`. */
export interface SlotServer {
  id: string;
  name: string;
  /** The agent is granted the server, so the slot's tools reach it. */
  granted: boolean;
}

/**
 * The server for `slot` when exactly one server is named like it, as the
 * server suggests in a plan; otherwise null.
 */
export function suggestedSlotServer(slot: string, servers: readonly SlotServer[]): string | null {
  const matches = servers.filter((server) => server.name.trim().toLowerCase() === slot);
  return matches.length === 1 ? matches[0].id : null;
}

/** The MCP slots of a skill: required ones first, each once. */
export function skillSlots(
  requirements: { requires: { mcp: { slot: string }[] }; optional: { mcp: { slot: string }[] } } | null | undefined,
): { slot: string; required: boolean }[] {
  if (!requirements) return [];
  const seen = new Set<string>();
  const out: { slot: string; required: boolean }[] = [];
  for (const [list, required] of [[requirements.requires?.mcp ?? [], true], [requirements.optional?.mcp ?? [], false]] as const) {
    for (const entry of list) {
      if (!entry?.slot || seen.has(entry.slot)) continue;
      seen.add(entry.slot);
      out.push({ slot: entry.slot, required });
    }
  }
  return out;
}

import type { DelegationStatus, TeamDelegation, TeamRun, TeamRunDetail, TeamRunStatus } from '@/lib/api';
import {
  applyApprovalDecision,
  parseApprovalDecision,
  parseApprovalRequired,
  upsertApproval,
  type ApprovalDecision,
} from '@/lib/approvals';
import { parseToolCallEnd, parseToolCallStart, type ToolCallEnd, type ToolCallStart } from '@/lib/tool-call';
import type { ToolApproval } from '@/types';

// ---------------------------------------------------------------------------
// A team run as it streams: events, the live delegation tree, polling
// ---------------------------------------------------------------------------
//
// `POST /v1/teams/{id}/runs` with `stream: true` sends the run record, then
// delegation, tool and approval events as they happen, and ends with `done`
// (the run and its delegation tree) or `error`. Delegations of one run run
// in parallel, so an end can arrive before its start reached this client, and
// a child's events before its parent's. A delegation's events name the
// member's own run (`member_run_id`); the member's approval requests carry it
// as their `run_id`, which places each request under its delegation.
// Everything here is pure, so the parsing and the tree are tested without a
// DOM.

/** The fields every delegation event carries. */
export interface DelegationEventInfo {
  delegationId: string;
  parentId: string | null;
  teamRunId: string;
  teamId: string;
  fromAgentId: string;
  agentId: string;
  agentName: string;
  depth: number;
  /** The member's run, which its own events carry as `run_id`; '' for a refused delegation. */
  memberRunId: string;
}

export type TeamRunEvent =
  | { type: 'team_run'; run: TeamRun }
  | { type: 'team_run_start'; teamRunId: string; teamId: string; teamName: string; leadAgentId: string; trigger: string }
  | { type: 'delegation_start'; delegation: DelegationEventInfo; task: string }
  | {
    type: 'delegation_end';
    delegation: DelegationEventInfo;
    status: string;
    reason: string;
    tokens: number | null;
    durationSeconds: number | null;
    traceId: string;
    result: string;
    /** Present when the end carries the task, as a refusal does after its start. */
    task: string;
  }
  | { type: 'tool_call_start'; call: ToolCallStart; runId: string }
  | { type: 'tool_call_end'; call: ToolCallEnd; runId: string }
  | { type: 'approval_required'; approval: ToolApproval }
  | { type: 'approval_decision'; decision: ApprovalDecision }
  | { type: 'team_run_end'; status: string; reason: string; tokens: number | null; delegations: number | null }
  | { type: 'done'; detail: TeamRunDetail }
  | { type: 'error'; message: string };

const asRecord = (value: unknown): Record<string, unknown> | null =>
  value && typeof value === 'object' && !Array.isArray(value) ? (value as Record<string, unknown>) : null;

const text = (value: unknown): string => (typeof value === 'string' ? value : '');

const count = (value: unknown): number | null =>
  typeof value === 'number' && Number.isFinite(value) ? value : null;

function delegationInfo(data: Record<string, unknown>): DelegationEventInfo | null {
  const delegationId = text(data.delegation_id);
  const agentId = text(data.agent_id);
  if (!delegationId || !agentId) return null;
  return {
    delegationId,
    parentId: text(data.parent_delegation_id) || null,
    teamRunId: text(data.team_run_id),
    teamId: text(data.team_id),
    fromAgentId: text(data.from_agent_id),
    agentId,
    agentName: text(data.agent_name) || agentId,
    depth: count(data.depth) ?? 1,
    memberRunId: text(data.member_run_id),
  };
}

function isRun(value: unknown): value is TeamRun {
  const run = asRecord(value);
  return !!run && typeof run.id === 'string' && !!run.id && typeof run.status === 'string';
}

/** One stream event, or null when it is not one this client shows. */
export function parseTeamRunEvent(name: string | undefined, value: unknown, receivedAt: number = Date.now()): TeamRunEvent | null {
  const data = asRecord(value);
  if (!data) return null;
  switch (name) {
    case 'team_run':
      return isRun(data.run) ? { type: 'team_run', run: data.run } : null;
    case 'team_run_start':
      return {
        type: 'team_run_start',
        teamRunId: text(data.team_run_id),
        teamId: text(data.team_id),
        teamName: text(data.team_name),
        leadAgentId: text(data.lead_agent_id),
        trigger: text(data.trigger),
      };
    case 'delegation_start': {
      const delegation = delegationInfo(data);
      return delegation ? { type: 'delegation_start', delegation, task: text(data.task) } : null;
    }
    case 'delegation_end': {
      const delegation = delegationInfo(data);
      if (!delegation) return null;
      return {
        type: 'delegation_end',
        delegation,
        status: text(data.status) || 'failed',
        reason: text(data.reason),
        tokens: count(data.tokens),
        durationSeconds: count(data.duration),
        traceId: text(data.trace_id),
        result: text(data.result),
        task: text(data.task),
      };
    }
    case 'tool_call_start': {
      const call = parseToolCallStart(data);
      return call ? { type: 'tool_call_start', call, runId: text(data.run_id) } : null;
    }
    case 'tool_call_end': {
      const call = parseToolCallEnd(data);
      return call ? { type: 'tool_call_end', call, runId: text(data.run_id) } : null;
    }
    case 'approval_required': {
      const approval = parseApprovalRequired(data, receivedAt);
      return approval ? { type: 'approval_required', approval } : null;
    }
    case 'approval_decision': {
      const decision = parseApprovalDecision(data);
      return decision ? { type: 'approval_decision', decision } : null;
    }
    case 'team_run_end':
      return {
        type: 'team_run_end',
        status: text(data.status) || 'failed',
        reason: text(data.reason),
        tokens: count(data.tokens),
        delegations: count(data.delegations),
      };
    case 'done': {
      if (!isRun(data.run)) return null;
      return {
        type: 'done',
        detail: {
          run: data.run,
          delegations: Array.isArray(data.delegations) ? (data.delegations as TeamDelegation[]) : [],
          budget: (asRecord(data.budget) as TeamRunDetail['budget']) ?? null,
        },
      };
    }
    case 'error':
      return { type: 'error', message: text(data.message) };
    default:
      return null;
  }
}

// ---------------------------------------------------------------------------
// The live state
// ---------------------------------------------------------------------------

export interface LiveDelegation {
  id: string;
  parentId: string | null;
  agentId: string;
  agentName: string;
  fromAgentId: string;
  depth: number;
  /** The member's run, for placing its approval requests; '' for a refused delegation. */
  memberRunId: string;
  task: string;
  /** `running` until its end arrives. */
  status: string;
  reason: string;
  tokens: number | null;
  durationSeconds: number | null;
  traceId: string;
  result: string;
  ended: boolean;
}

export interface TeamRunLive {
  /** The run record, from `team_run` and then `done`. */
  run: TeamRun | null;
  /** True once `team_run_end`, `done` or `error` arrived. */
  ended: boolean;
  /** The run's final status, from `team_run_end` or `done`. */
  status: string | null;
  reason: string;
  tokens: number | null;
  delegationCount: number | null;
  delegations: Readonly<Record<string, LiveDelegation>>;
  /** Delegation IDs in the order they first arrived. */
  order: readonly string[];
  /** Every approval request of the run, in arrival order; `placeApprovals` groups them. */
  approvals: readonly ToolApproval[];
  /** Tool calls running now, across the lead and every member. */
  runningTools: number;
  /** The tool called most recently. */
  lastTool: string;
  /** The run and its delegation tree as the server stored them (`done`). */
  detail: TeamRunDetail | null;
  /** The stream's `error` message. */
  error: string | null;
  /** The delegation that started or ended last, for the live region. */
  latest: { kind: 'start' | 'end'; id: string; seq: number } | null;
}

export const INITIAL_TEAM_RUN: TeamRunLive = {
  run: null,
  ended: false,
  status: null,
  reason: '',
  tokens: null,
  delegationCount: null,
  delegations: {},
  order: [],
  approvals: [],
  runningTools: 0,
  lastTool: '',
  detail: null,
  error: null,
  latest: null,
};

function withDelegation(state: TeamRunLive, next: LiveDelegation, kind: 'start' | 'end'): TeamRunLive {
  const known = Object.prototype.hasOwnProperty.call(state.delegations, next.id);
  return {
    ...state,
    delegations: { ...state.delegations, [next.id]: next },
    order: known ? state.order : [...state.order, next.id],
    latest: { kind, id: next.id, seq: (state.latest?.seq ?? 0) + 1 },
  };
}

function fromInfo(info: DelegationEventInfo): LiveDelegation {
  return {
    id: info.delegationId,
    parentId: info.parentId,
    agentId: info.agentId,
    agentName: info.agentName,
    fromAgentId: info.fromAgentId,
    depth: info.depth,
    memberRunId: info.memberRunId,
    task: '',
    status: 'running',
    reason: '',
    tokens: null,
    durationSeconds: null,
    traceId: '',
    result: '',
    ended: false,
  };
}

/** A stream event, or `reset` before a new run. */
export type TeamRunAction = TeamRunEvent | { type: 'reset' };

/** `state` with `event` applied. */
export function teamRunReducer(state: TeamRunLive, event: TeamRunAction): TeamRunLive {
  switch (event.type) {
    case 'reset':
      return INITIAL_TEAM_RUN;
    case 'team_run':
      return { ...state, run: event.run };
    case 'team_run_start':
      return state;
    case 'delegation_start': {
      const id = event.delegation.delegationId;
      const current = state.delegations[id];
      // An end that arrived first already holds the outcome: keep it.
      if (current?.ended) {
        return current.task ? state : withDelegation(state, { ...current, task: event.task }, 'start');
      }
      return withDelegation(state, { ...(current ?? fromInfo(event.delegation)), task: event.task }, 'start');
    }
    case 'delegation_end': {
      const id = event.delegation.delegationId;
      const current = state.delegations[id] ?? fromInfo(event.delegation);
      return withDelegation(
        state,
        {
          ...current,
          memberRunId: current.memberRunId || event.delegation.memberRunId,
          task: current.task || event.task,
          status: event.status,
          reason: event.reason,
          tokens: event.tokens,
          durationSeconds: event.durationSeconds,
          traceId: event.traceId,
          result: event.result,
          ended: true,
        },
        'end',
      );
    }
    case 'tool_call_start':
      return { ...state, runningTools: state.runningTools + 1, lastTool: event.call.tool };
    case 'tool_call_end':
      return { ...state, runningTools: Math.max(0, state.runningTools - 1) };
    case 'approval_required':
      return { ...state, approvals: upsertApproval(state.approvals, event.approval) };
    case 'approval_decision':
      return { ...state, approvals: applyApprovalDecision(state.approvals, event.decision) };
    case 'team_run_end':
      return {
        ...state,
        ended: true,
        status: event.status,
        reason: event.reason,
        tokens: event.tokens,
        delegationCount: event.delegations,
        runningTools: 0,
      };
    case 'done':
      return {
        ...state,
        ended: true,
        run: event.detail.run,
        detail: event.detail,
        status: event.detail.run.status,
        reason: event.detail.run.reason,
        tokens: event.detail.run.tokens_used,
        delegationCount: event.detail.run.delegations,
        runningTools: 0,
      };
    case 'error':
      return { ...state, ended: true, error: event.message, runningTools: 0 };
    default:
      return state;
  }
}

// ---------------------------------------------------------------------------
// The tree
// ---------------------------------------------------------------------------

/** One delegation as the tree shows it, live or stored. */
export interface DelegationNode {
  id: string;
  agentId: string;
  agentName: string;
  depth: number;
  task: string;
  status: string;
  reason: string;
  /** Tokens the member used; null while it runs or when unknown. */
  tokens: number | null;
  result: string;
  traceId: string;
  children: DelegationNode[];
}

/**
 * The live delegations nested under their parent, in the order they
 * arrived. A delegation whose parent has not arrived yet is shown at the top
 * level until it does.
 */
export function liveDelegationTree(state: Pick<TeamRunLive, 'delegations' | 'order'>): DelegationNode[] {
  const nodes = new Map<string, DelegationNode>();
  for (const id of state.order) {
    const item = state.delegations[id];
    if (!item) continue;
    nodes.set(id, {
      id,
      agentId: item.agentId,
      agentName: item.agentName,
      depth: item.depth,
      task: item.task,
      status: item.status,
      reason: item.reason,
      tokens: item.tokens,
      result: item.result,
      traceId: item.traceId,
      children: [],
    });
  }
  const roots: DelegationNode[] = [];
  for (const id of state.order) {
    const node = nodes.get(id);
    if (!node) continue;
    const parentId = state.delegations[id]?.parentId;
    const parent = parentId && parentId !== id ? nodes.get(parentId) : undefined;
    (parent ? parent.children : roots).push(node);
  }
  return roots;
}

/** The stored tree of `GET /v1/teams/runs/{id}`, with agent names where they are known. */
export function storedDelegationTree(
  delegations: readonly TeamDelegation[],
  names: Readonly<Record<string, string>> = {},
): DelegationNode[] {
  const convert = (item: TeamDelegation): DelegationNode => ({
    id: item.id,
    agentId: item.agent_id,
    agentName: names[item.agent_id] ?? item.agent_id,
    depth: item.depth,
    task: item.task,
    status: item.status,
    reason: item.reason,
    tokens: item.status === 'running' ? null : item.tokens_used,
    result: item.result,
    traceId: item.trace_id,
    children: (item.children ?? []).map(convert),
  });
  return delegations.map(convert);
}

/** A run's approval requests, each with the delegation whose member asked. */
export interface PlacedApprovals {
  /** Requests by delegation ID, in arrival order. */
  byDelegation: ReadonlyMap<string, readonly ToolApproval[]>;
  /** The lead's own requests, and any whose delegation isn't known. */
  run: readonly ToolApproval[];
}

/**
 * Groups the approval requests by the delegation whose member run asked: a
 * request's `run_id` is the `member_run_id` of its delegation's events. The
 * rest stay with the run, as do those of a delegation missing from `shown`
 * (the IDs of the tree on screen), so no request drops out of sight.
 * Delegation IDs are the same in the stored tree, so the groups still fit
 * once `done` replaces the live tree.
 */
export function placeApprovals(
  state: Pick<TeamRunLive, 'approvals' | 'delegations'>,
  shown?: ReadonlySet<string>,
): PlacedApprovals {
  const delegationOf = new Map<string, string>();
  for (const item of Object.values(state.delegations)) {
    if (item.memberRunId) delegationOf.set(item.memberRunId, item.id);
  }
  const byDelegation = new Map<string, ToolApproval[]>();
  const run: ToolApproval[] = [];
  for (const approval of state.approvals) {
    const id = approval.runId ? delegationOf.get(approval.runId) : undefined;
    if (id === undefined || (shown !== undefined && !shown.has(id))) {
      run.push(approval);
      continue;
    }
    const list = byDelegation.get(id);
    if (list) list.push(approval);
    else byDelegation.set(id, [approval]);
  }
  return { byDelegation, run };
}

/** Every node of the tree, depth first. */
export function flattenDelegations(nodes: readonly DelegationNode[]): DelegationNode[] {
  const out: DelegationNode[] = [];
  const visit = (list: readonly DelegationNode[]) => {
    for (const node of list) {
      out.push(node);
      visit(node.children);
    }
  };
  visit(nodes);
  return out;
}

/** The start of a long text, for a one-line preview. */
export function excerpt(value: string, max = 280): string {
  const flat = value.replace(/\s+/g, ' ').trim();
  return flat.length > max ? `${flat.slice(0, max - 1).trimEnd()}…` : flat;
}

// ---------------------------------------------------------------------------
// Statuses
// ---------------------------------------------------------------------------

export const FINAL_RUN_STATUSES: ReadonlySet<string> = new Set<TeamRunStatus>([
  'completed', 'failed', 'cancelled', 'timeout', 'review_needed', 'interrupted',
]);

export type StatusTone = 'positive' | 'caution' | 'danger' | 'neutral' | 'live';

/** English sources for t(): what a run status means. */
export const RUN_STATUS_LABELS: Readonly<Record<TeamRunStatus, string>> = {
  running: 'Running',
  completed: 'Completed',
  review_needed: 'Review needed',
  failed: 'Failed',
  cancelled: 'Cancelled',
  timeout: 'Timed out',
  interrupted: 'Interrupted',
};

/** English sources for t(): what a delegation status means. */
export const DELEGATION_STATUS_LABELS: Readonly<Record<DelegationStatus, string>> = {
  running: 'Working',
  ok: 'Done',
  review_needed: 'Review needed',
  busy: 'Busy',
  refused: 'Refused',
  unavailable: 'Unavailable',
  failed: 'Failed',
  cancelled: 'Cancelled',
  timeout: 'Timed out',
};

const TONES: Readonly<Record<string, StatusTone>> = {
  running: 'live',
  completed: 'positive',
  ok: 'positive',
  review_needed: 'caution',
  busy: 'caution',
  refused: 'caution',
  unavailable: 'caution',
  interrupted: 'caution',
  timeout: 'danger',
  failed: 'danger',
  cancelled: 'neutral',
};

export function statusTone(status: string): StatusTone {
  return Object.prototype.hasOwnProperty.call(TONES, status) ? TONES[status] : 'neutral';
}

export function runStatusLabel(status: string): string {
  return Object.prototype.hasOwnProperty.call(RUN_STATUS_LABELS, status)
    ? RUN_STATUS_LABELS[status as TeamRunStatus]
    : status;
}

export function delegationStatusLabel(status: string): string {
  return Object.prototype.hasOwnProperty.call(DELEGATION_STATUS_LABELS, status)
    ? DELEGATION_STATUS_LABELS[status as DelegationStatus]
    : status;
}

// ---------------------------------------------------------------------------
// Polling a background run
// ---------------------------------------------------------------------------

/** Waits between polls: quick at first, then every five seconds. */
export const POLL_DELAYS_MS: readonly number[] = [1000, 2000, 3000, 5000];
/** The most polls of one run: about 20 minutes, past the longest run timeout most setups use. */
export const MAX_POLLS = 240;
/** Failed polls in a row before polling gives up. */
export const MAX_POLL_FAILURES = 3;

function abortError(): Error {
  const error = new Error('The polling stopped.');
  error.name = 'AbortError';
  return error;
}

/** Resolves after `ms`, or rejects with an AbortError when `signal` aborts first. */
export function sleep(ms: number, signal?: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    if (signal?.aborted) {
      reject(abortError());
      return;
    }
    const timer = setTimeout(() => {
      signal?.removeEventListener('abort', onAbort);
      resolve();
    }, ms);
    const onAbort = () => {
      clearTimeout(timer);
      reject(abortError());
    };
    signal?.addEventListener('abort', onAbort, { once: true });
  });
}

export interface PollOptions {
  fetchRun: (runId: string, signal?: AbortSignal) => Promise<TeamRunDetail>;
  signal?: AbortSignal;
  /** Each answer while the run is still running, and the last one. */
  onUpdate?: (detail: TeamRunDetail) => void;
  delays?: readonly number[];
  maxPolls?: number;
  wait?: (ms: number, signal?: AbortSignal) => Promise<void>;
}

/**
 * Reads the run until it is no longer running. Resolves with the last answer
 * (still `running` when the polls ran out), rejects with an AbortError when
 * `signal` aborts, and with the last error after MAX_POLL_FAILURES failed
 * reads in a row.
 */
export async function pollTeamRun(runId: string, options: PollOptions): Promise<TeamRunDetail | null> {
  const { fetchRun, signal, onUpdate, delays = POLL_DELAYS_MS, maxPolls = MAX_POLLS, wait = sleep } = options;
  let last: TeamRunDetail | null = null;
  let failures = 0;
  for (let poll = 0; poll < maxPolls; poll++) {
    await wait(delays[Math.min(poll, delays.length - 1)], signal);
    try {
      last = await fetchRun(runId, signal);
      failures = 0;
    } catch (error) {
      if (signal?.aborted) throw abortError();
      if (++failures >= MAX_POLL_FAILURES) throw error;
      continue;
    }
    onUpdate?.(last);
    if (last.run.status !== 'running') return last;
  }
  return last;
}

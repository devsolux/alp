import { describe, expect, it, vi } from 'vitest';
import type { TeamDelegation, TeamRun, TeamRunDetail } from '@/lib/api';
import {
  INITIAL_TEAM_RUN,
  MAX_POLL_FAILURES,
  excerpt,
  flattenDelegations,
  liveDelegationTree,
  parseTeamRunEvent,
  placeApprovals,
  pollTeamRun,
  sleep,
  statusTone,
  storedDelegationTree,
  teamRunReducer,
  runStatusLabel,
  delegationStatusLabel,
  type TeamRunAction,
  type TeamRunLive,
} from './team-run';

function run(overrides: Partial<TeamRun> = {}): TeamRun {
  return {
    id: 'run-1',
    team_id: 'team-1',
    team_revision: 3,
    lead_agent_id: 'lead',
    actor: 'api',
    trigger: 'api',
    idempotency_key: 'web-1',
    request_digest: 'd',
    task: 'Plan the launch',
    status: 'running',
    reason: '',
    result: '',
    tokens_used: 0,
    delegations: 0,
    trace_id: 'trace-run',
    started_at: 1_700_000_000,
    ended_at: null,
    ...overrides,
  };
}

/** The stream's payload for a delegation event. */
function delegationData(id: string, agent: string, parent: string | null = null, extra: Record<string, unknown> = {}) {
  return {
    delegation_id: id,
    parent_delegation_id: parent,
    team_run_id: 'run-1',
    team_id: 'team-1',
    from_agent_id: parent ? 'researcher' : 'lead',
    agent_id: agent,
    agent_name: agent[0].toUpperCase() + agent.slice(1),
    depth: parent ? 2 : 1,
    ...extra,
  };
}

/** Feeds raw (event, data) pairs through the parser and the reducer. */
function replay(events: [string, unknown][], start: TeamRunLive = INITIAL_TEAM_RUN): TeamRunLive {
  return events.reduce((state, [name, data]) => {
    const event = parseTeamRunEvent(name, data, 1_000);
    expect(event, `${name} parses`).not.toBeNull();
    return teamRunReducer(state, event as TeamRunAction);
  }, start);
}

describe('parseTeamRunEvent', () => {
  it('reads a delegation start with its parent, depth and member run', () => {
    const data = { ...delegationData('d2', 'writer', 'd1', { member_run_id: 'run-writer' }), task: 'Draft it' };
    expect(parseTeamRunEvent('delegation_start', data)).toEqual({
      type: 'delegation_start',
      task: 'Draft it',
      delegation: {
        delegationId: 'd2',
        parentId: 'd1',
        teamRunId: 'run-1',
        teamId: 'team-1',
        fromAgentId: 'researcher',
        agentId: 'writer',
        agentName: 'Writer',
        depth: 2,
        memberRunId: 'run-writer',
      },
    });
  });

  it('leaves the member run empty for a refused delegation', () => {
    const event = parseTeamRunEvent('delegation_end', { ...delegationData('d1', 'writer', null, { member_run_id: '' }), status: 'refused' });
    expect(event?.type === 'delegation_end' && event.delegation.memberRunId).toBe('');
  });

  it('defaults a delegation end without a status to failed and keeps unknown numbers null', () => {
    const event = parseTeamRunEvent('delegation_end', { delegation_id: 'd1', agent_id: 'writer', tokens: 'many' });
    expect(event).toMatchObject({ type: 'delegation_end', status: 'failed', tokens: null, durationSeconds: null });
    expect(event?.type === 'delegation_end' && event.delegation.agentName).toBe('writer');
  });

  it('ignores events it doesn’t show and payloads that aren’t objects', () => {
    expect(parseTeamRunEvent('heartbeat', {})).toBeNull();
    expect(parseTeamRunEvent(undefined, {})).toBeNull();
    expect(parseTeamRunEvent('delegation_start', ['d1'])).toBeNull();
    expect(parseTeamRunEvent('delegation_start', { agent_id: 'writer' })).toBeNull();
    expect(parseTeamRunEvent('team_run', { run: { id: '' } })).toBeNull();
    expect(parseTeamRunEvent('done', { run: null })).toBeNull();
  });

  it('reads the stored tree and budget from done', () => {
    const event = parseTeamRunEvent('done', {
      run: run({ status: 'completed' }),
      delegations: 'not a list',
      budget: { total: 10, used: 4, reserved: 0, unknown: false },
    });
    expect(event).toMatchObject({ type: 'done', detail: { delegations: [], budget: { used: 4 } } });
  });
});

describe('teamRunReducer', () => {
  it('nests a member’s own delegation under it', () => {
    const state = replay([
      ['team_run', { run: run() }],
      ['delegation_start', { ...delegationData('d1', 'researcher'), task: 'Find sources' }],
      ['delegation_start', { ...delegationData('d2', 'writer', 'd1'), task: 'Summarize them' }],
      ['delegation_end', { ...delegationData('d2', 'writer', 'd1'), status: 'ok', tokens: 120, result: 'Summary' }],
      ['delegation_end', { ...delegationData('d1', 'researcher'), status: 'ok', tokens: 300, trace_id: 'trace-d1' }],
    ]);

    const tree = liveDelegationTree(state);
    expect(tree.map((node) => node.id)).toEqual(['d1']);
    expect(tree[0]).toMatchObject({ agentName: 'Researcher', status: 'ok', tokens: 300, traceId: 'trace-d1' });
    expect(tree[0].children).toHaveLength(1);
    expect(tree[0].children[0]).toMatchObject({ id: 'd2', task: 'Summarize them', result: 'Summary', tokens: 120 });
    expect(flattenDelegations(tree).map((node) => node.id)).toEqual(['d1', 'd2']);
    expect(state.latest).toMatchObject({ kind: 'end', id: 'd1', seq: 4 });
  });

  it('keeps the outcome when an end arrives before its start', () => {
    const state = replay([
      ['delegation_end', { ...delegationData('d1', 'writer'), status: 'refused', reason: 'Not in scope', task: 'Send it' }],
      ['delegation_start', { ...delegationData('d1', 'writer'), task: 'Send it' }],
    ]);

    expect(state.order).toEqual(['d1']);
    expect(state.delegations.d1).toMatchObject({ status: 'refused', reason: 'Not in scope', ended: true, task: 'Send it' });
  });

  it('fills in the task from a late start when the early end had none', () => {
    const state = replay([
      ['delegation_end', { ...delegationData('d1', 'writer'), status: 'ok' }],
      ['delegation_start', { ...delegationData('d1', 'writer'), task: 'Draft it' }],
    ]);
    expect(state.delegations.d1).toMatchObject({ status: 'ok', ended: true, task: 'Draft it' });
  });

  it('shows a child at the top until its parent arrives, then moves it under the parent', () => {
    const early = replay([['delegation_start', { ...delegationData('d2', 'writer', 'd1'), task: 'Draft' }]]);
    expect(liveDelegationTree(early).map((node) => node.id)).toEqual(['d2']);

    const later = replay([['delegation_start', { ...delegationData('d1', 'researcher'), task: 'Research' }]], early);
    const tree = liveDelegationTree(later);
    expect(tree.map((node) => node.id)).toEqual(['d1']);
    expect(tree[0].children.map((node) => node.id)).toEqual(['d2']);
  });

  it('ends on an error event and stops counting running tools', () => {
    const state = replay([
      ['tool_call_start', { tool: 'web_search', call_id: 'c1' }],
      ['error', { message: 'The lead’s model is not reachable.' }],
    ]);
    expect(state).toMatchObject({ ended: true, error: 'The lead’s model is not reachable.', runningTools: 0, lastTool: 'web_search' });
  });

  it('takes the final status and stored tree from done', () => {
    const final = run({ status: 'review_needed', reason: 'An action needs approval', tokens_used: 420, delegations: 2 });
    const state = replay([
      ['team_run_end', { status: 'review_needed', tokens: 400, delegations: 2 }],
      ['done', { run: final, delegations: [], budget: null }],
    ]);
    expect(state).toMatchObject({ ended: true, status: 'review_needed', reason: 'An action needs approval', tokens: 420, delegationCount: 2 });
    expect(state.detail?.run).toEqual(final);
  });

  it('adds approval requests and applies their decisions', () => {
    const pending = replay([
      ['approval_required', { approval_id: 'a1', tool: 'gmail_send', target: 'ana@example.com', run_id: 'member-run' }],
    ]);
    expect(pending.approvals).toHaveLength(1);
    expect(pending.approvals[0]).toMatchObject({ id: 'a1', status: 'pending', runId: 'member-run' });

    const decided = replay([['approval_decision', { approval_id: 'a1', tool: 'gmail_send', status: 'executed' }]], pending);
    expect(decided.approvals[0].status).toBe('executed');
  });

  it('keeps the member run of an end that arrived before its start', () => {
    const state = replay([
      ['delegation_end', { ...delegationData('d1', 'writer', null, { member_run_id: 'run-writer' }), status: 'ok' }],
      ['delegation_start', { ...delegationData('d1', 'writer', null, { member_run_id: 'run-writer' }), task: 'Draft it' }],
    ]);
    expect(state.delegations.d1.memberRunId).toBe('run-writer');
  });

  it('resets to the initial state for a new run', () => {
    const state = replay([['delegation_start', { ...delegationData('d1', 'writer'), task: 'Draft' }]]);
    expect(teamRunReducer(state, { type: 'reset' })).toBe(INITIAL_TEAM_RUN);
  });
});

describe('placeApprovals', () => {
  const asks = (id: string, runId: string): [string, unknown] => ['approval_required', { approval_id: id, tool: 'gmail_send', run_id: runId }];
  const started = (id: string, agent: string, memberRun: string, parent: string | null = null): [string, unknown] => [
    'delegation_start',
    { ...delegationData(id, agent, parent, { member_run_id: memberRun, run_id: parent ? 'run-researcher' : 'run-lead' }), task: 'Work' },
  ];
  const ids = (list: readonly { id: string }[] | undefined) => (list ?? []).map((item) => item.id);

  it('puts each member’s request under the delegation whose run asked, nested ones too', () => {
    const state = replay([
      started('d1', 'researcher', 'run-researcher'),
      started('d2', 'writer', 'run-writer', 'd1'),
      asks('a1', 'run-writer'),
      asks('a2', 'run-researcher'),
      asks('a3', 'run-writer'),
    ]);

    const placed = placeApprovals(state);
    expect(ids(placed.byDelegation.get('d2'))).toEqual(['a1', 'a3']);
    expect(ids(placed.byDelegation.get('d1'))).toEqual(['a2']);
    expect(placed.run).toEqual([]);
  });

  it('keeps the lead’s own requests and unmatched ones with the run', () => {
    const state = replay([
      started('d1', 'writer', 'run-writer'),
      ['delegation_end', { ...delegationData('d2', 'editor', null, { member_run_id: '' }), status: 'refused' }],
      asks('a1', 'run-lead'),
      asks('a2', 'run-unknown'),
      ['approval_required', { approval_id: 'a3', tool: 'gmail_send' }],
      asks('a4', 'run-writer'),
    ]);

    const placed = placeApprovals(state);
    expect(ids(placed.run)).toEqual(['a1', 'a2', 'a3']);
    expect(ids(placed.byDelegation.get('d1'))).toEqual(['a4']);
    // A refused delegation has no member run, so the empty run ID matches nothing.
    expect(placed.byDelegation.has('d2')).toBe(false);
  });

  it('keeps a request with the run when its delegation is not on screen', () => {
    const state = replay([started('d1', 'writer', 'run-writer'), asks('a1', 'run-writer')]);
    expect(ids(placeApprovals(state, new Set()).run)).toEqual(['a1']);
    expect(ids(placeApprovals(state, new Set(['d1'])).byDelegation.get('d1'))).toEqual(['a1']);
  });

  it('shows a decision in place, under the same delegation', () => {
    const state = replay([
      started('d1', 'writer', 'run-writer'),
      asks('a1', 'run-writer'),
      ['approval_decision', { approval_id: 'a1', tool: 'gmail_send', status: 'denied', run_id: 'run-writer' }],
    ]);
    expect(placeApprovals(state).byDelegation.get('d1')?.[0]).toMatchObject({ id: 'a1', status: 'denied' });
  });
});

describe('storedDelegationTree', () => {
  const delegation = (id: string, agent: string, children: TeamDelegation[] = [], status: TeamDelegation['status'] = 'ok'): TeamDelegation => ({
    id,
    run_id: 'member-run',
    parent_id: null,
    team_id: 'team-1',
    from_agent_id: 'lead',
    agent_id: agent,
    depth: 1,
    task: 'Task',
    context: '',
    status,
    reason: '',
    result: 'Result',
    tokens_reserved: 1000,
    tokens_used: 250,
    trace_id: `trace-${id}`,
    started_at: 1,
    ended_at: 2,
    children,
  });

  it('names agents it knows and leaves the ID for the rest', () => {
    const tree = storedDelegationTree([delegation('d1', 'agent-a', [delegation('d2', 'agent-b', [], 'running')])], { 'agent-a': 'Ana' });
    expect(tree[0]).toMatchObject({ agentName: 'Ana', tokens: 250, traceId: 'trace-d1' });
    expect(tree[0].children[0]).toMatchObject({ agentName: 'agent-b', tokens: null });
  });
});

describe('status helpers', () => {
  it('labels known statuses and passes unknown ones through', () => {
    expect(runStatusLabel('review_needed')).toBe('Review needed');
    expect(runStatusLabel('mystery')).toBe('mystery');
    expect(delegationStatusLabel('ok')).toBe('Done');
    expect(delegationStatusLabel('toString')).toBe('toString');
    expect(statusTone('running')).toBe('live');
  });

  it('shortens long text on one line', () => {
    expect(excerpt('a\n\nb')).toBe('a b');
    expect(excerpt('abcdef', 4)).toBe('abc…');
  });
});

describe('pollTeamRun', () => {
  const detail = (status: TeamRun['status']): TeamRunDetail => ({ run: run({ status }), delegations: [], budget: null });
  const noWait = () => Promise.resolve();

  it('reads until the run ends and reports each answer', async () => {
    const fetchRun = vi.fn()
      .mockResolvedValueOnce(detail('running'))
      .mockResolvedValueOnce(detail('completed'));
    const onUpdate = vi.fn();

    const last = await pollTeamRun('run-1', { fetchRun, onUpdate, wait: noWait });

    expect(last?.run.status).toBe('completed');
    expect(fetchRun).toHaveBeenCalledTimes(2);
    expect(onUpdate).toHaveBeenCalledTimes(2);
  });

  it('stops after the most polls and returns the run still running', async () => {
    const fetchRun = vi.fn().mockResolvedValue(detail('running'));
    const last = await pollTeamRun('run-1', { fetchRun, wait: noWait, maxPolls: 3 });
    expect(fetchRun).toHaveBeenCalledTimes(3);
    expect(last?.run.status).toBe('running');
  });

  it('waits longer between later polls', async () => {
    const wait = vi.fn((_ms: number, _signal?: AbortSignal) => Promise.resolve());
    const fetchRun = vi.fn().mockResolvedValue(detail('running'));
    await pollTeamRun('run-1', { fetchRun, wait, maxPolls: 4, delays: [10, 20] });
    expect(wait.mock.calls.map(([ms]) => ms)).toEqual([10, 20, 20, 20]);
  });

  it('rides out a failed read but gives up after several in a row', async () => {
    const fetchRun = vi.fn()
      .mockRejectedValueOnce(new Error('offline'))
      .mockResolvedValueOnce(detail('completed'));
    await expect(pollTeamRun('run-1', { fetchRun, wait: noWait })).resolves.toMatchObject({ run: { status: 'completed' } });

    const failing = vi.fn().mockRejectedValue(new Error('offline'));
    await expect(pollTeamRun('run-1', { fetchRun: failing, wait: noWait })).rejects.toThrow('offline');
    expect(failing).toHaveBeenCalledTimes(MAX_POLL_FAILURES);
  });

  it('stops when the signal aborts, as when the page closes', async () => {
    vi.useFakeTimers();
    try {
      const controller = new AbortController();
      const fetchRun = vi.fn().mockResolvedValue(detail('running'));
      const polling = pollTeamRun('run-1', { fetchRun, signal: controller.signal, delays: [1000] });
      const settled = expect(polling).rejects.toMatchObject({ name: 'AbortError' });

      await vi.advanceTimersByTimeAsync(1000);
      expect(fetchRun).toHaveBeenCalledTimes(1);
      controller.abort();
      await settled;
      await vi.advanceTimersByTimeAsync(10_000);
      expect(fetchRun).toHaveBeenCalledTimes(1);
    } finally {
      vi.useRealTimers();
    }
  });

  it('sleep rejects at once for a signal that already aborted', async () => {
    const controller = new AbortController();
    controller.abort();
    await expect(sleep(1000, controller.signal)).rejects.toMatchObject({ name: 'AbortError' });
  });
});

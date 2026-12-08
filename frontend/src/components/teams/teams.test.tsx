import { renderToStaticMarkup } from 'react-dom/server';
import type { ReactElement } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const store = vi.hoisted(() => ({ state: { settings: { language: 'en' as string } } }));
vi.mock('@/lib/store', () => ({
  useAppStore: (selector: (state: typeof store.state) => unknown) => selector(store.state),
}));

import { LanguageProvider } from '@/lib/i18n';
import { translator } from '@/lib/locale';
import { ApiError, type ManagedAgent, type TeamImportPreview, type TeamPlan, type TeamScopeAgent } from '@/lib/api';
import type { DelegationNode } from '@/lib/team-run';
import type { ToolApproval } from '@/types';
import { PlanReviewBody } from '@/components/agents/PlanReview';
import { TeamPlanView } from './TeamParts';
import { ImportPreviewView } from './TeamImportDialog';
import { DelegationTree } from './DelegationTree';
import { createTeamChange, editTeamChange, teamStatusChange } from './team-changes';
import { RunApprovalNotice, delegationAnnouncement } from './TeamRunPanel';
import { MemoryRouter } from 'react-router';
import { INITIAL_TEAM_RUN, teamRunReducer, parseTeamRunEvent, type TeamRunAction } from '@/lib/team-run';

const noop = () => {};
const en = translator('en');
const fetchMock = vi.fn<typeof fetch>();

beforeEach(() => {
  fetchMock.mockReset();
  globalThis.fetch = fetchMock;
});

afterEach(() => {
  store.state.settings.language = 'en';
});

function render(element: ReactElement, language = 'en'): string {
  store.state.settings.language = language;
  return renderToStaticMarkup(<LanguageProvider>{element}</LanguageProvider>);
}

const textOf = (html: string) => html.replace(/<[^>]+>/g, '');
const buttons = (html: string) =>
  [...html.matchAll(/<button([^>]*)>(.*?)<\/button>/g)].map(([, attrs, label]) => ({ attrs, label: textOf(label) }));

const agent = (overrides: Partial<TeamScopeAgent> = {}): TeamScopeAgent => ({
  agent_id: 'writer',
  name: 'Writer',
  role: 'member',
  tools: ['docs_write'],
  data: ['task', 'lead context'],
  leads_team_id: null,
  model: 'claude-sonnet',
  provider: 'anthropic',
  remote: true,
  available: false,
  reason: 'Remote models are off for this team',
  expansion: ['docs_write'],
  ...overrides,
});

const plan = (overrides: Partial<TeamPlan> = {}): TeamPlan => ({
  action: 'create',
  team_id: 'team-1',
  expected_revision: null,
  summary: 'Create team Launch',
  spec: null,
  status: null,
  changes: ['Create team Launch', 'Add member Writer'],
  warnings: ['Writer runs at anthropic'],
  scope: {
    agents: [agent({ agent_id: 'lead', name: 'Lead', role: 'lead', tools: [], data: ['task'], remote: false, provider: 'local', available: true, reason: '', expansion: [] }), agent()],
    remote_providers: ['anthropic'],
    allow_remote_models: false,
    expansion: ['docs_write'],
    problems: [],
  },
  digest: 'x',
  empty: false,
  ...overrides,
});

describe('TeamPlanView', () => {
  it('lists the changes, the warnings and who takes part', () => {
    const html = render(<TeamPlanView plan={plan()} />);
    const text = textOf(html);

    expect(text).toContain('What will change');
    expect(text).toContain('Add member Writer');
    expect(html).toContain('aria-label="Warnings"');
    expect(text).toContain('Who takes part in a run');
    expect(text).toContain('Remote models are off for this team');
    expect(text).toContain('Members whose model runs at anthropic can’t take tasks until the team allows remote models.');
    expect(text).toContain('Can’t take tasks now');
    expect(text).toContain('The task and the lead’s context');
    expect(text).toContain('Only hands out tasks');
  });

  it('keeps names isolated and identifiers left to right', () => {
    const html = render(<TeamPlanView plan={plan()} />, 'ar');
    expect(html).toContain('<bdi>Writer</bdi>');
    expect(html).toMatch(/<code dir="ltr"[^>]*>claude-sonnet<\/code>/);
    expect(html).toMatch(/<li dir="ltr"[^>]*>docs_write<\/li>/);
  });

  it('says when text leaves the computer', () => {
    const html = render(<TeamPlanView plan={plan({ scope: { ...plan().scope, allow_remote_models: true } })} />);
    expect(textOf(html)).toContain('Some text leaves this computer');
    expect(textOf(html)).toContain('go to anthropic.');
  });

  it('shows what stops the team from running', () => {
    const html = render(<TeamPlanView plan={plan({ scope: { agents: [], problems: ['The lead is archived'] } })} />);
    expect(textOf(html)).toContain('The team can’t run now');
    expect(textOf(html)).toContain('The lead is archived');
  });

  it('says nothing changes for an empty plan and shows no scope for a status change', () => {
    const html = render(<TeamPlanView plan={plan({ action: 'pause', changes: [], warnings: [], scope: {}, empty: true })} />);
    expect(textOf(html)).toContain('Nothing changes.');
    expect(textOf(html)).not.toContain('Who takes part in a run');
  });
});

describe('team changes in the plan review', () => {
  const team = { id: 'team-1', name: 'Launch', revision: 5 };

  it('shows the team plan and names the action', () => {
    const change = createTeamChange({ name: 'Launch', lead: 'lead' }, en, 'en');
    const html = render(<PlanReviewBody state={{ step: 'review', plan: plan() }} change={change} onApply={noop} onReviewAgain={noop} onClose={noop} />);
    expect(textOf(html)).toContain('Add member Writer');
    expect(buttons(html).map((button) => button.label)).toEqual(['Cancel', 'Create Team']);
  });

  it('explains a conflict in team words and offers Review Again', () => {
    const change = editTeamChange(team, { name: 'New' }, en, 'en');
    const html = render(<PlanReviewBody state={{ step: 'conflict' }} change={change} onApply={noop} onReviewAgain={noop} onClose={noop} />);
    expect(textOf(html)).toContain('This team was changed elsewhere');
    expect(textOf(html)).not.toContain('agent');
    expect(buttons(html).map((button) => button.label)).toContain('Review Again');
  });

  it('makes archiving destructive and says it is permanent', () => {
    const change = teamStatusChange(team, 'archived', en, 'en');
    expect(change.destructive).toBe(true);
    expect(change.applyLabel).toBe('Archive Team');
    expect(change.description).toContain('Archiving is permanent.');
    expect(teamStatusChange(team, 'paused', en, 'en').destructive).toBeUndefined();
  });

  it('explains a refusal with the team wording', () => {
    const change = createTeamChange({ name: 'Launch', lead: 'lead' }, en, 'en');
    expect(change.errorMessage?.(new ApiError('taken', { status: 409, code: 'name_taken' })))
      .toBe('Another team already has this name. Choose a different name.');
  });

  it('previews against the revision seen and applies with the plan’s revision', async () => {
    const json = (body: unknown) => new Response(JSON.stringify(body), { status: 200, headers: { 'Content-Type': 'application/json' } });
    fetchMock.mockResolvedValueOnce(json({ plan: plan({ action: 'pause', expected_revision: 5 }) })).mockResolvedValueOnce(json({ team: {}, plan: {} }));
    const change = teamStatusChange(team, 'paused', en, 'en');

    const reviewed = await change.preview(change.revision);
    await change.apply(reviewed);

    const bodies = fetchMock.mock.calls.map(([, init]) => JSON.parse(String(init?.body)));
    expect(bodies).toEqual([
      { status: 'paused', expected_revision: 5, dry_run: true },
      { status: 'paused', expected_revision: 5 },
    ]);
  });
});

describe('ImportPreviewView', () => {
  const agents = [
    { id: 'agent-1', name: 'Ana' },
    { id: 'agent-2', name: 'Ben' },
  ] as ManagedAgent[];

  const preview = (overrides: Partial<TeamImportPreview> = {}): TeamImportPreview => ({
    name: 'Research',
    mapping: { researcher: 'agent-1' },
    missing_agents: [{ key: 'writer', name: 'Writer', agent_type: 'general', message: 'No agent named Writer' }],
    missing_skills: [{ key: 'researcher', agent_id: 'agent-1', skill: 'deep-research', installed: false }],
    missing_services: [
      { key: 'researcher', agent_id: 'agent-1', service: 'connector:gmail' },
      { key: 'researcher', agent_id: 'agent-1', service: 'mcp:github' },
    ],
    plan: null,
    error: null,
    ready: false,
    ...overrides,
  });

  function renderPreview(value: TeamImportPreview, choices: Record<string, string> = {}) {
    return render(
      <ImportPreviewView
        preview={value}
        agents={agents}
        choices={choices}
        suggestedNames={{ researcher: 'Researcher', writer: 'Writer' }}
        checking={false}
        onChoose={noop}
        onOpenAgent={noop}
      />,
    );
  }

  it('offers a labelled agent choice for each member, with the server’s match selected', () => {
    const html = renderPreview(preview());
    const selects = [...html.matchAll(/<select([^>]*)>(.*?)<\/select>/g)];
    expect(selects).toHaveLength(2);
    for (const [, attrs] of selects) {
      const id = attrs.match(/id="([^"]+)"/)?.[1];
      expect(html).toContain(`for="${id}"`);
    }
    expect(selects[0][2]).toMatch(/<option value="agent-1" selected="">Ana<\/option>/);
    expect(textOf(html)).toContain('(suggested: Researcher)');
  });

  it('blocks a member without an agent and explains it next to its choice', () => {
    const html = renderPreview(preview());
    expect(html).toMatch(/role="alert"[^>]*>.*Choose an agent for 1 member/);
    const writer = [...html.matchAll(/<select([^>]*)>/g)][1][1];
    expect(writer).toContain('aria-invalid="true"');
    const describedBy = writer.match(/aria-describedby="([^"]+)"/)?.[1];
    expect(html).toContain(`id="${describedBy}"`);
    expect(textOf(html)).toContain('There’s no agent named “Writer” here.');
  });

  it('clears the error once the person chose an agent', () => {
    const html = renderPreview(preview(), { writer: 'agent-2' });
    const writer = [...html.matchAll(/<select([^>]*)>/g)][1][1];
    expect(writer).not.toContain('aria-invalid');
  });

  it('links missing skills and services to the agent’s tab', () => {
    const labels = buttons(renderPreview(preview())).map((button) => button.label);
    expect(labels).toEqual(['Open Ana’s skills', 'Open Ana’s connectors', 'Open Ana’s MCP servers']);
  });

  it('shows why the server can’t plan the team, and the plan when it can', () => {
    const blocked = renderPreview(preview({ error: { code: 'name_taken', message: 'A team named Research exists' } }));
    expect(textOf(blocked)).toContain('ALP can’t create this team yet');
    expect(textOf(blocked)).toContain('A team named Research exists');

    const ready = renderPreview(preview({ missing_agents: [], missing_skills: [], missing_services: [], plan: plan(), ready: true }));
    expect(textOf(ready)).toContain('What will change');
    expect(ready).not.toContain('role="alert"');
  });
});

describe('DelegationTree', () => {
  const node = (overrides: Partial<DelegationNode> = {}): DelegationNode => ({
    id: 'd1',
    agentId: 'writer',
    agentName: 'كاتب',
    depth: 1,
    task: 'Draft the post',
    status: 'ok',
    reason: '',
    tokens: 1200,
    result: 'Done.',
    traceId: 'trace-123',
    children: [],
    ...overrides,
  });

  it('nests handed-on tasks and names each agent in isolation', () => {
    const html = render(
      <DelegationTree
        nodes={[node({ children: [node({ id: 'd2', agentName: 'Editor', status: 'refused', reason: 'Not in scope', traceId: '' })] })]}
        label="Tasks handed out"
        emptyText="None"
      />,
    );
    expect(html).toContain('aria-label="Tasks handed out"');
    expect(html).toContain('<bdi>كاتب</bdi>');
    expect(html).toMatch(/<ul class="[^"]*border-s-2[^"]*">.*<bdi>Editor<\/bdi>/);
    expect(textOf(html)).toContain('Refused');
    expect(textOf(html)).toContain('Not in scope');
  });

  it('shows trace IDs left to right with a named copy button', () => {
    const html = render(<DelegationTree nodes={[node({ agentName: 'Writer' })]} label="Tasks" emptyText="None" />);
    expect(html).toMatch(/<code dir="ltr"[^>]*>trace-123<\/code>/);
    expect(html).toContain('aria-label="Copy the trace ID of Writer’s task"');
  });

  it('folds a long result', () => {
    const html = render(<DelegationTree nodes={[node({ result: 'x'.repeat(400) })]} label="Tasks" emptyText="None" />);
    expect(html).toContain('<details');
    expect(textOf(html)).toContain('Show full result');
  });

  it('says when nothing was handed out', () => {
    expect(textOf(render(<DelegationTree nodes={[]} label="Tasks" emptyText="No tasks were handed out." />))).toBe('No tasks were handed out.');
  });

  const approval = (overrides: Partial<ToolApproval> = {}): ToolApproval => ({
    id: 'a1',
    tool: 'gmail_send',
    target: 'ana@example.com',
    effect: 'send',
    reason: 'Sends an email',
    description: '',
    preview: {},
    deadline: 0,
    runId: 'run-editor',
    status: 'pending',
    ...overrides,
  });

  it('shows a member’s approval request in its own task, before the tasks it handed on', () => {
    const tree = [node({ agentName: 'Writer', children: [node({ id: 'd2', agentName: 'Editor', status: 'running', result: '', traceId: '' })] })];
    const html = render(
      <DelegationTree
        nodes={tree}
        label="Tasks"
        emptyText="None"
        approvals={{ byDelegation: new Map([['d2', [approval()]]]), live: true }}
      />,
    );
    // One card, inside Editor's item and not Writer's own card.
    expect(html.match(/role="group"/g)).toHaveLength(1);
    expect(html).toMatch(/<bdi>Editor<\/bdi>.*role="group"[^>]*>.*gmail_send/);
    expect(html).not.toMatch(/<bdi>Writer<\/bdi>((?!<ul).)*role="group"/);
    expect(buttons(html).map((button) => button.label)).toEqual(expect.arrayContaining(['Approve', 'Deny']));
  });

  it('offers no decision once the run stopped streaming', () => {
    const html = render(
      <DelegationTree
        nodes={[node({ status: 'review_needed' })]}
        label="Tasks"
        emptyText="None"
        approvals={{ byDelegation: new Map([['d1', [approval()]]]), live: false }}
      />,
    );
    expect(html).toContain('role="group"');
    expect(buttons(html).map((button) => button.label)).not.toContain('Approve');
  });
});

describe('running a team', () => {
  const event = (name: string, data: Record<string, unknown>) => parseTeamRunEvent(name, data) as TeamRunAction;
  const info = { delegation_id: 'd1', agent_id: 'writer', agent_name: 'Writer' };

  it('announces when a member starts and how its task ended', () => {
    const started = teamRunReducer(INITIAL_TEAM_RUN, event('delegation_start', { ...info, task: 'Draft' }));
    expect(delegationAnnouncement(started, en)).toBe('Writer started a task.');
    const ended = teamRunReducer(started, event('delegation_end', { ...info, status: 'busy' }));
    expect(delegationAnnouncement(ended, en)).toBe('Writer: Busy.');
    expect(delegationAnnouncement(INITIAL_TEAM_RUN, en)).toBe('');
    expect(delegationAnnouncement(ended, translator('de'))).toBe('Writer: Beschäftigt.');
  });

  const notice = (operator: Parameters<typeof RunApprovalNotice>[0]['operator']) =>
    render(<MemoryRouter><RunApprovalNotice operator={operator} /></MemoryRouter>);

  it('explains review needed when nobody can approve, with a way to sign in', () => {
    const html = notice('signed-out');
    expect(textOf(html)).toContain('Nobody can approve actions in this run');
    expect(textOf(html)).toContain('ends “Review needed”');
    expect(html).toMatch(/<a [^>]*href="\/settings#settings-operator"[^>]*>Sign In in Settings<\/a>/);
  });

  it('offers no sign-in where the server has no operator session, and says nothing when signed in', () => {
    expect(notice('unavailable')).not.toContain('<a ');
    expect(textOf(notice('unavailable'))).toContain('Nobody can approve actions in this run');
    expect(notice('signed-in')).toBe('');
    expect(notice('checking')).toBe('');
  });
});

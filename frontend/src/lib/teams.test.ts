import { describe, expect, it, vi } from 'vitest';
import { ApiError, type Team, type TeamImportPreview, type TeamLimits } from '@/lib/api';
import { translator } from '@/lib/locale';
import {
  MIN_INTERVAL_SECONDS,
  TEAM_NAME_MAX,
  actorText,
  createTeamRequest,
  durationText,
  emptyTeamForm,
  importMapping,
  importMemberKeys,
  isEmptyUpdate,
  mappedAgent,
  memberInputs,
  newIdempotencyKey,
  scheduleText,
  serviceTab,
  startMayHaveRun,
  submissionKey,
  tabForKey,
  teamErrorMessage,
  teamFileName,
  teamFormFromTeam,
  teamFormProblems,
  teamUpdateRequest,
  templateTextProblem,
  toggledTool,
  withLead,
  withMember,
  withMemberChange,
  withoutMember,
  type TeamFormState,
} from './teams';

const t = translator('en');

const LIMITS: TeamLimits = {
  max_depth: 2,
  max_delegations: 8,
  max_active_delegations: 3,
  run_timeout_seconds: 900,
  run_token_budget: 200_000,
  delegation_token_reservation: 20_000,
  max_members: 3,
  max_root_runs: 4,
};

function team(overrides: Partial<Team> = {}): Team {
  return {
    id: 'team-1',
    name: 'Launch',
    description: 'Plans launches',
    lead_agent_id: 'lead',
    status: 'active',
    revision: 4,
    settings: { max_depth: 1, instructions: 'Ask the writer last.' },
    schedule: { type: 'manual', value: '', task: '' },
    members: [
      { agent_id: 'lead', role: 'lead', description: '', tool_scope: ['web_search'], share_context: false, leads_team_id: null, active: true },
      { agent_id: 'writer', role: 'member', description: 'Writes copy', tool_scope: ['docs_write', 'web_search'], share_context: true, leads_team_id: null, active: true },
      { agent_id: 'old', role: 'member', description: 'Gone', tool_scope: [], share_context: false, leads_team_id: null, active: false },
    ],
    created_at: 1,
    updated_at: 2,
    ...overrides,
  };
}

function filledForm(): TeamFormState {
  let form = { ...emptyTeamForm(), name: '  Launch  ', description: ' Plans launches ' };
  form = withLead(form, 'lead');
  form = withMember(form, 'writer');
  form = withMemberChange(form, 'writer', { description: ' Writes copy ', tools: ['web_search', 'docs_write'], shareContext: true });
  return form;
}

describe('team form', () => {
  it('moves a member chosen as lead out of the members, with its tools', () => {
    let form = withMember(withLead(emptyTeamForm(), 'lead'), 'writer');
    form = withMemberChange(form, 'writer', { tools: ['docs_write'], description: 'Writes' });

    const next = withLead(form, 'writer');

    expect(next.leadId).toBe('writer');
    expect(next.leadTools).toEqual(['docs_write']);
    expect(next.leadDescription).toBe('Writes');
    expect(next.members).toEqual([]);
  });

  it('adds each agent once and never the lead as a member', () => {
    const form = withLead(emptyTeamForm(), 'lead');
    expect(withMember(form, 'lead')).toBe(form);
    expect(withMember(form, '')).toBe(form);
    const once = withMember(form, 'writer');
    expect(withMember(once, 'writer')).toBe(once);
    expect(withoutMember(once, 'writer').members).toEqual([]);
  });

  it('keeps tool lists sorted and free of duplicates', () => {
    expect(toggledTool(['b', 'a'], 'c', true)).toEqual(['a', 'b', 'c']);
    expect(toggledTool(['a', 'b'], 'a', true)).toEqual(['a', 'b']);
    expect(toggledTool(['a', 'b'], 'a', false)).toEqual(['b']);
  });

  it('reads an existing team without its removed members', () => {
    const form = teamFormFromTeam(team());
    expect(form.leadTools).toEqual(['web_search']);
    expect(form.members.map((member) => member.agentId)).toEqual(['writer']);
    expect(form.limits.max_depth).toBe('1');
    expect(form.limits.max_delegations).toBe('');
    expect(form.instructions).toBe('Ask the writer last.');
  });
});

describe('teamFormProblems', () => {
  it('asks for a name and a lead', () => {
    const problems = teamFormProblems(emptyTeamForm(), LIMITS);
    expect(problems.name?.source).toBe('Enter a name for the team.');
    expect(problems.lead?.source).toBe('Choose the agent that leads the team.');
  });

  it('counts a name in characters, so an emoji counts once', () => {
    const form = { ...filledForm(), name: '🚀'.repeat(TEAM_NAME_MAX) };
    expect(teamFormProblems(form, LIMITS).name).toBeUndefined();
    expect(teamFormProblems({ ...form, name: '🚀'.repeat(TEAM_NAME_MAX + 1) }, LIMITS).name?.source).toBe('Use at most {1} characters.');
  });

  it('counts the lead against the member limit', () => {
    let form = filledForm();
    expect(teamFormProblems(form, LIMITS).members).toBeUndefined();
    form = withMember(withMember(form, 'editor'), 'critic');
    expect(teamFormProblems(form, LIMITS).members).toEqual({
      source: 'A team has at most {1} agents, the lead included.',
      values: { 1: '3' },
    });
  });

  it('caps each run limit at the instance limit and accepts an empty field', () => {
    const form = filledForm();
    form.limits = { ...form.limits, max_depth: '3', max_delegations: 'abc', run_timeout_seconds: '600', max_active_delegations: '' };
    const problems = teamFormProblems(form, LIMITS, 'de');
    expect(problems['limit:max_depth']).toEqual({ source: 'Enter a whole number from 1 to {1}, or leave it empty.', values: { 1: '2' } });
    expect(problems['limit:max_delegations']?.values).toEqual({ 1: '8' });
    expect(problems['limit:run_timeout_seconds']).toBeUndefined();
    expect(problems['limit:max_active_delegations']).toBeUndefined();
    expect(teamFormProblems({ ...form, limits: { ...form.limits, max_depth: '0' } }, null)['limit:max_depth']?.source)
      .toBe('Enter a whole number above 0, or leave it empty.');
  });

  it('checks the schedule and its task', () => {
    const form: TeamFormState = { ...filledForm(), scheduleType: 'interval', scheduleValue: String(MIN_INTERVAL_SECONDS - 1) };
    expect(teamFormProblems(form, LIMITS).scheduleValue?.source).toBe('Enter at least {1} seconds.');
    expect(teamFormProblems(form, LIMITS).scheduleTask?.source).toBe('Enter the task the schedule runs.');
    const cron: TeamFormState = { ...form, scheduleType: 'cron', scheduleValue: '0 9 * *', scheduleTask: 'Weekly report' };
    expect(teamFormProblems(cron, LIMITS).scheduleValue?.source).toBe('Enter five fields: minute, hour, day of month, month and day of week.');
    expect(teamFormProblems({ ...cron, scheduleValue: '0 9 * * 1' }, LIMITS)).toEqual({});
  });
});

describe('team requests', () => {
  it('lists the lead first, without a team link, and trims what was typed', () => {
    expect(memberInputs(filledForm())).toEqual([
      { agent: 'lead', description: '', tools: [], share_context: false, leads_team: null },
      { agent: 'writer', description: 'Writes copy', tools: ['docs_write', 'web_search'], share_context: true, leads_team: null },
    ]);
  });

  it('creates a team with only the settings that were set', () => {
    const form = filledForm();
    form.allowRemoteModels = true;
    form.limits = { ...form.limits, max_depth: '2' };
    form.scheduleType = 'interval';
    form.scheduleValue = ' 3600 ';
    form.scheduleTask = ' Check the news ';

    expect(createTeamRequest(form)).toEqual({
      name: 'Launch',
      lead: 'lead',
      description: 'Plans launches',
      members: memberInputs(form),
      settings: { allow_remote_models: true, max_depth: 2 },
      schedule: { type: 'interval', value: '3600', task: 'Check the news' },
    });
    expect(createTeamRequest(filledForm())).not.toHaveProperty('settings');
    expect(createTeamRequest(filledForm())).not.toHaveProperty('schedule');
  });

  it('sends nothing for an unchanged team', () => {
    const update = teamUpdateRequest(team(), teamFormFromTeam(team()));
    expect(update).toEqual({});
    expect(isEmptyUpdate(update)).toBe(true);
  });

  it('sends only what changed, a cleared setting as null and members as the whole list', () => {
    const form = teamFormFromTeam(team());
    form.name = 'Launch team';
    form.instructions = '';
    form.limits = { ...form.limits, max_delegations: '4' };
    const withEditor = withMember(form, 'editor');

    const update = teamUpdateRequest(team(), withEditor);

    expect(update.name).toBe('Launch team');
    expect(update.settings).toEqual({ instructions: null, max_delegations: 4 });
    expect(update.members?.map((member) => member.agent)).toEqual(['lead', 'writer', 'editor']);
    expect(update).not.toHaveProperty('schedule');
    expect(update).not.toHaveProperty('lead');
  });

  it('ignores member order and tool order when comparing', () => {
    const current = team();
    const form = teamFormFromTeam(current);
    form.members = form.members.map((member) => ({ ...member, tools: [...member.tools].reverse() }));
    expect(teamUpdateRequest(current, form)).toEqual({});
  });

  it('turns remote models off with null', () => {
    const current = team({ settings: { allow_remote_models: true } });
    const form = teamFormFromTeam(current);
    form.allowRemoteModels = false;
    expect(teamUpdateRequest(current, form).settings).toEqual({ allow_remote_models: null });
  });
});

describe('wording', () => {
  it('describes schedules and durations', () => {
    expect(scheduleText({ type: 'manual', value: '' }, t)).toBe('Manual');
    expect(scheduleText({ type: 'interval', value: '5400' }, t)).toBe('Every 1 h 30 min');
    expect(scheduleText({ type: 'cron', value: '0 9 * * 1' }, t)).toBe('Cron: 0 9 * * 1');
    expect(durationText(0, t)).toBe('0 s');
  });

  it('names who acted and keeps an unknown actor as it is', () => {
    expect(actorText('operator:abc', t)).toBe('The operator');
    expect(actorText('robot', t)).toBe('robot');
  });

  it('explains each server refusal', () => {
    const error = (code: string, status = 409, message = 'server text') => new ApiError(message, { status, code });
    expect(teamErrorMessage(error('teams_disabled', 404), t)).toMatch(/Teams are turned off/);
    expect(teamErrorMessage(error('name_taken'), t)).toBe('Another team already has this name. Choose a different name.');
    expect(teamErrorMessage(error('operator_required', 401), t)).toBe('Sign in as the operator to do this.');
    expect(teamErrorMessage(error('operator_unavailable', 403), t))
      .toBe('This server doesn’t offer operator sessions, so this can’t be changed from here.');
    expect(teamErrorMessage(error('busy', 429), t)).toBe('Too many team runs are running. Try again when one finishes.');
    expect(teamErrorMessage(error('busy', 409, 'Member busy'), t)).toBe('Member busy');
    expect(teamErrorMessage(error('task_too_long', 422), t, 'de')).toBe('A task has at most 4.000 characters.');
    expect(teamErrorMessage(error('invalid_template', 422, 'line 3: expected ='), t)).toBe('ALP can’t read this template: line 3: expected =');
    expect(teamErrorMessage(error('something_new', 400, 'Server says no'), t)).toBe('Server says no');
    expect(teamErrorMessage(new Error(''), t)).toBe('Something went wrong. Try again.');
  });

  it('translates refusals', () => {
    const de = translator('de');
    expect(teamErrorMessage(new ApiError('x', { status: 404, code: 'team_not_found' }), de)).toBe('Dieses Team gibt es nicht mehr.');
  });
});

describe('templates', () => {
  const preview = (overrides: Partial<TeamImportPreview> = {}): TeamImportPreview => ({
    name: 'Research',
    mapping: { researcher: 'agent-1' },
    missing_agents: [{ key: 'writer', name: 'Writer', agent_type: 'general', message: 'No agent named Writer' }],
    missing_skills: [],
    missing_services: [],
    plan: null,
    error: null,
    ready: false,
    ...overrides,
  });

  it('lists member keys in the template’s order, then any others', () => {
    expect(importMemberKeys(preview())).toEqual(['researcher', 'writer']);
    expect(importMemberKeys(preview(), ['writer', 'researcher'])).toEqual(['writer', 'researcher']);
  });

  it('sends only the agents the person chose', () => {
    expect(importMapping({ writer: 'agent-2', researcher: '' })).toEqual({ writer: 'agent-2' });
  });

  it('prefers the person’s choice over the server’s match', () => {
    expect(mappedAgent(preview(), {}, 'researcher')).toBe('agent-1');
    expect(mappedAgent(preview(), { researcher: 'agent-3' }, 'researcher')).toBe('agent-3');
    expect(mappedAgent(preview(), {}, 'writer')).toBe('');
    expect(mappedAgent(null, {}, 'writer')).toBe('');
  });

  it('refuses an empty template and one over 256 KiB, counted in bytes', () => {
    expect(templateTextProblem('  ')?.source).toBe('Paste a template or choose a file.');
    expect(templateTextProblem('a'.repeat(256 * 1024))).toBeNull();
    expect(templateTextProblem('é'.repeat(128 * 1024 + 1))?.source).toBe('A template is at most 256 KiB.');
  });

  it('opens connectors for a connector service and MCP servers otherwise', () => {
    expect(serviceTab('connector:gmail')).toBe('connectors');
    expect(serviceTab('mcp:github')).toBe('mcp');
  });
});

describe('teamFileName', () => {
  it('keeps a readable name and drops what file systems refuse', () => {
    expect(teamFileName('Launch team')).toBe('Launch team.toml');
    expect(teamFileName('R&D / Q3: plan?')).toBe('R&D - Q3- plan.toml');
    expect(teamFileName('..hidden')).toBe('hidden.toml');
    expect(teamFileName('   ')).toBe('team.toml');
    expect(teamFileName('فريق البحث')).toBe('فريق البحث.toml');
  });

  it('drops direction controls, so the name reads as what it is', () => {
    expect(teamFileName('team‮lmot.exe')).toBe('teamlmot.exe.toml');
  });

  it('cuts a long name without splitting an emoji', () => {
    const name = teamFileName('🚀'.repeat(150));
    expect(Array.from(name.replace(/\.toml$/, ''))).toHaveLength(100);
    expect(name).not.toMatch(/[\uD800-\uDBFF](?![\uDC00-\uDFFF])/);
  });
});

describe('runs and tabs', () => {
  it('makes a web- key from 16 random bytes', () => {
    const key = newIdempotencyKey((bytes) => bytes.fill(171));
    expect(key).toBe(`web-${'ab'.repeat(16)}`);
    expect(newIdempotencyKey()).toMatch(/^web-[0-9a-f]{32}$/);
    expect(newIdempotencyKey()).not.toBe(newIdempotencyKey());
  });

  it('reuses the pending key only for the same task', () => {
    const next = vi.fn(() => 'web-new');
    const first = submissionKey(null, 'Plan the launch', next);
    expect(first).toEqual({ task: 'Plan the launch', key: 'web-new' });
    expect(submissionKey(first, 'Plan the launch', next)).toBe(first);
    expect(submissionKey({ task: 'Plan the launch', key: 'web-old' }, 'Something else', next)).toEqual({ task: 'Something else', key: 'web-new' });
  });

  it('keeps the key only when the start may have run without an answer', () => {
    expect(startMayHaveRun(new ApiError('offline', { code: 'unreachable' }))).toBe(true);
    expect(startMayHaveRun(new ApiError('paused', { status: 409, code: 'team_not_active' }))).toBe(false);
    expect(startMayHaveRun(new Error('boom'))).toBe(false);
  });

  it('moves between tabs in the reading direction and wraps', () => {
    const tabs = ['overview', 'run', 'runs', 'history'] as const;
    expect(tabForKey('ArrowRight', tabs, 'overview', 'ltr')).toBe('run');
    expect(tabForKey('ArrowLeft', tabs, 'overview', 'ltr')).toBe('history');
    expect(tabForKey('ArrowRight', tabs, 'overview', 'rtl')).toBe('history');
    expect(tabForKey('End', tabs, 'overview', 'ltr')).toBe('history');
    expect(tabForKey('Home', tabs, 'runs', 'ltr')).toBe('overview');
    expect(tabForKey('Enter', tabs, 'runs', 'ltr')).toBeNull();
  });
});

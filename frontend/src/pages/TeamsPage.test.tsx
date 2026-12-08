import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { afterEach, describe, expect, it, vi } from 'vitest';

const store = vi.hoisted(() => ({ state: { settings: { language: 'en' as string } } }));
vi.mock('@/lib/store', () => ({
  useAppStore: Object.assign(
    (selector: (state: typeof store.state) => unknown) => selector(store.state),
    { getState: () => store.state },
  ),
}));

import { LanguageProvider } from '@/lib/i18n';
import type { TeamLimits, TeamListEntry } from '@/lib/api';
import type { OperatorAccess } from '@/lib/operator-access';
import { TEAM_TABS, TeamsListView, type TeamsLoad } from './TeamsPage';

const noop = () => {};

afterEach(() => {
  store.state.settings.language = 'en';
});

const LIMITS = {
  max_depth: 2,
  max_delegations: 8,
  max_active_delegations: 3,
  run_timeout_seconds: 900,
  run_token_budget: 200_000,
  delegation_token_reservation: 20_000,
  max_members: 8,
  max_root_runs: 4,
} satisfies TeamLimits;

const entry = (overrides: Partial<TeamListEntry> = {}): TeamListEntry => ({
  id: 'team-1',
  name: 'Launch',
  description: 'Plans launches',
  lead_agent_id: 'lead',
  status: 'paused',
  revision: 2,
  settings: {},
  schedule: { type: 'interval', value: '3600', task: 'Check' },
  members: [
    { agent_id: 'lead', role: 'lead', description: '', tool_scope: [], share_context: false, leads_team_id: null, active: true },
    { agent_id: 'writer', role: 'member', description: '', tool_scope: [], share_context: false, leads_team_id: null, active: true },
  ],
  created_at: 1,
  updated_at: 2,
  agents: { lead: 'Lena', writer: 'Will' },
  ...overrides,
});

function render(
  load: TeamsLoad,
  { agentCount = 2, showArchived = false, language = 'en', operator = 'signed-in' as OperatorAccess } = {},
): string {
  store.state.settings.language = language;
  return renderToStaticMarkup(
    <LanguageProvider>
      <MemoryRouter>
        <TeamsListView
          load={load}
          agentCount={agentCount}
          showArchived={showArchived}
          onShowArchived={noop}
          onCreate={noop}
          onImport={noop}
          onOpen={noop}
          onRetry={noop}
          operator={operator}
        />
      </MemoryRouter>
    </LanguageProvider>,
  );
}

const textOf = (html: string) => html.replace(/<[^>]+>/g, '');
const buttons = (html: string) =>
  [...html.matchAll(/<button([^>]*)>(.*?)<\/button>/g)].map(([, attrs, label]) => ({ attrs, label: textOf(label) }));

describe('TeamsListView', () => {
  it('explains teams when there are none and offers both ways to start', () => {
    const html = render({ kind: 'ready', list: { teams: [], limits: LIMITS } });
    expect(html).toContain('<h1');
    expect(textOf(html)).toContain('No teams yet');
    expect(textOf(html)).toContain('Give a team one task, and its lead splits the work');
    const labels = buttons(html).map((button) => button.label);
    expect(labels).toEqual(expect.arrayContaining(['Import Template', 'Create Team']));
  });

  it('points to the Agents page when there is no agent to build a team from', () => {
    const html = render({ kind: 'ready', list: { teams: [], limits: LIMITS } }, { agentCount: 0 });
    const create = buttons(html).find((button) => button.label === 'Create Team');
    expect(create?.attrs).toContain('aria-disabled="true"');
    expect(html).toMatch(/<a [^>]*href="\/agents"[^>]*>Create an agent<\/a>/);
  });

  it('shows each team’s status, lead, member count and schedule', () => {
    const html = render({ kind: 'ready', list: { teams: [entry()], limits: LIMITS } });
    const card = buttons(html).find((button) => button.label.includes('Launch'));
    expect(card?.label).toContain('Paused');
    expect(card?.label).toContain('Lead: Lena');
    expect(card?.label).toContain('1 member');
    expect(card?.label).toContain('Every 1 h');
    expect(html).toContain('<bdi>Lena</bdi>');
    expect(html).toContain('aria-label="Teams"');
  });

  it('has a labelled switch for archived teams', () => {
    const html = render({ kind: 'ready', list: { teams: [], limits: LIMITS } }, { showArchived: true });
    const id = html.match(/<button[^>]*role="switch"[^>]*id="([^"]+)"/)?.[1] ?? html.match(/id="([^"]+)"[^>]*role="switch"/)?.[1];
    expect(id).toBeTruthy();
    expect(html).toContain(`for="${id}"`);
    expect(textOf(html)).toContain('No teams');
  });

  it('explains teams turned off without offering actions that would fail', () => {
    const html = render({ kind: 'error', message: 'Teams are turned off on this server.', disabled: true });
    expect(textOf(html)).toContain('Teams are turned off');
    expect(buttons(html)).toEqual([]);
  });

  it('reports a failed load as an alert with Try Again', () => {
    const html = render({ kind: 'error', message: 'Couldn’t reach the ALP server.', disabled: false });
    expect(html).toMatch(/role="alert"[^>]*>.*Couldn’t reach the ALP server/);
    expect(buttons(html).map((button) => button.label)).toContain('Try Again');
  });

  it('announces loading', () => {
    expect(render({ kind: 'loading' })).toMatch(/role="status"[^>]*>.*Loading teams…/);
  });

  it('asks a signed-out tab to sign in as the operator before it changes teams', () => {
    const html = render({ kind: 'ready', list: { teams: [entry()], limits: LIMITS } }, { operator: 'signed-out' });
    expect(textOf(html)).toContain('Sign in as the operator to change teams');
    expect(textOf(html)).toContain('You can still view teams and run them.');
    expect(html).toMatch(/<a [^>]*href="\/settings#settings-operator"[^>]*>Sign In in Settings<\/a>/);
    // Previews need no session, so the actions stay available.
    const create = buttons(html).find((button) => button.label === 'Create Team');
    expect(create?.attrs).not.toContain('aria-disabled="true"');
  });

  it('says where to change teams on a server without operator sessions', () => {
    const html = render({ kind: 'ready', list: { teams: [entry()], limits: LIMITS } }, { operator: 'unavailable' });
    expect(textOf(html)).toContain('Teams can’t be changed from here');
    expect(textOf(html)).toContain('alp team commands');
    expect(html).not.toContain('settings-operator');
    for (const label of ['Create Team', 'Import Template']) {
      expect(buttons(html).find((button) => button.label === label)?.attrs).toContain('aria-disabled="true"');
    }
  });

  it('shows no operator notice once the operator is signed in or while checking', () => {
    for (const operator of ['signed-in', 'checking'] as const) {
      const html = render({ kind: 'ready', list: { teams: [entry()], limits: LIMITS } }, { operator });
      expect(textOf(html)).not.toContain('operator');
    }
  });

  it('translates the page', () => {
    const html = render({ kind: 'ready', list: { teams: [], limits: LIMITS } }, { language: 'de' });
    expect(textOf(html)).toContain('Noch keine Teams');
    expect(buttons(html).map((button) => button.label)).toContain('Team erstellen');
  });
});

describe('team tabs', () => {
  it('has a tab for the overview, running, past runs and changes', () => {
    expect(TEAM_TABS.map((tab) => tab.id)).toEqual(['overview', 'run', 'runs', 'history']);
  });
});

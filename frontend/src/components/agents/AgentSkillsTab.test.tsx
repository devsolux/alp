import type { ComponentProps } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { afterEach, describe, expect, it, vi } from 'vitest';

const store = vi.hoisted(() => ({ state: { settings: { language: 'en' as string } } }));
vi.mock('@/lib/store', () => ({
  useAppStore: (selector: (state: typeof store.state) => unknown) => selector(store.state),
}));

import { LanguageProvider } from '@/lib/i18n';
import { translator, type Locale } from '@/lib/locale';
import { emptyGrantDraft, withGrantChange } from '@/lib/agent-plan';
import { agentView, attachment, configServer } from '@/components/mcp/test-fixtures';
import {
  AgentSkillsView,
  assignSkillChange,
  skillGrantNames,
  skillStateCopy,
  slotServers,
} from './AgentSkillsTab';
import { agentAccess, managedAgent, skillAssignment, skillPackage, skillRequirements } from './skill-fixtures';

const noop = () => {};
const en = translator('en');

afterEach(() => {
  store.state.settings.language = 'en';
});

type ViewProps = ComponentProps<typeof AgentSkillsView>;

function renderView(props: Partial<ViewProps> = {}, locale: Locale = 'en'): string {
  store.state.settings.language = locale;
  return renderToStaticMarkup(
    <MemoryRouter>
      <LanguageProvider>
        <AgentSkillsView
          load="ready"
          access={agentAccess()}
          packages={[]}
          onRetry={noop}
          onChange={noop}
          onUndo={noop}
          onAssign={noop}
          onReview={noop}
          onDiscard={noop}
          {...props}
        />
      </LanguageProvider>
    </MemoryRouter>,
  );
}

const textOf = (html: string) => html.replace(/<[^>]+>/g, '');

function buttonNamed(html: string, name: string): string {
  return html.match(new RegExp(`<button(?=[^>]*aria-label="${name}")[^>]*>`))?.[0] ?? '';
}

function section(html: string, heading: string): string {
  const start = html.indexOf(`>${heading}</h2>`);
  if (start < 0) return '';
  return html.slice(start, html.indexOf('</section>', start));
}

const notes = skillPackage();
const research = skillPackage({
  id: 'imported:hermes/arxiv',
  kind: 'imported',
  name: 'arxiv',
  description: 'Search papers',
  requirements: skillRequirements({
    requires: { mcp: [{ slot: 'files', tools: [] }], connectors: [], tools: [] },
    optional: { mcp: [{ slot: 'web', tools: [] }], connectors: [], tools: [] },
  }),
});
const servers = [
  { id: 'files-1', name: 'Files', granted: true },
  { id: 'config:web', name: 'web', granted: false },
];

describe('assigned and installed skills', () => {
  it('lists assigned skills with a named switch and Unassign, and the others with Assign', () => {
    const html = renderView({
      access: agentAccess({ grants: { mcp: [], config_mcp: [], connectors: [], skills: [skillAssignment()] } }),
      packages: [notes, research],
    });

    const assigned = section(html, 'Assigned skills');
    expect(assigned).toMatch(/<label for="([^"]+)"[^>]*>On for this agent<\/label><button id="\1"[^>]*role="switch" aria-checked="true"/);
    expect(buttonNamed(assigned, 'Unassign notes')).not.toBe('');

    const installed = section(html, 'Installed skills');
    expect(textOf(installed)).toContain('arxiv');
    expect(buttonNamed(installed, 'Assign arxiv')).not.toBe('');
    expect(installed).not.toContain('role="switch"');
  });

  it('says when nothing is assigned and links to the Skills page', () => {
    const html = renderView({ packages: [notes] });
    expect(textOf(html)).toContain('No skill is assigned to this agent');
    expect(html).toMatch(/<a [^>]*href="\/skills"[^>]*>Install and write skills on the Skills page\.<\/a>/);
  });

  it('says when the installed skills couldn’t be listed', () => {
    const html = renderView({ packages: null });
    expect(section(html, 'Installed skills')).toContain('role="alert"');
    expect(textOf(html)).toContain('Couldn’t list the installed skills.');
  });

  it('warns about an assigned skill that is no longer installed', () => {
    const html = renderView({
      access: agentAccess({ grants: { mcp: [], config_mcp: [], connectors: [], skills: [skillAssignment({ skill_id: 'local:gone' })] } }),
      packages: [],
    });
    expect(textOf(html)).toContain('local:gone');
    expect(textOf(html)).toContain('This skill isn’t installed any more.');
    expect(buttonNamed(html, 'Unassign local:gone')).not.toBe('');
  });
});

describe('readiness', () => {
  it('shows the state of a saved assignment and what is missing', () => {
    const html = renderView({
      access: agentAccess({
        grants: { mcp: [], config_mcp: [], connectors: [], skills: [skillAssignment()] },
        skills: [{
          skill_id: 'local:notes',
          active: true,
          slots: {},
          package_problems: [],
          state: 'degraded',
          problems: [{ kind: 'mcp', name: 'web', required: false, reason: 'No server bound', verified: true }],
        }],
      }),
      packages: [notes],
    });
    expect(textOf(html)).toContain('Missing optional access');
    expect(html).toContain('aria-label="What the skill is missing"');
    expect(textOf(html)).toContain('No server bound');
  });

  it('words every state', () => {
    const status = { skill_id: 's', active: true, slots: {}, package_problems: [], problems: [] };
    expect(skillStateCopy({ ...status, state: 'ready' }, en)?.tone).toBe('positive');
    expect(skillStateCopy({ ...status, state: 'unverified' }, en)?.label).toBe('Not checked yet');
    expect(skillStateCopy({ ...status, state: 'unavailable', active: false }, en)?.description).toBe('The skill is off for this agent.');
    expect(skillStateCopy(undefined, en)).toBeNull();
  });
});

describe('slots', () => {
  it('labels each slot’s server picker and marks servers the agent isn’t granted', () => {
    const html = renderView({
      access: agentAccess({
        grants: { mcp: [], config_mcp: [], connectors: [], skills: [skillAssignment({ skill_id: research.id, slots: { files: 'config:web' } })] },
      }),
      packages: [research],
      servers,
    });
    const selectFor = (slot: string) => {
      const id = html.match(new RegExp(`<label for="([^"]+)"[^>]*><span dir="ltr" class="font-mono">${slot}</span>`))?.[1];
      expect(id).toBeTruthy();
      return html.match(new RegExp(`<select id="${id}"[^>]*>`))?.[0] ?? '';
    };
    expect(selectFor('files')).toContain('aria-describedby=');
    expect(selectFor('web')).not.toContain('aria-describedby=');
    expect(html).toContain('<legend class="sr-only">MCP servers for arxiv</legend>');
    expect(textOf(html)).toContain('web (not granted)');
    expect(textOf(html)).toContain('Grant web on the MCP Servers tab too, or the skill can’t reach its tools.');
  });

  it('collects the servers a slot can use from the agent’s MCP view', () => {
    const view = agentView({
      attachments: [attachment()],
      available_servers: [{ server_id: 'web', server_name: 'Web Search', transport: 'streamable_http', server_active: true }],
      config_servers: [{ ...configServer({ name: 'Calendar' }), grant: null }],
    });
    expect(slotServers(view)).toEqual([
      { id: 'files', name: 'Files', granted: true },
      { id: 'web', name: 'Web Search', granted: false },
      { id: 'config:calendar', name: 'Calendar', granted: false },
    ]);
    expect(slotServers(null)).toEqual([]);
  });

  it('prefills a slot with the one server named like it when assigning', () => {
    expect(assignSkillChange(research, [{ id: 'abc', name: 'Files', granted: true }])).toEqual({
      id: research.id,
      active: true,
      slots: { files: 'abc' },
    });
    expect(assignSkillChange(notes, servers)).toEqual({ id: notes.id, active: true });
  });

  it('names skills and servers in the plan', () => {
    const names = skillGrantNames([research], servers);
    expect(names('skills', research.id)).toBe('arxiv');
    expect(names('mcp', 'files-1')).toBe('Files');
    expect(names('connectors', 'gmail')).toBeUndefined();
  });
});

describe('draft', () => {
  it('shows a pending assignment with Undo and the review bar', () => {
    const draft = withGrantChange(emptyGrantDraft(), 'skills', { id: notes.id, active: true });
    const html = renderView({ packages: [notes], draft });
    const assigned = section(html, 'Assigned skills');
    expect(buttonNamed(assigned, 'Undo the change to notes')).not.toBe('');
    expect(textOf(html)).toContain('Review Changes');
  });

  it('disables every change of an archived agent', () => {
    const html = renderView({
      access: agentAccess({ agent: managedAgent({ status: 'archived' }) }),
      packages: [notes],
    });
    expect(textOf(html)).toContain('This agent is archived');
    expect(buttonNamed(html, 'Assign notes')).toContain(' disabled=""');
    expect(buttonNamed(renderView({ packages: [notes] }), 'Assign notes')).not.toContain(' disabled=""');
  });
});

describe('loading and errors', () => {
  it('announces loading and offers a retry after an error', () => {
    expect(renderView({ load: 'loading', access: null })).toContain('role="status"');
    const html = renderView({ load: 'error', access: null, error: 'The server stopped' });
    expect(html).toContain('role="alert"');
    expect(textOf(html)).toContain('The server stopped');
    expect(textOf(html)).toContain('Try Again');
  });

  it('is translated', () => {
    const html = renderView({ packages: [notes] }, 'de');
    expect(textOf(html)).not.toContain('Assigned skills');
    expect(textOf(html)).not.toContain('Installed skills');
  });
});

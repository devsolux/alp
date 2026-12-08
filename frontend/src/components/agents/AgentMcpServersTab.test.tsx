import type { ComponentProps } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, describe, expect, it, vi } from 'vitest';

const store = vi.hoisted(() => ({ state: { settings: { language: 'en' as string } } }));
vi.mock('@/lib/store', () => ({
  useAppStore: (selector: (state: typeof store.state) => unknown) => selector(store.state),
}));

import { LanguageProvider } from '@/lib/i18n';
import type { Locale } from '@/lib/locale';
import type { McpEffectiveState } from '@/lib/api';
import { emptyGrantDraft, withGrantChange } from '@/lib/agent-plan';
import { AgentMcpServersView, configGrantId, mcpGrantNames } from './AgentMcpServersTab';
import { agentView, attachment, configServer, mcpPolicy } from '@/components/mcp/test-fixtures';

const noop = () => {};

afterEach(() => {
  store.state.settings.language = 'en';
});

type ViewProps = ComponentProps<typeof AgentMcpServersView>;

function renderView(props: Partial<ViewProps> = {}, locale: Locale = 'en'): string {
  store.state.settings.language = locale;
  return renderToStaticMarkup(
    <LanguageProvider>
      <AgentMcpServersView
        load="ready"
        view={agentView()}
        onRetry={noop}
        onCreate={noop}
        onChange={noop}
        onUndo={noop}
        onGrant={noop}
        onRefresh={noop}
        onEditConnection={noop}
        onReview={noop}
        onDiscard={noop}
        {...props}
      />
    </LanguageProvider>,
  );
}

function textOf(html: string): string {
  return html.replace(/<[^>]+>/g, '');
}

/** The button with this accessible name, or '' when there is none. */
function buttonNamed(html: string, name: string): string {
  return html.match(new RegExp(`<button(?=[^>]*aria-label="${name}")[^>]*>`))?.[0] ?? '';
}

/** The section under the heading with this text. */
function section(html: string, heading: string): string {
  const start = html.indexOf(`>${heading}</h2>`);
  if (start < 0) return '';
  const end = html.indexOf('</section>', start);
  return html.slice(start, end);
}

const web = { server_id: 'web', server_name: 'Web Search', transport: 'streamable_http' as const, server_active: true };
const calendar = { ...configServer(), grant: null };

// Access is explicit: the tab lists the granted servers, then the others to grant.
describe('granted and other servers', () => {
  it('lists granted servers with a named switch and Revoke, and other servers with Grant', () => {
    const html = renderView({ view: agentView({ attachments: [attachment()], available_servers: [web] }) });

    const granted = section(html, 'Granted servers');
    expect(granted).toMatch(/<label for="([^"]+)"[^>]*>On for this agent<\/label><button id="\1"[^>]*role="switch" aria-checked="true"/);
    expect(buttonNamed(granted, 'Revoke Files')).not.toBe('');
    expect(buttonNamed(granted, 'Edit Server Connection for Files')).not.toBe('');
    expect(buttonNamed(granted, 'Refresh Tools for Files')).not.toBe('');

    const others = section(html, 'Other servers');
    expect(textOf(others)).toContain('Web Search');
    expect(textOf(others)).toContain('Not granted');
    expect(buttonNamed(others, 'Grant Web Search')).not.toBe('');
    expect(others).not.toContain('role="switch"');
  });

  it('says when nothing is granted yet', () => {
    const html = renderView({ view: agentView({ available_servers: [web] }) });
    expect(textOf(html)).toContain('No MCP server is granted to this agent');
    expect(textOf(html)).toContain('Grant a server below to give the agent its tools.');
  });

  it('shows a pending grant in the granted list with Undo and the review bar', () => {
    const draft = withGrantChange(emptyGrantDraft(), 'mcp', { id: 'web', active: true, tools: null });
    const html = renderView({ view: agentView({ available_servers: [web] }), draft, tools: { web: 'loading' } });

    const granted = section(html, 'Granted servers');
    expect(textOf(granted)).toContain('Will be granted');
    expect(buttonNamed(granted, 'Undo the change to Web Search')).not.toBe('');
    expect(granted).toMatch(/role="status"[^>]*>.*Loading tools…/);
    expect(section(html, 'Other servers')).toBe('');

    expect(html).toMatch(/role="region" aria-label="Unsaved changes"/);
    expect(textOf(html)).toContain('1 unsaved change');
    expect(html).toMatch(/<button[^>]*>Review Changes<\/button>/);
    expect(html).toMatch(/<button[^>]*>Discard<\/button>/);
  });

  it('explains a pending revoke', () => {
    const draft = withGrantChange(emptyGrantDraft(), 'mcp', { id: 'files', remove: true });
    const html = renderView({ view: agentView({ attachments: [attachment()] }), draft });

    expect(textOf(html)).toContain('Will be revoked');
    expect(textOf(html)).toContain('The agent loses this server’s tools when you apply the change.');
    expect(buttonNamed(html, 'Undo the change to Files')).not.toBe('');
    expect(html).not.toContain('role="switch"');
  });

  it('has no review bar without changes', () => {
    expect(renderView({ view: agentView({ attachments: [attachment()] }) })).not.toContain('aria-label="Unsaved changes"');
  });
});

describe('tool selection', () => {
  it('shows “All permitted tools” with what the agent gets', () => {
    const html = renderView({ view: agentView({ attachments: [attachment()] }) });
    expect(html).toContain('role="radiogroup"');
    expect(textOf(html)).toContain('Tools of Files for this agent');
    expect(textOf(html)).toContain('The agent gets 2 tools. Includes tools added later.');
  });

  it('warns when the selected list is empty', () => {
    const html = renderView({ view: agentView({ attachments: [attachment({ tools_mode: 'selected', selected_tools: [] })] }) });
    expect(textOf(html)).toContain('No tools selected');
    expect(textOf(html)).toContain('The agent can’t use any of its tools until you select some.');
  });

  it('labels each tool and says why one can’t be chosen', () => {
    const html = renderView({
      view: agentView({
        attachments: [attachment({
          tools_mode: 'selected',
          selected_tools: ['read_file'],
          tools: [
            { name: 'read_file', title: '', description: 'Read a file', permitted_by_server: true, granted: true, available: true },
            { name: 'delete_file', title: '', description: 'Delete a file', permitted_by_server: false, granted: false, available: true },
          ],
        })],
      }),
    });

    expect(html).toMatch(/<label for="([^"]+)"[^>]*>read_file<\/label>/);
    const blocked = html.match(/<input[^>]*aria-describedby="([^"]+)"[^>]*>(?=<div[^>]*><label[^>]*>delete_file)/);
    expect(blocked?.[0]).toContain('disabled=""');
    expect(textOf(html)).toContain('The server’s tool filters exclude this tool.');
  });

  it('says when the server’s tools aren’t known yet', () => {
    const html = renderView({ view: agentView({ attachments: [attachment({ tools: null, tools_mode: 'selected', selected_tools: ['x'] })] }) });
    expect(textOf(html)).toContain('The server’s tools aren’t known yet. Refresh to list them.');
  });
});

describe('grant state', () => {
  it('has human copy for every effective state', () => {
    const states: [McpEffectiveState, string][] = [
      ['active', 'The agent can use this server’s tools.'],
      ['unchecked', 'The agent connects when it first needs these tools.'],
      ['attachment_inactive', 'Turn it on to let this agent use the server’s tools.'],
      ['server_inactive', 'The server is off for all agents.'],
      ['blocked', 'This ALP server’s policy doesn’t allow this server.'],
      ['unavailable', 'The server isn’t reachable right now.'],
      ['no_tools', 'The server’s tool filters leave no tools for this agent.'],
    ];
    for (const [state, copy] of states) {
      const html = renderView({ view: agentView({ attachments: [attachment({ effective_state: state })] }) });
      expect(textOf(html), state).toContain(copy);
    }
  });

  it('names the other agents granted the same server', () => {
    const html = renderView({
      view: agentView({ attachments: [attachment({ shared_with: [{ id: 'a2', name: 'Writer', active: true }] })] }),
    });
    expect(textOf(html)).toContain('Also used by Writer');
  });
});

describe('config.toml servers', () => {
  it('grants a config server by name like a managed one', () => {
    const html = renderView({ view: agentView({ config_servers: [calendar] }) });
    const config = section(html, 'From config.toml');
    expect(textOf(config)).toContain('The agent uses one only when you grant it here.');
    expect(buttonNamed(config, 'Grant Calendar')).not.toBe('');
  });

  it('shows the switch and tools of a granted config server', () => {
    const granted = { ...configServer(), grant: { active: false, tools_mode: 'all' as const, selected_tools: null } };
    const html = renderView({ view: agentView({ config_servers: [granted] }) });
    const config = section(html, 'From config.toml');
    expect(config).toMatch(/role="switch" aria-checked="false"/);
    expect(buttonNamed(config, 'Revoke Calendar')).not.toBe('');
  });
});

describe('notices', () => {
  it('locks an archived agent’s grants', () => {
    const html = renderView({ view: agentView({ archived: true, attachments: [attachment()], available_servers: [web] }) });

    expect(textOf(html)).toContain('You can’t change the MCP servers of an archived agent.');
    expect(textOf(html)).not.toContain('New Server');
    expect(html).toMatch(/role="switch"[^>]*disabled=""/);
    expect(buttonNamed(html, 'Revoke Files')).toContain('disabled=""');
    expect(buttonNamed(html, 'Grant Web Search')).toContain('disabled=""');
  });

  it('says when the agent type doesn’t use tools, or its config opts out', () => {
    expect(textOf(renderView({ view: agentView({ supports_tools: false }) }))).toContain('MCP servers have no effect on this agent type.');
    expect(textOf(renderView({ view: agentView({ mcp_opt_out: true }) }))).toContain('Its config sets mcp_tools = false');
  });

  it('keeps grants open when server management is off, but not server changes', () => {
    const html = renderView({
      view: agentView({ policy: mcpPolicy({ mode: 'off', management_enabled: false, stdio_allowed: false }), attachments: [attachment()] }),
    });
    expect(textOf(html)).not.toContain('New Server');
    expect(buttonNamed(html, 'Edit Server Connection for Files')).toContain('disabled=""');
    expect(buttonNamed(html, 'Revoke Files')).not.toContain('disabled=""');
  });

  it('disables changes while a review is running', () => {
    const html = renderView({ view: agentView({ attachments: [attachment()] }), reviewing: true });
    expect(buttonNamed(html, 'Revoke Files')).toContain('disabled=""');
  });
});

describe('loading', () => {
  it('announces loading and offers Try Again after an error', () => {
    expect(renderView({ load: 'loading', view: null })).toMatch(/role="status"[^>]*>.*Loading MCP servers…/);
    const failed = renderView({ load: 'error', view: null, error: 'Agent not found' });
    expect(failed).toMatch(/role="alert"/);
    expect(textOf(failed)).toContain('Couldn’t load this agent’s MCP servers.');
    expect(failed).toMatch(/<button[^>]*>Try Again<\/button>/);
  });
});

describe('plan names', () => {
  it('names managed and config servers in the plan', () => {
    const names = mcpGrantNames(agentView({ attachments: [attachment()], available_servers: [web], config_servers: [calendar] }));
    expect(names('mcp', 'files')).toBe('Files');
    expect(names('mcp', 'web')).toBe('Web Search');
    expect(names('config_mcp', 'calendar')).toBe('Calendar');
    expect(names('connectors', 'gmail')).toBeUndefined();
  });

  it('grants a config server by its lower-case name', () => {
    expect(configGrantId('  Calendar ')).toBe('calendar');
  });
});

describe('localization', () => {
  it('renders the tab in Turkish', () => {
    const html = renderView({ view: agentView({ attachments: [attachment()], available_servers: [web] }) }, 'tr');
    expect(textOf(html)).toContain('Erişim verilen sunucular');
    expect(textOf(html)).toContain('İzin verilen tüm araçlar');
    expect(textOf(html)).toContain('Bu ajan için açık');
    expect(html).toContain('aria-label="Web Search için erişim ver"');
    expect(textOf(html)).not.toContain('Granted servers');
  });

  it('renders the tab in Arabic', () => {
    const html = renderView({ view: agentView({ archived: true }) }, 'ar');
    expect(textOf(html)).toContain('هذا الوكيل مؤرشف');
  });
});

import type { ComponentProps } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const store = vi.hoisted(() => ({ state: { settings: { language: 'en' as string } } }));
vi.mock('@/lib/store', () => ({
  useAppStore: (selector: (state: typeof store.state) => unknown) => selector(store.state),
}));

import { LanguageProvider } from '@/lib/i18n';
import type { Locale } from '@/lib/locale';
import type { McpEffectiveState } from '@/lib/api';
import { AgentMcpServersView, attachExistingServer } from './AgentMcpServersTab';
import { agentView, attachment, configServer, httpServer, mcpPolicy, stdioServer } from '@/components/mcp/test-fixtures';

const noop = () => {};
const fetchMock = vi.fn<typeof fetch>();

beforeEach(() => {
  fetchMock.mockReset();
  globalThis.fetch = fetchMock;
});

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
        servers={[]}
        onRetry={noop}
        onPick={noop}
        onAttach={noop}
        onCreate={noop}
        onToggle={noop}
        onToolChoice={noop}
        onSaveTools={noop}
        onResetTools={noop}
        onRefresh={noop}
        onEditConnection={noop}
        onDetach={noop}
        {...props}
      />
    </LanguageProvider>,
  );
}

function textOf(html: string): string {
  return html.replace(/<[^>]+>/g, '');
}

/** The checked state of the radio or checkbox with this label text. */
function control(html: string, label: string): string {
  return html.match(new RegExp(`<input[^>]*>(?=${label}</label>)`))?.[0] ?? '';
}

describe('attaching an existing server', () => {
  it('offers only managed servers the agent doesn’t use yet', () => {
    const html = renderView({
      view: agentView({ attachments: [attachment({ server_id: 'files', server_name: 'Files' })], config_servers: [configServer()] }),
      servers: [stdioServer(), httpServer({ active: false }), configServer()],
    });
    const picker = html.match(/<select[^>]*>.*?<\/select>/)?.[0] ?? '';

    expect(html).toMatch(/<label for="([^"]+)"[^>]*>Attach a server<\/label><select id="\1"/);
    expect([...picker.matchAll(/<option value="([^"]*)"[^>]*>([^<]*)<\/option>/g)].map(([, value, label]) => [value, label])).toEqual([
      ['', 'Choose a server…'],
      ['web', 'Web Search (inactive)'],
    ]);
    const attach = html.match(/<button[^>]*>(?:(?!<\/button>).)*Attach<\/button>/)?.[0] ?? '';
    expect(attach).toMatch(/^<button[^>]*\sdisabled=""/);
    expect(textOf(html)).toContain('New Server');
  });

  it('enables Attach once a server is chosen', () => {
    const html = renderView({ servers: [httpServer()], picked: 'web' });
    expect(html).toMatch(/<option value="web" selected="">/);
    const attach = html.match(/<button[^>]*>(?:(?!<\/button>).)*Attach<\/button>/)?.[0] ?? '';
    expect(attach).not.toContain('disabled=""');
  });

  it('attaches it active with all its tools', async () => {
    fetchMock.mockResolvedValue(new Response(JSON.stringify(attachment({ server_id: 'web' })), { status: 201 }));

    await attachExistingServer('a1', 'web');
    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe('/v1/managed-agents/a1/mcp-servers/web');
    expect(init?.method).toBe('PUT');
    expect(JSON.parse(String(init?.body))).toEqual({ active: true });
  });
});

describe('tool selection', () => {
  it('shows “All permitted tools” with what the agent gets', () => {
    const html = renderView({ view: agentView({ attachments: [attachment()] }) });

    expect(control(html, 'All permitted tools')).toContain('checked=""');
    expect(control(html, 'Selected tools')).not.toContain('checked=""');
    expect(textOf(html)).toContain('The agent gets 2 tools. Includes tools the server adds later.');
    expect(html).not.toContain('type="checkbox"');
    expect(textOf(html)).not.toContain('No tools selected');
  });

  it('marks “Selected tools” with nothing ticked as no tools at all', () => {
    const none = attachment({ tools_mode: 'selected', selected_tools: [], effective_state: 'no_tools', effective_reason: 'No tools are selected for this agent' });
    const html = renderView({ view: agentView({ attachments: [none] }) });

    expect(control(html, 'Selected tools')).toContain('checked=""');
    const boxes = html.match(/<input[^>]*type="checkbox"[^>]*>/g) ?? [];
    expect(boxes).toHaveLength(2);
    expect(boxes.every((box) => !box.includes('checked=""'))).toBe(true);
    expect(textOf(html)).toContain('No tools selected');
    expect(textOf(html)).toContain('This agent can’t use any tool from this server until you select some.');
    expect(html).toContain('border-dashed border-caution/50');
    expect(textOf(html)).toContain('No tools are selected for this agent.');
  });

  it('shows an unsaved choice with Save and Cancel', () => {
    const html = renderView({
      view: agentView({ attachments: [attachment()] }),
      toolDrafts: { files: { mode: 'selected', names: ['read_file'] } },
    });
    const boxes = html.match(/<input[^>]*type="checkbox"[^>]*>/g) ?? [];

    expect(boxes.filter((box) => box.includes('checked=""'))).toHaveLength(1);
    expect(textOf(html)).toContain('Save Tools');
    expect(textOf(html)).toContain('Unsaved changes');
  });

  it('offers Refresh when the tools aren’t known yet', () => {
    const html = renderView({ view: agentView({ attachments: [attachment({ tools: null, effective_state: 'unchecked' })] }) });

    expect(textOf(html)).toContain('The server’s tools aren’t known yet. Refresh to list them.');
    expect(html).toContain('aria-label="Refresh Tools for Files"');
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
});

describe('attachment state', () => {
  it('has human copy for every effective state', () => {
    const states: [McpEffectiveState, string][] = [
      ['active', 'The agent can use this server’s tools.'],
      ['unchecked', 'The agent connects when it first needs these tools.'],
      ['attachment_inactive', 'Turn it on to let this agent use the server’s tools.'],
      ['server_inactive', 'The server is off for all agents.'],
      ['blocked', 'This ALP server’s policy doesn’t allow this server.'],
      ['unavailable', 'The server isn’t reachable right now.'],
      ['no_tools', 'The server’s tool filters leave no tools for this agent.'],
      ['unsupported', 'This agent type doesn’t use tools'],
      ['opted_out', 'mcp_tools = false'],
      ['management_off', 'MCP server management is turned off'],
    ];
    for (const [state, copy] of states) {
      const html = renderView({ view: agentView({ attachments: [attachment({ effective_state: state })] }) });
      expect(textOf(html), state).toContain(copy);
    }
  });

  it('shows the server’s reason when it can’t connect', () => {
    const html = renderView({
      view: agentView({ attachments: [attachment({ effective_state: 'unavailable', effective_reason: 'Connection refused' })] }),
    });
    expect(textOf(html)).toContain('Can’t connect');
    expect(textOf(html)).toContain('Details: Connection refused');
  });

  it('names the switch and the other agents that share the server', () => {
    const html = renderView({
      view: agentView({ attachments: [attachment({ shared_with: [{ id: 'a2', name: 'Writer', active: true }] })] }),
    });

    expect(html).toMatch(/<label for="([^"]+)"[^>]*>Active for this agent<\/label><button id="\1"[^>]*role="switch" aria-checked="true"/);
    expect(textOf(html)).toContain('Also used by Writer');
    expect(html).toContain('aria-label="Edit Server Connection for Files"');
    expect(html).toContain('aria-label="Remove Files from this agent"');
  });

  it('shows zero, one or many servers', () => {
    expect(textOf(renderView())).toContain('No servers attached');
    const many = renderView({
      view: agentView({ attachments: [attachment(), attachment({ server_id: 'web', server_name: 'Web Search', transport: 'streamable_http' })] }),
    });
    expect(many.match(/aria-label="Remove [^"]+ from this agent"/g)).toHaveLength(2);
  });
});

describe('notices', () => {
  it('says an archived agent can’t attach servers', () => {
    const html = renderView({ view: agentView({ archived: true, attachments: [attachment()] }), servers: [httpServer()] });

    expect(textOf(html)).toContain('This agent is archived');
    expect(html).not.toContain('Attach a server');
    expect(textOf(html)).not.toContain('New Server');
    expect(html).toMatch(/role="switch"[^>]*disabled=""/);
    // Removing is still possible.
    const remove = html.match(/<button(?=[^>]*aria-label="Remove Files from this agent")[^>]*>/)?.[0] ?? '';
    expect(remove).not.toContain('disabled=""');
  });

  it('says when the agent type doesn’t use tools', () => {
    const html = renderView({ view: agentView({ supports_tools: false, config_servers: [configServer()] }) });
    expect(textOf(html)).toContain('This agent doesn’t use tools');
    expect(textOf(html)).toContain('MCP servers have no effect on this agent type.');
    expect(textOf(html)).toContain('No effect: this agent type doesn’t use tools.');
  });

  it('says when the agent’s config opts out of MCP tools', () => {
    const html = renderView({ view: agentView({ mcp_opt_out: true, config_servers: [configServer()] }) });
    expect(textOf(html)).toContain('MCP tools are off for this agent');
    expect(textOf(html)).toContain('Not used: this agent’s config sets mcp_tools = false.');
  });

  it('lists the config servers the agent gets automatically', () => {
    const html = renderView({ view: agentView({ config_servers: [configServer()] }) });
    expect(textOf(html)).toContain('From config.toml');
    expect(textOf(html)).toContain('This agent gets these servers automatically.');
    expect(textOf(html)).toContain('Calendar');
    expect(textOf(html)).toContain('4 tools');
  });

  it('disables changes when management is off', () => {
    const html = renderView({
      view: agentView({ policy: mcpPolicy({ mode: 'off', management_enabled: false, stdio_allowed: false }), attachments: [attachment()] }),
      servers: [httpServer()],
    });
    expect(textOf(html)).toContain('Server management is off');
    expect(textOf(html)).not.toContain('New Server');
    expect(html).toMatch(/role="switch"[^>]*disabled=""/);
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

describe('localization', () => {
  it('renders the tab in Turkish', () => {
    const html = renderView({ view: agentView({ attachments: [attachment()] }) }, 'tr');
    expect(textOf(html)).toContain('Bu ajanın araçları');
    expect(textOf(html)).toContain('İzin verilen tüm araçlar');
    expect(textOf(html)).toContain('Ajandan kaldır');
    expect(textOf(html)).not.toContain('Tools for this agent');
  });

  it('renders the tab in Arabic', () => {
    const html = renderView({ view: agentView({ archived: true }) }, 'ar');
    expect(textOf(html)).toContain('هذا الوكيل مؤرشف');
  });
});

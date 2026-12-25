import type { ComponentProps } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { afterEach, describe, expect, it, vi } from 'vitest';

const store = vi.hoisted(() => ({ state: { settings: { language: 'en' as string } } }));
vi.mock('@/lib/store', () => ({
  useAppStore: (selector: (state: typeof store.state) => unknown) => selector(store.state),
}));

const api = vi.hoisted(() => ({
  fetchMcpServers: vi.fn(),
  checkMcpUpdates: vi.fn(),
  fetchOperatorSessionStatus: vi.fn(async () => ({ available: true, active: true })),
}));
vi.mock('@/lib/api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/api')>()),
  fetchMcpServers: api.fetchMcpServers,
  checkMcpUpdates: api.checkMcpUpdates,
  fetchOperatorSessionStatus: api.fetchOperatorSessionStatus,
}));

/**
 * Server rendering never runs effects. The page test collects them to run the
 * mount and poll effects by hand, and seeds the server list so the poll
 * starts: the page's only state that starts as an empty array is that list.
 * Without a seed, both hooks behave as React's own.
 */
const hooks = vi.hoisted(() => ({ effects: [] as Array<() => unknown>, servers: null as unknown[] | null }));
vi.mock('react', async (importOriginal) => {
  const actual = await importOriginal<typeof import('react')>();
  return {
    ...actual,
    useEffect: (effect: () => unknown) => {
      hooks.effects.push(effect);
    },
    useState: (initial: unknown) =>
      actual.useState(Array.isArray(initial) && initial.length === 0 && hooks.servers ? hooks.servers : initial),
  };
});

import { LanguageProvider } from '@/lib/i18n';
import { translator, type Locale } from '@/lib/locale';
import { McpServersPage, McpServersView, removeServerDescription } from './McpServersPage';
import {
  configServer,
  httpServer,
  mcpPolicy,
  mcpStatus,
  packageUpdate,
  stdioServer,
  updateCheck,
} from '@/components/mcp/test-fixtures';

const noop = () => {};

afterEach(() => {
  store.state.settings.language = 'en';
});

type ViewProps = ComponentProps<typeof McpServersView>;

function renderView(props: Partial<ViewProps> = {}, locale: Locale = 'en'): string {
  store.state.settings.language = locale;
  return renderToStaticMarkup(
    <MemoryRouter>
      <LanguageProvider>
        <McpServersView
          load="ready"
          servers={[]}
          policy={mcpPolicy()}
          operator="signed-in"
          onRetry={noop}
          onAdd={noop}
          onCheckUpdates={noop}
          onEdit={noop}
          onRemove={noop}
          onToggle={noop}
          onTest={noop}
          onRefresh={noop}
          onDismissReport={noop}
          onUpdate={noop}
          {...props}
        />
      </LanguageProvider>
    </MemoryRouter>,
  );
}

/** The text a sighted reader sees, without markup. */
function textOf(html: string): string {
  return html.replace(/<[^>]+>/g, '');
}

/** The markup of the list item for one server. */
function card(html: string, id: string): string {
  const start = html.indexOf(`aria-labelledby="mcp-server-${id}-name"`);
  expect(start, id).toBeGreaterThan(-1);
  return html.slice(start, html.indexOf('</li>', start));
}

/** Whether a <button> with this accessible name is enabled. */
function button(html: string, name: string): { exists: boolean; disabled: boolean } {
  const tag = html.match(new RegExp(`<button(?=[^>]*aria-label="${name}")[^>]*>`))?.[0];
  return { exists: !!tag, disabled: !!tag && /\sdisabled=""/.test(tag) };
}

describe('MCP Servers page', () => {
  it('announces the first load', () => {
    expect(renderView({ load: 'loading' })).toMatch(/role="status"[^>]*>.*Loading MCP servers…/);
  });

  it('offers a way back after a failed load', () => {
    const html = renderView({ load: 'error', error: 'Couldn’t reach the ALP server. Check that it’s running, then try again.' });

    expect(html).toMatch(/role="alert"/);
    expect(textOf(html)).toContain('Couldn’t load the MCP servers.');
    expect(textOf(html)).toContain('Couldn’t reach the ALP server.');
    expect(html).toMatch(/<button[^>]*>Try Again<\/button>/);
  });

  it('starts empty with one way to add a server', () => {
    const html = renderView();

    expect(textOf(html)).toContain('No MCP servers yet');
    expect(textOf(html)).toContain('New servers are active');
    expect(html.match(/>Add Server<\/button>/g)).toHaveLength(1);
  });

  it('lists managed servers with their actions and config servers read-only', () => {
    const files = stdioServer({
      status: mcpStatus({ state: 'connected', tool_count: 3 }),
      agents: [{ id: 'a1', name: 'Scout', active: true }, { id: 'a2', name: 'Writer', active: true }],
    });
    const web = httpServer({ active: false, status: mcpStatus({ state: 'inactive' }) });
    const calendar = configServer();
    const html = renderView({ servers: [files, web, calendar] });

    const managed = card(html, 'files');
    expect(textOf(managed)).toContain('Command (stdio) · npx -y @modelcontextprotocol/server-filesystem /Users/me/notes');
    expect(textOf(managed)).toContain('Active');
    expect(textOf(managed)).toContain('Connected');
    expect(textOf(managed)).toContain('3 tools');
    expect(textOf(managed)).toContain('Used by Scout and Writer');
    for (const name of ['Edit Files', 'Deactivate Files', 'Remove Files', 'Test Connection to Files', 'Refresh Tools for Files']) {
      expect(button(managed, name), name).toEqual({ exists: true, disabled: false });
    }

    const inactive = card(html, 'web');
    expect(textOf(inactive)).toContain('Inactive');
    expect(textOf(inactive)).toContain('Not connected');
    expect(button(inactive, 'Activate Web Search')).toEqual({ exists: true, disabled: false });
    expect(button(inactive, 'Refresh Tools for Web Search').disabled).toBe(true);

    const fromConfig = card(html, 'config-1');
    expect(textOf(fromConfig)).toContain('From config.toml');
    expect(textOf(fromConfig)).toContain('calendar-mcp (2 hidden arguments)');
    // Access is explicit: a config server reaches an agent only through a grant.
    expect(textOf(fromConfig)).toContain('No agent is granted this server yet. Grant it on an agent’s MCP Servers tab.');
    for (const name of ['Edit Calendar', 'Deactivate Calendar', 'Remove Calendar']) {
      expect(button(fromConfig, name).exists, name).toBe(false);
    }
    expect(button(fromConfig, 'Test Connection to Calendar').exists).toBe(true);
    expect(button(fromConfig, 'Refresh Tools for Calendar').exists).toBe(true);
  });

  it('explains a failed connection and offers Retry', () => {
    const html = renderView({
      servers: [stdioServer({ status: mcpStatus({ state: 'error', error_code: 'spawn_failed', error: 'npx: not found' }) })],
    });

    expect(textOf(html)).toContain('Can’t connect');
    expect(textOf(html)).toContain('The command couldn’t start.');
    expect(textOf(html)).toContain('npx: not found');
    expect(button(html, 'Retry connecting to Files')).toEqual({ exists: true, disabled: false });
  });

  it('shows why the policy blocks a server', () => {
    const html = renderView({
      servers: [httpServer({ policy_error: { code: 'https_required', message: 'Use https:// for MCP servers on this deployment' } })],
    });
    expect(textOf(html)).toContain('Blocked by this ALP server’s policy');
    expect(textOf(html)).toContain('Use https:// for MCP servers on this deployment');
  });

  it('explains that management is off and disables every change', () => {
    const html = renderView({ policy: mcpPolicy({ mode: 'off', management_enabled: false, stdio_allowed: false }), servers: [stdioServer()] });

    expect(textOf(html)).toContain('Server management is off');
    const add = html.match(/<button[^>]*>(?:(?!<\/button>).)*Add Server<\/button>/)?.[0] ?? '';
    expect(add).toMatch(/^<button[^>]*\sdisabled=""/);
    expect(button(html, 'Edit Files').disabled).toBe(true);
    expect(button(html, 'Remove Files').disabled).toBe(true);
    expect(button(html, 'Test Connection to Files').disabled).toBe(false);
  });

  it('explains why commands are off on a network-reachable server', () => {
    const html = renderView({ policy: mcpPolicy({ mode: 'restricted', stdio_allowed: false, allowed_hosts: ['*.example.com'] }) });

    expect(textOf(html)).toContain('Commands are off');
    expect(textOf(html)).toContain('Add servers by their https:// URL.');
    expect(textOf(html)).toContain('Allowed hosts: *.example.com');
  });

  it('shows a test report, with friendly copy for OAuth', () => {
    const html = renderView({
      servers: [httpServer()],
      outcomes: {
        web: {
          report: {
            ok: false,
            error_code: 'oauth_required',
            error: 'The server requires OAuth authorization',
            protocol_version: null,
            server_info: {},
            capabilities: {},
            tools: [],
            skipped_tools: [],
            duration_ms: 120,
          },
        },
      },
    });

    expect(textOf(html)).toContain('Connection failed');
    expect(textOf(html)).toContain('ALP connects with a bearer token only.');
    expect(textOf(html)).toContain('The server requires OAuth authorization');
    expect(html).toContain('aria-label="Close test result"');
  });

  it('lists the tools of a working server', () => {
    const html = renderView({
      servers: [httpServer()],
      outcomes: {
        web: {
          report: {
            ok: true,
            error_code: null,
            error: null,
            protocol_version: '2026-07-28',
            server_info: { name: 'search-server', version: '1.2.0' },
            capabilities: { tools: true },
            tools: [{ name: 'search', title: 'Search', description: 'Search the web' }],
            skipped_tools: ['bad name'],
            duration_ms: 87,
          },
        },
      },
    });

    expect(textOf(html)).toContain('Connection works');
    expect(textOf(html)).toContain('search-server 1.2.0');
    expect(textOf(html)).toContain('2026-07-28');
    expect(textOf(html)).toContain('The server offers 1 tool:');
    expect(textOf(html)).toContain('Search the web');
    expect(textOf(html)).toContain('ALP skipped 1 tool it can’t use: bad name');
  });

  it('is translated', () => {
    const html = renderView({ servers: [stdioServer()] }, 'de');

    expect(html).toMatch(/<h1[^>]*>MCP-Server<\/h1>/);
    expect(textOf(html)).toContain('Verbindung testen');
    expect(textOf(html)).toContain('Befehl (stdio)');
    expect(textOf(html)).not.toContain('Test Connection');
  });
});

// Adding, editing, turning a server on or off, updating and removing it need
// the operator session; tests, refreshes and update checks need the API key.
describe('the operator session', () => {
  const files = stdioServer({ status: mcpStatus({ state: 'connected', tool_count: 3 }) });
  const check = updateCheck({ servers: [packageUpdate()] });
  const SIGN_IN = 'Sign in as the operator to change MCP servers';

  it('says nothing while the operator is signed in', () => {
    const html = renderView({ servers: [files] });
    expect(textOf(html)).not.toContain(SIGN_IN);
    expect(textOf(html)).not.toContain('MCP servers can’t be changed from here');
  });

  it('asks a signed-out tab to sign in, and still lets it try a change', () => {
    const html = renderView({ servers: [files], operator: 'signed-out' });

    expect(textOf(html)).toContain(SIGN_IN);
    expect(textOf(html)).toContain('You can still view and test servers, refresh their tools and check for updates.');
    expect(html).toContain('href="/settings#settings-operator"');
    // The server answers a change with the sign-in notice in the form.
    expect(button(html, 'Edit Files').disabled).toBe(false);
  });

  it('turns off every change on a server without operator sessions, but not tests or checks', () => {
    const html = renderView({ servers: [files], updateCheck: check, operator: 'unavailable' });

    expect(textOf(html)).toContain('MCP servers can’t be changed from here');
    expect(textOf(html)).toContain('[tools.mcp] in config.toml');
    expect(html).not.toContain('href="/settings#settings-operator"');
    const add = html.match(/<button[^>]*>(?:(?!<\/button>).)*Add Server<\/button>/)?.[0] ?? '';
    expect(add).toMatch(/^<button[^>]*\sdisabled=""/);
    const managed = card(html, 'files');
    expect(button(managed, 'Edit Files').disabled).toBe(true);
    expect(button(managed, 'Deactivate Files').disabled).toBe(true);
    expect(button(managed, 'Remove Files').disabled).toBe(true);
    expect(button(managed, 'Update to 2.4.3 for Files').disabled).toBe(true);
    expect(button(managed, 'Test Connection to Files').disabled).toBe(false);
    expect(button(managed, 'Refresh Tools for Files').disabled).toBe(false);
    const checkButton = html.match(/<button[^>]*>(?:(?!<\/button>).)*Check for Updates<\/button>/)?.[0] ?? '';
    expect(checkButton).not.toMatch(/aria-disabled="true"|\sdisabled=""/);
  });

  it('leaves the explanation to the policy notice while management is off', () => {
    const html = renderView({
      servers: [files],
      operator: 'signed-out',
      policy: mcpPolicy({ mode: 'off', management_enabled: false }),
    });
    expect(textOf(html)).toContain('Server management is off');
    expect(textOf(html)).not.toContain(SIGN_IN);
  });

  it('is translated', () => {
    const text = textOf(renderView({ servers: [files], operator: 'signed-out' }, 'de'));
    expect(text).toContain('Melde dich als Operator an, um MCP-Server zu ändern');
    expect(text).not.toContain(SIGN_IN);
  });
});

describe('removing a server', () => {
  const en = translator('en');

  it('names every agent that loses its tools', () => {
    const server = stdioServer({ agents: [{ id: 'a1', name: 'Scout', active: true }, { id: 'a2', name: 'Writer', active: true }] });
    expect(removeServerDescription(server, 'en', en)).toBe('2 agents lose its tools: Scout and Writer. You can’t undo this.');
    expect(removeServerDescription(stdioServer({ agents: [{ id: 'a1', name: 'Scout', active: true }] }), 'en', en))
      .toBe('1 agent loses its tools: Scout. You can’t undo this.');
  });

  // Every agent that uses tools gets an active server's tools unless it
  // turned the server off; such an agent loses nothing.
  it('leaves out agents that turned the server off', () => {
    const server = stdioServer({ agents: [{ id: 'a1', name: 'Scout', active: true }, { id: 'a2', name: 'Writer', active: false }] });
    expect(removeServerDescription(server, 'en', en)).toBe('1 agent loses its tools: Scout. You can’t undo this.');
    const html = renderView({ servers: [server] });
    expect(textOf(card(html, 'files'))).toContain('Used by Scout');
    expect(textOf(card(html, 'files'))).not.toContain('Writer');
  });

  it('says when no agent is affected', () => {
    expect(removeServerDescription(stdioServer(), 'en', en)).toBe('No agent uses this server. You can’t undo this.');
  });

  it('reads naturally in other languages', () => {
    const server = stdioServer({ agents: [{ id: 'a1', name: 'Scout', active: true }, { id: 'a2', name: 'Writer', active: true }] });
    expect(removeServerDescription(server, 'de', translator('de'))).toBe(
      '2 Agenten verlieren seine Werkzeuge: Scout und Writer. Das lässt sich nicht rückgängig machen.',
    );
  });
});

describe('package updates', () => {
  /** The <button> whose visible text is `text`. */
  function buttonWithText(html: string, text: string): string {
    return html.match(new RegExp(`<button[^>]*>(?:(?!</button>).)*${text}</button>`))?.[0] ?? '';
  }

  const servers = [
    stdioServer(),
    stdioServer({ id: 'fetch', name: 'Fetch' }),
    stdioServer({ id: 'git', name: 'Git' }),
    stdioServer({ id: 'memory', name: 'Memory' }),
    stdioServer({ id: 'search', name: 'Search' }),
    configServer(),
    httpServer(),
  ];
  const check = updateCheck({
    servers: [
      packageUpdate(),
      packageUpdate({ id: 'fetch', name: 'Fetch', ecosystem: 'pypi', package: 'mcp-server-fetch', current: '1.9.0', latest: '2.0.1', status: 'major_update' }),
      packageUpdate({ id: 'git', name: 'Git', package: 'mcp-git', current: '0.6.2', latest: '0.6.2', status: 'up_to_date' }),
      packageUpdate({ id: 'memory', name: 'Memory', package: 'mcp-memory', current: null, status: 'unpinned' }),
      packageUpdate({ id: 'search', name: 'Search', package: 'mcp-search', current: '1.0.0', latest: null, status: 'error', error: 'registry.npmjs.org is unreachable' }),
      packageUpdate({ source: 'config', id: 'config-1', name: 'Calendar', package: 'calendar-mcp', current: '1.2.0', latest: '1.3.0', revision: undefined }),
    ],
  });

  it('offers Check for Updates beside Add Server, and shows nothing before a check', () => {
    const html = renderView({ servers });

    const header = html.slice(html.indexOf('<header'), html.indexOf('</header>'));
    const checkButton = buttonWithText(header, 'Check for Updates');
    expect(checkButton).not.toBe('');
    expect(checkButton).not.toMatch(/aria-disabled="true"|\sdisabled=""/);
    expect(checkButton).toContain('title="Looks up the newest versions on npm and PyPI."');
    // Secondary, so Add Server stays the one primary action, and it comes first.
    expect(header.indexOf('Check for Updates')).toBeLessThan(header.indexOf('Add Server'));
    expect(textOf(html)).not.toMatch(/updates available|Up to date|Version .* is available|Not pinned/);
  });

  it('can’t check while management is off', () => {
    const html = renderView({ servers, policy: mcpPolicy({ mode: 'off', management_enabled: false }) });
    expect(buttonWithText(html, 'Check for Updates')).toContain('aria-disabled="true"');
  });

  it('keeps the button focusable and the updates closed while it checks', () => {
    const html = renderView({ servers, updateCheck: check, checking: true });

    const checking = buttonWithText(html, 'Checking…');
    expect(checking).toContain('aria-disabled="true"');
    expect(checking).not.toMatch(/\sdisabled=""/);
    expect(checking).toContain('animate-spin');
    expect(button(html, 'Update to 2.4.3 for Files').disabled).toBe(true);
  });

  it('sums up the check: updates, failures, time and the automatic-update setting', () => {
    const html = renderView({ servers, updateCheck: check });
    const text = textOf(html);
    const time = new Intl.DateTimeFormat('en', { hour: 'numeric', minute: '2-digit' }).format(new Date(check.checked_at));

    expect(text).toContain(`3 updates available · Checked at ${time}`);
    expect(html).toContain(`<time dateTime="${check.checked_at}"`);
    expect(text).toContain('Couldn’t check 1 package.');
    expect(text).toContain('Automatic updates are off. To change this, set auto_update under [tools.mcp] in config.toml.');
    expect(text).toContain('ALP offers only releases that are at least 7 days old.');
  });

  it('says when every package is up to date and automatic updates are on', () => {
    const html = renderView({
      servers,
      updateCheck: updateCheck({ auto_update: true, servers: [packageUpdate({ status: 'up_to_date', current: '2.4.3' })] }),
    });
    expect(textOf(html)).toContain('All MCP packages are up to date');
    expect(textOf(html)).toContain('Automatic updates are on.');
  });

  it('shows each server’s result in its card', () => {
    const html = renderView({ servers, updateCheck: check });

    const files = card(html, 'files');
    expect(textOf(files)).toContain('Version 2.4.3 is available. This server uses 2.4.1.');
    expect(textOf(files)).toContain('npm · @modelcontextprotocol/server-filesystem');
    expect(textOf(files)).not.toContain('Major update');
    expect(button(files, 'Update to 2.4.3 for Files')).toEqual({ exists: true, disabled: false });
    expect(buttonWithText(files, 'Update to 2.4.3')).not.toBe('');

    const fetch = card(html, 'fetch');
    expect(textOf(fetch)).toContain('Version 2.0.1 is available. This server uses 1.9.0.');
    expect(textOf(fetch)).toContain('Major update');
    expect(textOf(fetch)).toContain('PyPI · mcp-server-fetch');
    expect(button(fetch, 'Update to 2.0.1 for Fetch')).toEqual({ exists: true, disabled: false });

    const git = card(html, 'git');
    expect(textOf(git)).toContain('Up to date · 0.6.2');
    expect(git).not.toMatch(/aria-label="Update to/);

    const memory = card(html, 'memory');
    expect(textOf(memory)).toContain('Not pinned to a version');
    expect(memory).not.toMatch(/aria-label="Update to/);

    const search = card(html, 'search');
    expect(search).toMatch(/class="[^"]*text-caution[^"]*"><svg[^>]*aria-hidden="true"/);
    expect(textOf(search)).toContain('Couldn’t check this package. registry.npmjs.org is unreachable');
    expect(search).not.toMatch(/aria-label="Update to/);

    // HTTP servers run no package, so the check doesn't list them.
    expect(textOf(card(html, 'web'))).not.toMatch(/Up to date|available|Not pinned|npm/);
  });

  it('tells config servers to update from the command line, without a button', () => {
    const calendar = card(renderView({ servers, updateCheck: check }), 'config-1');

    expect(textOf(calendar)).toContain('Version 1.3.0 is available. This server uses 1.2.0.');
    expect(textOf(calendar)).toContain('Run alp add --update Calendar to update.');
    expect(calendar).toMatch(/<code dir="ltr"[^>]*>alp add --update Calendar<\/code>/);
    expect(calendar).not.toMatch(/aria-label="Update to/);
    expect(calendar).not.toContain('>Update to 1.3.0<');
  });

  it('shows an update in progress and blocks the card’s other actions', () => {
    const card_ = card(renderView({ servers, updateCheck: check, busy: { files: 'update' } }), 'files');

    const update = card_.match(/<button(?=[^>]*aria-label="Update to 2\.4\.3 for Files")[^>]*>(?:(?!<\/button>).)*<\/button>/)?.[0] ?? '';
    expect(update).toMatch(/\sdisabled=""/);
    expect(update).toContain('animate-spin');
    expect(button(card_, 'Edit Files').disabled).toBe(true);
    expect(button(card_, 'Remove Files').disabled).toBe(true);
  });

  it('can’t update while management is off', () => {
    const html = renderView({ servers, updateCheck: check, policy: mcpPolicy({ mode: 'off', management_enabled: false }) });
    expect(button(card(html, 'files'), 'Update to 2.4.3 for Files').disabled).toBe(true);
  });

  it('announces results in the polite live region', () => {
    const html = renderView({ servers, updateCheck: check, announcement: '3 updates available. Couldn’t check 1 package.' });
    expect(html).toContain('<p role="status" class="sr-only">3 updates available. Couldn’t check 1 package.</p>');
  });

  it('is translated', () => {
    const html = renderView({ servers, updateCheck: check }, 'de');
    const text = textOf(html);

    expect(text).toContain('Nach Updates suchen');
    expect(text).toContain('3 Updates verfügbar');
    expect(text).toContain('Version 2.4.3 ist verfügbar. Dieser Server verwendet 2.4.1.');
    expect(text).toContain('Neue Hauptversion');
    expect(text).toContain('Führe alp add --update Calendar aus, um zu aktualisieren.');
    expect(html).toContain('aria-label="Auf 2.4.3 aktualisieren: Files"');
    expect(text).not.toContain('Check for Updates');
  });
});

describe('checking for updates only on request', () => {
  afterEach(() => {
    hooks.servers = null;
    hooks.effects.length = 0;
    api.fetchMcpServers.mockReset();
    api.checkMcpUpdates.mockReset();
    vi.useRealTimers();
  });

  it('never reaches the registries on load or on the poll', async () => {
    vi.useFakeTimers();
    const connecting = stdioServer({ status: mcpStatus({ state: 'connecting' }) });
    api.fetchMcpServers.mockResolvedValue({ servers: [connecting], policy: mcpPolicy() });
    hooks.servers = [connecting];
    hooks.effects.length = 0;

    const html = renderToStaticMarkup(
      <LanguageProvider>
        <McpServersPage />
      </LanguageProvider>,
    );
    expect(textOf(html)).toContain('Loading MCP servers…');
    expect(hooks.effects.length).toBeGreaterThanOrEqual(3);

    const cleanups = hooks.effects.map((effect) => effect());
    await vi.advanceTimersByTimeAsync(0);
    expect(api.fetchMcpServers).toHaveBeenCalledTimes(1);

    // A connecting server keeps the 3 s poll running.
    await vi.advanceTimersByTimeAsync(3000 * 3);
    expect(api.fetchMcpServers).toHaveBeenCalledTimes(4);
    expect(api.checkMcpUpdates).not.toHaveBeenCalled();

    for (const cleanup of cleanups) if (typeof cleanup === 'function') cleanup();
    await vi.advanceTimersByTimeAsync(3000 * 2);
    expect(api.fetchMcpServers).toHaveBeenCalledTimes(4);
  });
});

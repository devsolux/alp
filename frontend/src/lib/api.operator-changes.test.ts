import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

// Creating and changing managed agents, their MCP grants, channels and tool
// keys, the MCP server catalog and teams needs the operator session; previews,
// connection tests and update checks need only the API key. A refused change
// drops the session it sent and fails with a code the pages act on.

class MemoryStorage {
  private store = new Map<string, string>();
  getItem(k: string): string | null {
    return this.store.has(k) ? (this.store.get(k) as string) : null;
  }
  setItem(k: string, v: string): void {
    this.store.set(k, String(v));
  }
  removeItem(k: string): void {
    this.store.delete(k);
  }
}

const fetchMock = vi.fn<typeof fetch>();
const TOKEN = 'alp_op_session-token';
const NEEDS_SESSION = 'This action needs an operator session. Sign in as the operator in Settings.';
const UNAVAILABLE = 'Operator sessions are not available on this server.';

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });
}

beforeEach(() => {
  vi.resetModules();
  vi.stubEnv('VITE_API_URL', '');
  fetchMock.mockReset();
  vi.stubGlobal('fetch', fetchMock);
  vi.stubGlobal('localStorage', new MemoryStorage());
  vi.stubGlobal('sessionStorage', new MemoryStorage());
});

afterEach(() => {
  vi.unstubAllEnvs();
  vi.unstubAllGlobals();
});

async function signIn() {
  const { useOperatorSession } = await import('./operator-session');
  useOperatorSession.getState().setSession({
    token: TOKEN,
    server: '',
    operatorId: 'op-1',
    createdAt: 1,
    expiresAt: 4_000_000_000,
    controlTools: false,
  });
}

const operatorHeader = () => new Headers(fetchMock.mock.calls[0][1]?.headers as HeadersInit).get('X-ALP-Operator');

type Api = typeof import('./api');

/** One change per guarded route family, as the pages send it. */
const CHANGES: [string, (api: Api) => Promise<unknown>][] = [
  ['create an agent', (api) => api.createManagedAgent({ name: 'Scout' })],
  ['edit an agent', (api) => api.updateManagedAgent('a1', { name: 'Scout' }, 3)],
  ['archive an agent', (api) => api.archiveManagedAgent('a1', 3)],
  ['change an agent’s grants', (api) => api.changeAgentGrants('a1', { connectors: [{ id: 'gmail' }] }, 3)],
  [
    'add an MCP server to an agent',
    (api) => api.createAgentMcpServer('a1', { server: { transport: 'streamable_http', name: 'Docs', url: 'https://mcp.example.com' } as never }),
  ],
  ['create a team', (api) => api.createTeam({ name: 'Copy', lead: 'a1', members: [] })],
  ['edit a team', (api) => api.updateTeam('t1', { name: 'New' }, 2)],
  ['pause a team', (api) => api.setTeamStatus('t1', 'paused', 2)],
  ['import a team', (api) => api.importTeam({ template: 'marketing' })],
  [
    'add an MCP server to the catalog',
    (api) => api.createMcpServer({ transport: 'streamable_http', name: 'Docs', url: 'https://mcp.example.com' } as never),
  ],
  [
    'edit an MCP server',
    (api) => api.replaceMcpServer('s1', { transport: 'streamable_http', name: 'Docs', url: 'https://mcp.example.com' } as never, 2),
  ],
  ['turn an MCP server off', (api) => api.patchMcpServer('s1', { active: false, expected_revision: 2 })],
  ['remove an MCP server', (api) => api.deleteMcpServer('s1')],
  ['update an MCP server’s package', (api) => api.updateMcpServerPackage('s1', '1.2.0', 2)],
  ['connect a channel', (api) => api.bindAgentChannel('a1', 'slack', { bot_token: 'xoxb' })],
  ['disconnect a channel', (api) => api.unbindAgentChannel('a1', 'b1')],
  ['register the SendBlue webhook', (api) => api.sendblueRegisterWebhook('key', 'secret', 'https://a.example/webhooks/sendblue')],
  ['save a tool key', (api) => api.saveToolCredentials('web_search', { TAVILY_API_KEY: 'tvly' })],
  ['remove a tool key', (api) => api.deleteToolCredential('web_search', 'TAVILY_API_KEY')],
];

describe.each(CHANGES)('%s', (_label, change) => {
  it('sends the operator session', async () => {
    await signIn();
    fetchMock.mockResolvedValue(json({}));
    await change(await import('./api'));
    expect(operatorHeader()).toBe(TOKEN);
  });

  it('drops a session the server refused and says the operator must sign in', async () => {
    await signIn();
    fetchMock.mockResolvedValue(json({ detail: NEEDS_SESSION }, 401));
    const api = await import('./api');
    await expect(change(api)).rejects.toMatchObject({ status: 401, code: 'operator_required' });
    const { useOperatorSession } = await import('./operator-session');
    expect(useOperatorSession.getState().session).toBeNull();
  });

  it('says when the server offers no operator sessions', async () => {
    fetchMock.mockResolvedValue(json({ detail: UNAVAILABLE }, 403));
    await expect(change(await import('./api'))).rejects.toMatchObject({ status: 403, code: 'operator_unavailable' });
  });
});

describe('reads, tests and update checks', () => {
  it.each<[string, (api: Api) => Promise<unknown>]>([
    ['test an MCP server', (api) => api.testMcpServer('s1')],
    ['refresh an MCP server', (api) => api.refreshMcpServer('s1')],
    ['check for MCP updates', (api) => api.checkMcpUpdates()],
    ['read a tool’s keys', (api) => api.fetchToolCredentialStatus('web_search')],
  ])('keeps the session when a refusal to %s is not about the operator', async (_label, read) => {
    await signIn();
    fetchMock.mockResolvedValue(json({ detail: 'Server error' }, 500));
    await expect(read(await import('./api'))).rejects.toBeInstanceOf(Error);
    const { useOperatorSession } = await import('./operator-session');
    expect(useOperatorSession.getState().session?.token).toBe(TOKEN);
  });
});

describe('a channel or tool key change the server refused for another reason', () => {
  it('keeps the server’s reason', async () => {
    fetchMock.mockResolvedValue(json({ detail: 'Agent not found' }, 404));
    const { bindAgentChannel } = await import('./api');
    await expect(bindAgentChannel('nope', 'slack')).rejects.toMatchObject({ status: 404, message: 'Agent not found' });
  });

  it('names the webhook when the server gave no reason for refusing it', async () => {
    fetchMock.mockResolvedValue(new Response('oops', { status: 502 }));
    const { sendblueRegisterWebhook } = await import('./api');
    await expect(sendblueRegisterWebhook('key', 'secret', 'https://a.example/webhooks/sendblue')).rejects.toMatchObject({
      status: 502,
      message: 'Webhook registration failed (HTTP 502)',
    });
  });

  it('says only the status when the server gave no reason', async () => {
    fetchMock.mockResolvedValue(new Response('oops', { status: 502 }));
    const { deleteToolCredential } = await import('./api');
    await expect(deleteToolCredential('web_search', 'TAVILY_API_KEY')).rejects.toMatchObject({
      status: 502,
      message: 'Failed: 502',
    });
  });
});

describe('other refusals', () => {
  it('keeps the server’s own code for a 403 that is not about the operator', async () => {
    fetchMock.mockResolvedValue(json({ detail: { code: 'management_disabled', message: 'Off.' } }, 403));
    const { createAgentMcpServer } = await import('./api');
    await expect(
      createAgentMcpServer('a1', { server: { transport: 'streamable_http', name: 'Docs', url: 'https://x' } as never }),
    ).rejects.toMatchObject({ code: 'management_disabled' });
  });

  it('keeps a session that a 401 for the API key did not refuse', async () => {
    await signIn();
    fetchMock.mockResolvedValue(json({ detail: 'Invalid API key' }, 401));
    const { createManagedAgent } = await import('./api');
    await expect(createManagedAgent({ name: 'Scout' })).rejects.toMatchObject({ status: 401, code: 'error' });
    const { useOperatorSession } = await import('./operator-session');
    expect(useOperatorSession.getState().session?.token).toBe(TOKEN);
  });
});

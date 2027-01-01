import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

// Managed-agent edits: config PATCHes with the revision they were made
// against, dry-run plans, archive, grants and the access view.

const fetchMock = vi.fn<typeof fetch>();

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });
}

const plan = {
  action: 'update',
  agent_id: 'a 1',
  expected_revision: 4,
  name: 'Scout',
  agent_type: 'monitor',
  diff: {},
  grants: [],
  warnings: [],
  affected: {},
  suggestions: {},
  digest: 'sha256:x',
  empty: false,
};

beforeEach(() => {
  vi.resetModules();
  vi.stubEnv('VITE_API_URL', '');
  fetchMock.mockReset();
  globalThis.fetch = fetchMock;
});

afterEach(() => {
  vi.unstubAllEnvs();
});

/** The one request sent, as [url, method, parsed body]. */
function sent(): [string, string, unknown] {
  expect(fetchMock).toHaveBeenCalledOnce();
  const [url, init] = fetchMock.mock.calls[0];
  return [String(url), init?.method ?? 'GET', init?.body ? JSON.parse(String(init.body)) : undefined];
}

describe('pausing, resuming and recovering', () => {
  it('returns whether the pause waits for the current run', async () => {
    fetchMock.mockResolvedValue(json({ status: 'running', pause_pending: true }));
    const { pauseManagedAgent } = await import('./api');

    await expect(pauseManagedAgent('a1')).resolves.toEqual({ status: 'running', pause_pending: true });
  });

  it.each(['pauseManagedAgent', 'resumeManagedAgent', 'recoverManagedAgent'] as const)(
    '%s fails with the reason the server gives',
    async (call) => {
      const detail = { code: 'agent_running', message: 'The agent is running. Recover it after the run ends' };
      fetchMock.mockImplementation(async () => json({ detail }, 409));
      const api = await import('./api');

      await expect(api[call]('a1')).rejects.toThrow(detail.message);

      fetchMock.mockImplementation(async () => new Response('oops', { status: 500 }));
      await expect(api[call]('a1')).rejects.toThrow('Failed: 500');
    },
  );
});

describe('agent settings', () => {
  it('sends a PATCH of the changed fields with the expected revision', async () => {
    fetchMock.mockResolvedValue(json({ id: 'a 1', revision: 5, plan }));
    const { updateManagedAgent } = await import('./api');

    await updateManagedAgent('a 1', { config: { model: 'qwen3.5:9b' } }, 4);
    expect(sent()).toEqual([
      '/v1/managed-agents/a%201',
      'PATCH',
      { config: { model: 'qwen3.5:9b' }, expected_revision: 4 },
    ]);
  });

  it('previews an edit with dry_run and returns the plan', async () => {
    fetchMock.mockResolvedValue(json({ plan }));
    const { previewManagedAgentUpdate } = await import('./api');

    await expect(previewManagedAgentUpdate('a1', { config: { instruction: null } }, 4)).resolves.toEqual(plan);
    expect(sent()).toEqual([
      '/v1/managed-agents/a1',
      'PATCH',
      { config: { instruction: null }, expected_revision: 4, dry_run: true },
    ]);
  });

  it('leaves the revision out when there is none to check', async () => {
    fetchMock.mockResolvedValue(json({ plan }));
    const { previewManagedAgentUpdate } = await import('./api');

    await previewManagedAgentUpdate('a1', { name: 'Scout' }, null);
    expect(sent()[2]).toEqual({ name: 'Scout', dry_run: true });
  });

  it('fails a stale edit with the revision conflict and the current revision', async () => {
    fetchMock.mockResolvedValue(json({
      detail: { code: 'revision_conflict', message: 'The agent changed', details: { current_revision: 6 } },
    }, 409));
    const { updateManagedAgent, ApiError } = await import('./api');

    const error = await updateManagedAgent('a1', { config: { model: 'm' } }, 4).catch((e: unknown) => e);
    expect(error).toBeInstanceOf(ApiError);
    expect(error).toMatchObject({ status: 409, code: 'revision_conflict', details: { current_revision: 6 } });
  });

  it('says when the server can’t be reached', async () => {
    fetchMock.mockRejectedValue(new TypeError('Failed to fetch'));
    const { updateManagedAgent } = await import('./api');

    await expect(updateManagedAgent('a1', {}, 1)).rejects.toMatchObject({ code: 'unreachable' });
  });

  it('creates an agent with public config fields and grants', async () => {
    fetchMock.mockResolvedValue(json({ id: 'a2', plan }, 201));
    const { createManagedAgent } = await import('./api');

    await createManagedAgent({ name: 'Scout', config: { model: 'm' }, grants: { mcp: [{ id: 'files' }] } });
    expect(sent()).toEqual([
      '/v1/managed-agents',
      'POST',
      { name: 'Scout', config: { model: 'm' }, grants: { mcp: [{ id: 'files' }] } },
    ]);
  });
});

describe('archive', () => {
  it('previews the archive with dry_run in the query', async () => {
    fetchMock.mockResolvedValue(json({ plan: { ...plan, action: 'archive' } }));
    const { previewArchiveManagedAgent } = await import('./api');

    await previewArchiveManagedAgent('a 1', 4);
    expect(sent()).toEqual(['/v1/managed-agents/a%201?expected_revision=4&dry_run=true', 'DELETE', undefined]);
  });

  it('archives with the plan’s revision', async () => {
    fetchMock.mockResolvedValue(json({ status: 'archived', plan }));
    const { archiveManagedAgent } = await import('./api');

    await archiveManagedAgent('a1', 5);
    expect(sent()).toEqual(['/v1/managed-agents/a1?expected_revision=5', 'DELETE', undefined]);
  });
});

describe('access and grants', () => {
  it('reads the agent’s access', async () => {
    fetchMock.mockResolvedValue(json({ agent: {}, grants: {}, revisions: [], skills: [] }));
    const { fetchAgentAccess } = await import('./api');

    await fetchAgentAccess('a/1');
    expect(sent()).toEqual(['/v1/managed-agents/a%2F1/access', 'GET', undefined]);
  });

  it('previews and applies grant changes in one body', async () => {
    const grants = {
      skills: [{ id: 'local:notes', active: true, slots: { files: 'config:files' } }],
      connectors: [{ id: 'gmail', tools: null, search: false }],
      mcp: [{ id: 'web', remove: true }],
    };
    fetchMock.mockResolvedValueOnce(json({ plan })).mockResolvedValueOnce(json({ agent: {}, grants: {}, plan }));
    const { previewAgentGrants, changeAgentGrants } = await import('./api');

    await previewAgentGrants('a1', grants, 4);
    await changeAgentGrants('a1', grants, 4);
    const bodies = fetchMock.mock.calls.map(([url, init]) => [String(url), init?.method, JSON.parse(String(init?.body))]);
    expect(bodies).toEqual([
      ['/v1/managed-agents/a1/grants', 'POST', { grants, expected_revision: 4, dry_run: true }],
      ['/v1/managed-agents/a1/grants', 'POST', { grants, expected_revision: 4 }],
    ]);
  });

  it('keeps the settings link of a connector that isn’t connected', async () => {
    fetchMock.mockResolvedValue(json({
      detail: { code: 'connector_not_connected', message: 'Connect gmail first', details: { settings: '/connectors#gmail' } },
    }, 409));
    const { previewAgentGrants } = await import('./api');

    await expect(previewAgentGrants('a1', { connectors: [{ id: 'gmail' }] }, 1)).rejects.toMatchObject({
      code: 'connector_not_connected',
      details: { settings: '/connectors#gmail' },
    });
  });

  it('lists the agents without any grant', async () => {
    fetchMock.mockResolvedValue(json({ agents: [{ id: 'a1', name: 'Scout', agent_type: 'monitor' }] }));
    const { fetchUngrantedAgents } = await import('./api');

    await expect(fetchUngrantedAgents()).resolves.toEqual([{ id: 'a1', name: 'Scout', agent_type: 'monitor' }]);
    expect(sent()[0]).toBe('/v1/managed-agents/access/ungranted');
  });
});

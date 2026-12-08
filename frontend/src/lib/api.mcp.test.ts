import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const fetchMock = vi.fn<typeof fetch>();

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });
}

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

describe('validationField', () => {
  it('drops the request wrapper and the transport tag', async () => {
    const { validationField } = await import('./api');

    expect(validationField(['body', 'stdio', 'name'])).toBe('name');
    expect(validationField(['body', 'server', 'stdio', 'args', 1])).toBe('args[1]');
    expect(validationField(['body', 'server', 'stdio', 'env', 0, 'name'])).toBe('env[0].name');
    expect(validationField(['body', 'streamable_http', 'token', 'action'])).toBe('token.action');
    expect(validationField(['body', 'tools', 'mode'])).toBe('tools.mode');
    expect(validationField(['body'])).toBeNull();
    expect(validationField('name')).toBeNull();
  });
});

describe('readApiError', () => {
  it('keeps the code, message and field of a structured detail', async () => {
    const { readApiError } = await import('./api');
    const error = await readApiError(
      json({ detail: { code: 'invalid', message: 'must be an absolute path', field: 'cwd' } }, 422),
      'Couldn’t save',
    );

    expect(error.status).toBe(422);
    expect(error.code).toBe('invalid');
    expect(error.field).toBe('cwd');
    expect(error.fields).toEqual({ cwd: 'must be an absolute path' });
    expect(error.message).toBe('must be an absolute path');
  });

  it('maps FastAPI’s list of validation errors to fields', async () => {
    const { readApiError } = await import('./api');
    const error = await readApiError(
      json({
        detail: [
          { type: 'string_too_long', loc: ['body', 'server', 'stdio', 'name'], msg: 'String should have at most 64 characters' },
          { type: 'string_type', loc: ['body', 'server', 'stdio', 'args', 1], msg: 'Input should be a valid string' },
          { type: 'union_tag_invalid', loc: ['body'], msg: 'Input tag does not match' },
        ],
      }, 422),
      'Couldn’t save',
    );

    expect(error.code).toBe('invalid');
    expect(error.field).toBe('name');
    expect(error.fields).toEqual({
      name: 'String should have at most 64 characters',
      'args[1]': 'Input should be a valid string',
    });
    expect(error.message).toContain('Input tag does not match');
  });

  it('reads a plain string detail and a body that is not JSON', async () => {
    const { readApiError } = await import('./api');

    const text = await readApiError(json({ detail: 'Not Found' }, 404), 'Couldn’t load');
    expect([text.message, text.code]).toEqual(['Not Found', 'error']);

    const html = await readApiError(new Response('<html>', { status: 502 }), 'Couldn’t load');
    expect([html.message, html.status]).toEqual(['Couldn’t load (HTTP 502)', 502]);
  });
});

describe('MCP server requests', () => {
  it('lists servers with their policy', async () => {
    fetchMock.mockResolvedValue(json({ servers: [], policy: { mode: 'local' } }));
    const { fetchMcpServers } = await import('./api');

    await expect(fetchMcpServers()).resolves.toEqual({ servers: [], policy: { mode: 'local' } });
    expect(sent()).toEqual(['/v1/mcp/servers', 'GET', undefined]);
  });

  it('replaces a server with the revision it loaded', async () => {
    fetchMock.mockResolvedValue(json({ id: 's 1' }));
    const { replaceMcpServer } = await import('./api');
    const server = { transport: 'stdio' as const, name: 'Files', command: 'npx', args: ['-y', 'files'] };

    await replaceMcpServer('s 1', server, 4);
    expect(sent()).toEqual(['/v1/mcp/servers/s%201', 'PUT', { server, expected_revision: 4 }]);
  });

  it('tests a draft with the saved secrets of the server being edited', async () => {
    fetchMock.mockResolvedValue(json({ ok: true, tools: [] }));
    const { testMcpServerDraft } = await import('./api');
    const server = { transport: 'streamable_http' as const, name: 'Web', url: 'https://mcp.example', auth: 'bearer' as const, token: { action: 'keep' as const } };

    await testMcpServerDraft(server, 'abc');
    expect(sent()).toEqual(['/v1/mcp/servers/test', 'POST', { server, server_id: 'abc' }]);
  });

  it('activates and deactivates with a PATCH', async () => {
    fetchMock.mockResolvedValue(json({ id: 'abc', active: false }));
    const { patchMcpServer } = await import('./api');

    await patchMcpServer('abc', { active: false, expected_revision: 2 });
    expect(sent()).toEqual(['/v1/mcp/servers/abc', 'PATCH', { active: false, expected_revision: 2 }]);
  });

  it('throws a revision conflict with its code', async () => {
    fetchMock.mockResolvedValue(
      json({ detail: { code: 'revision_conflict', message: 'The MCP server was changed elsewhere; reload and try again' } }, 409),
    );
    const { ApiError, patchMcpServer } = await import('./api');

    const error = await patchMcpServer('abc', { active: true, expected_revision: 1 }).catch((err: unknown) => err);
    expect(error).toBeInstanceOf(ApiError);
    expect(error).toMatchObject({ status: 409, code: 'revision_conflict', field: null });
  });

  it('reports an unreachable server with its own code', async () => {
    fetchMock.mockRejectedValue(new TypeError('Failed to fetch'));
    const { fetchMcpServers } = await import('./api');

    await expect(fetchMcpServers()).rejects.toMatchObject({ code: 'unreachable' });
  });
});

describe('MCP package updates', () => {
  const check = {
    checked_at: '2026-12-07T10:15:00Z',
    auto_update: false,
    min_age_days: 7,
    servers: [
      {
        source: 'managed',
        id: 'files',
        name: 'Files',
        ecosystem: 'npm',
        package: '@modelcontextprotocol/server-filesystem',
        current: '2.4.1',
        latest: '2.4.3',
        status: 'update_available',
        revision: 3,
      },
    ],
  };

  it('checks for updates with a bodiless POST', async () => {
    fetchMock.mockResolvedValue(json(check));
    const { checkMcpUpdates } = await import('./api');

    await expect(checkMcpUpdates()).resolves.toEqual(check);
    expect(sent()).toEqual(['/v1/mcp/updates/check', 'POST', undefined]);
  });

  it('explains that management is off', async () => {
    fetchMock.mockResolvedValue(
      json({ detail: { code: 'management_disabled', message: 'MCP server management is disabled' } }, 403),
    );
    const { ApiError, checkMcpUpdates } = await import('./api');

    const error = await checkMcpUpdates().catch((err: unknown) => err);
    expect(error).toBeInstanceOf(ApiError);
    expect(error).toMatchObject({ status: 403, code: 'management_disabled', message: 'MCP server management is disabled' });
  });

  it('pins a package to a version with the revision from the check', async () => {
    fetchMock.mockResolvedValue(json({ id: 's 1', revision: 4 }));
    const { updateMcpServerPackage } = await import('./api');

    await expect(updateMcpServerPackage('s 1', '2.4.3', 3)).resolves.toEqual({ id: 's 1', revision: 4 });
    expect(sent()).toEqual(['/v1/mcp/servers/s%201/update', 'POST', { version: '2.4.3', expected_revision: 3 }]);
    expect(fetchMock.mock.calls[0][1]?.headers).toMatchObject({ 'Content-Type': 'application/json' });
  });

  it('leaves out an unknown revision', async () => {
    fetchMock.mockResolvedValue(json({ id: 'abc' }));
    const { updateMcpServerPackage } = await import('./api');

    await updateMcpServerPackage('abc', '1.0.0', null);
    expect(sent()).toEqual(['/v1/mcp/servers/abc/update', 'POST', { version: '1.0.0' }]);
  });

  it('throws a stale revision as a 409 with the server’s message', async () => {
    fetchMock.mockResolvedValue(
      json({ detail: { code: 'revision_conflict', message: 'The MCP server was changed elsewhere; reload and try again' } }, 409),
    );
    const { ApiError, updateMcpServerPackage } = await import('./api');

    const error = await updateMcpServerPackage('abc', '2.4.3', 3).catch((err: unknown) => err);
    expect(error).toBeInstanceOf(ApiError);
    expect(error).toMatchObject({
      status: 409,
      code: 'revision_conflict',
      message: 'The MCP server was changed elsewhere; reload and try again',
    });
  });

  it('keeps the field of an invalid version', async () => {
    fetchMock.mockResolvedValue(json({ detail: { code: 'invalid', message: 'not a valid version', field: 'version' } }, 422));
    const { updateMcpServerPackage } = await import('./api');

    await expect(updateMcpServerPackage('abc', 'nope', 1)).rejects.toMatchObject({
      status: 422,
      code: 'invalid',
      field: 'version',
      message: 'not a valid version',
    });
  });
});

describe('agent server settings requests', () => {
  it('saves one agent’s own settings for a server', async () => {
    fetchMock.mockResolvedValue(json({ server_id: 'abc' }, 201));
    const { updateAgentMcpServer } = await import('./api');

    await updateAgentMcpServer('agent 1', 'abc', { tools: { mode: 'selected', names: [] } });
    expect(sent()).toEqual([
      '/v1/managed-agents/agent%201/mcp-servers/abc',
      'PUT',
      { tools: { mode: 'selected', names: [] } },
    ]);
  });

  it('creates a server with the agent’s settings in one request', async () => {
    fetchMock.mockResolvedValue(json({ server_id: 'new' }, 201));
    const { createAgentMcpServer } = await import('./api');
    const server = { transport: 'stdio' as const, name: 'Files', command: 'npx' };

    await createAgentMcpServer('a1', { server, active: true });
    expect(sent()).toEqual(['/v1/managed-agents/a1/mcp-servers', 'POST', { server, active: true }]);
  });

  it('resets one agent to the server’s default', async () => {
    fetchMock.mockResolvedValue(json({ detached: 'abc', agent_id: 'a1' }));
    const { resetAgentMcpServer } = await import('./api');

    await resetAgentMcpServer('a1', 'abc');
    expect(sent()).toEqual(['/v1/managed-agents/a1/mcp-servers/abc', 'DELETE', undefined]);
  });
});

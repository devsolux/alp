import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const fetchMock = vi.fn<typeof fetch>();

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });
}

/** A text/event-stream response with these events. */
function sse(events: [string, unknown][], tail = ''): Response {
  const text = events.map(([event, data]) => `event: ${event}\ndata: ${JSON.stringify(data)}\n\n`).join('') + tail;
  return new Response(text, { status: 200, headers: { 'Content-Type': 'text/event-stream' } });
}

const RUN = {
  id: 'run-1',
  team_id: 'team-1',
  team_revision: 2,
  lead_agent_id: 'lead',
  actor: 'api',
  trigger: 'api',
  idempotency_key: 'web-key',
  request_digest: 'd',
  task: 'Plan the launch',
  status: 'running',
  reason: '',
  result: '',
  tokens_used: 0,
  delegations: 0,
  trace_id: 't',
  started_at: 1,
  ended_at: null,
};

const PLAN = {
  action: 'create',
  team_id: 'team-1',
  expected_revision: null,
  summary: 'Create team Launch',
  spec: null,
  status: null,
  changes: ['Create team Launch'],
  warnings: [],
  scope: {},
  digest: 'x',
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
  vi.unstubAllGlobals();
  vi.doUnmock('@tauri-apps/api/core');
});

/** The one request sent, as [url, method, parsed body, headers]. */
function sent(index = 0): [string, string, unknown, Headers] {
  const [url, init] = fetchMock.mock.calls[index];
  return [
    String(url),
    init?.method ?? 'GET',
    init?.body ? JSON.parse(String(init.body)) : undefined,
    new Headers(init?.headers),
  ];
}

describe('team requests', () => {
  it('lists archived teams only when asked', async () => {
    const { fetchTeams } = await import('./api');
    fetchMock.mockImplementation(async () => json({ teams: [], limits: {} }));

    await fetchTeams();
    await fetchTeams(true);

    expect(sent(0)[0]).toBe('/v1/teams');
    expect(sent(1)[0]).toBe('/v1/teams?include_archived=true');
  });

  it('previews a new team with dry_run and creates it without', async () => {
    const { createTeam, previewCreateTeam } = await import('./api');
    const input = { name: 'Launch', lead: 'lead', members: [{ agent: 'writer', tools: ['web_search'] }] };
    fetchMock.mockResolvedValueOnce(json({ plan: PLAN })).mockResolvedValueOnce(json({ team: { id: 'team-1' }, plan: PLAN }));

    await expect(previewCreateTeam(input)).resolves.toEqual(PLAN);
    await createTeam(input);

    expect(sent(0).slice(0, 3)).toEqual(['/v1/teams', 'POST', { ...input, dry_run: true }]);
    expect(sent(1).slice(0, 3)).toEqual(['/v1/teams', 'POST', input]);
  });

  it('sends the expected revision with a change and its preview', async () => {
    const { previewTeamUpdate, updateTeam } = await import('./api');
    fetchMock.mockResolvedValueOnce(json({ plan: PLAN })).mockResolvedValueOnce(json({ team: {}, plan: PLAN }));

    await previewTeamUpdate('team/1', { name: 'New name' }, 4);
    await updateTeam('team/1', { name: 'New name' }, 4);

    expect(sent(0).slice(0, 3)).toEqual(['/v1/teams/team%2F1', 'PATCH', { name: 'New name', expected_revision: 4, dry_run: true }]);
    expect(sent(1).slice(0, 3)).toEqual(['/v1/teams/team%2F1', 'PATCH', { name: 'New name', expected_revision: 4 }]);
  });

  it('pauses, resumes and archives through the status route', async () => {
    const { previewTeamStatus, setTeamStatus } = await import('./api');
    fetchMock.mockResolvedValueOnce(json({ plan: PLAN })).mockResolvedValueOnce(json({ team: {}, plan: PLAN }));

    await previewTeamStatus('team-1', 'archived', null);
    await setTeamStatus('team-1', 'archived', 7);

    expect(sent(0).slice(0, 3)).toEqual(['/v1/teams/team-1/status', 'POST', { status: 'archived', dry_run: true }]);
    expect(sent(1).slice(0, 3)).toEqual(['/v1/teams/team-1/status', 'POST', { status: 'archived', expected_revision: 7 }]);
  });

  it('previews an import with dry_run and imports with dry_run false', async () => {
    const { importTeam, previewTeamImport } = await import('./api');
    const source = { template: 'research', mapping: { writer: 'agent-2' } };
    fetchMock.mockResolvedValueOnce(json({ preview: { ready: true }, team: null })).mockResolvedValueOnce(json({ preview: {}, team: { id: 't' } }));

    await expect(previewTeamImport(source)).resolves.toEqual({ ready: true });
    await importTeam(source);

    expect(sent(0).slice(0, 3)).toEqual(['/v1/teams/import', 'POST', { ...source, dry_run: true }]);
    expect(sent(1).slice(0, 3)).toEqual(['/v1/teams/import', 'POST', { ...source, dry_run: false }]);
  });

  it('reads tool options, templates, runs and the export text', async () => {
    const { exportTeam, fetchTeamRuns, fetchTeamTemplates, fetchTeamToolOptions } = await import('./api');
    fetchMock
      .mockResolvedValueOnce(json({ agent_id: 'a b', tools: [{ name: 'web_search', description: '', admin: false }] }))
      .mockResolvedValueOnce(json({ templates: [{ id: 'research' }] }))
      .mockResolvedValueOnce(json({ runs: [RUN] }))
      .mockResolvedValueOnce(new Response('format = "alp-team"\n', { status: 200, headers: { 'Content-Type': 'application/toml' } }));

    await expect(fetchTeamToolOptions('a b')).resolves.toEqual([{ name: 'web_search', description: '', admin: false }]);
    await expect(fetchTeamTemplates()).resolves.toEqual([{ id: 'research' }]);
    await expect(fetchTeamRuns('team-1', 5)).resolves.toEqual([RUN]);
    await expect(exportTeam('team-1')).resolves.toBe('format = "alp-team"\n');

    expect(fetchMock.mock.calls.map(([url]) => String(url))).toEqual([
      '/v1/teams/tool-options/a%20b',
      '/v1/teams/templates',
      '/v1/teams/team-1/runs?limit=5',
      '/v1/teams/team-1/export',
    ]);
  });

  it('cancels a run with a POST', async () => {
    const { cancelTeamRun } = await import('./api');
    fetchMock.mockResolvedValueOnce(json({ ok: true }));
    await cancelTeamRun('run 1');
    expect(sent().slice(0, 2)).toEqual(['/v1/teams/runs/run%201/cancel', 'POST']);
  });
});

describe('team errors', () => {
  it('reports teams turned off on the server', async () => {
    const { fetchTeams } = await import('./api');
    fetchMock.mockResolvedValueOnce(json({ detail: 'Teams are turned off ([teams] enabled = false)' }, 404));
    await expect(fetchTeams()).rejects.toMatchObject({ status: 404, code: 'teams_disabled' });
  });

  it('keeps a plain 404 for a team that doesn’t exist', async () => {
    const { fetchTeam } = await import('./api');
    fetchMock.mockResolvedValueOnce(json({ detail: { code: 'team_not_found', message: 'Team not found' } }, 404));
    await expect(fetchTeam('gone')).rejects.toMatchObject({ status: 404, code: 'team_not_found' });
  });

  it('reports agent management turned off', async () => {
    const { fetchTeams } = await import('./api');
    fetchMock.mockResolvedValueOnce(json({ detail: 'Agent manager not available' }, 503));
    await expect(fetchTeams()).rejects.toMatchObject({ status: 503, code: 'agents_unavailable' });
  });

  it('keeps a revision conflict so the review can offer to review again', async () => {
    const { updateTeam } = await import('./api');
    const { isRevisionConflict } = await import('./agent-plan');
    fetchMock.mockResolvedValueOnce(json({ detail: { code: 'revision_conflict', message: 'The team changed' } }, 409));
    const error = await updateTeam('team-1', { name: 'x' }, 1).catch((err: unknown) => err);
    expect(error).toMatchObject({ status: 409, code: 'revision_conflict' });
    expect(isRevisionConflict(error)).toBe(true);
  });

  it('reports an unreachable server', async () => {
    const { fetchTeams } = await import('./api');
    fetchMock.mockRejectedValueOnce(new TypeError('Failed to fetch'));
    await expect(fetchTeams()).rejects.toMatchObject({ code: 'unreachable' });
  });
});

describe('team runs', () => {
  it('starts a background run with the idempotency key', async () => {
    const { startTeamRun } = await import('./api');
    fetchMock.mockResolvedValueOnce(json({ run: RUN }, 202));

    await expect(startTeamRun('team-1', 'Plan the launch', 'web-key')).resolves.toEqual({ run: RUN, existing: false });

    const [url, method, body, headers] = sent();
    expect([url, method, body]).toEqual(['/v1/teams/team-1/runs', 'POST', { task: 'Plan the launch', stream: false }]);
    expect(headers.get('Idempotency-Key')).toBe('web-key');
  });

  it('reports a run the same key already started', async () => {
    const { startTeamRun } = await import('./api');
    fetchMock.mockResolvedValueOnce(json({ run: RUN, existing: true }));
    await expect(startTeamRun('team-1', 'Plan the launch', 'web-key')).resolves.toEqual({ run: RUN, existing: true });
  });

  it('refuses a key reused for a different task', async () => {
    const { startTeamRun } = await import('./api');
    fetchMock.mockResolvedValueOnce(json({ detail: { code: 'idempotency_conflict', message: 'Key reused' } }, 409));
    await expect(startTeamRun('team-1', 'Other', 'web-key')).rejects.toMatchObject({ code: 'idempotency_conflict' });
  });

  it('streams parsed events in order and returns the run', async () => {
    const { streamTeamRun } = await import('./api');
    fetchMock.mockResolvedValueOnce(
      sse([
        ['team_run', { run: RUN }],
        ['delegation_start', { delegation_id: 'd1', agent_id: 'writer', agent_name: 'Writer', depth: 1, task: 'Draft' }],
        ['ping', {}],
        ['delegation_end', { delegation_id: 'd1', agent_id: 'writer', status: 'ok', tokens: 12 }],
        ['team_run_end', { status: 'completed', tokens: 12, delegations: 1 }],
      ], 'event: delegation_start\ndata: {not json\n\n'),
    );
    const types: string[] = [];

    const start = await streamTeamRun('team-1', 'Plan the launch', { idempotencyKey: 'web-key', onEvent: (event) => types.push(event.type) });

    expect(start).toEqual({ run: RUN, existing: false });
    expect(types).toEqual(['team_run', 'delegation_start', 'delegation_end', 'team_run_end']);
    const [, , body, headers] = sent();
    expect(body).toEqual({ task: 'Plan the launch', stream: true });
    expect(headers.get('Idempotency-Key')).toBe('web-key');
  });

  it('returns the existing run, unstreamed, for a repeated key', async () => {
    const { streamTeamRun } = await import('./api');
    fetchMock.mockResolvedValueOnce(json({ run: { ...RUN, status: 'completed' }, existing: true }));
    const onEvent = vi.fn();

    const start = await streamTeamRun('team-1', 'Plan the launch', { idempotencyKey: 'web-key', onEvent });

    expect(start).toMatchObject({ existing: true, run: { status: 'completed' } });
    expect(onEvent).not.toHaveBeenCalled();
  });

  it('maps a refused start before the stream opens', async () => {
    const { streamTeamRun } = await import('./api');
    fetchMock.mockResolvedValueOnce(json({ detail: { code: 'team_not_active', message: 'Team is paused' } }, 409));
    await expect(streamTeamRun('team-1', 'x', { onEvent: () => {} })).rejects.toMatchObject({ code: 'team_not_active' });
  });

  it('rethrows when the person stopped the stream', async () => {
    const { streamTeamRun } = await import('./api');
    const controller = new AbortController();
    fetchMock.mockImplementationOnce(async (_url, init) => {
      controller.abort();
      throw init?.signal?.reason ?? new DOMException('Aborted', 'AbortError');
    });
    await expect(streamTeamRun('team-1', 'x', { signal: controller.signal, onEvent: () => {} })).rejects.not.toMatchObject({
      code: 'unreachable',
    });
  });
});

describe('saving a file on the desktop', () => {
  it('asks the desktop shell to save, passing only a name and the text', async () => {
    const invoke = vi.fn().mockResolvedValue(true);
    vi.doMock('@tauri-apps/api/core', () => ({ invoke }));
    vi.stubGlobal('window', { __TAURI_INTERNALS__: {} });
    const { saveTextFileOnDesktop } = await import('./api');

    await expect(saveTextFileOnDesktop('Launch.toml', 'format = "alp-team"')).resolves.toBe(true);
    expect(invoke).toHaveBeenCalledWith('save_text_file', { fileName: 'Launch.toml', contents: 'format = "alp-team"' });
  });

  it('resolves false when the Save dialog was cancelled and passes the shell’s error on', async () => {
    const invoke = vi.fn().mockResolvedValueOnce(false).mockRejectedValueOnce('The file name isn’t valid.');
    vi.doMock('@tauri-apps/api/core', () => ({ invoke }));
    vi.stubGlobal('window', { __TAURI_INTERNALS__: {} });
    const { saveTextFileOnDesktop } = await import('./api');

    await expect(saveTextFileOnDesktop('Launch.toml', '')).resolves.toBe(false);
    await expect(saveTextFileOnDesktop('Launch.toml', '')).rejects.toThrow('The file name isn’t valid.');
  });
});

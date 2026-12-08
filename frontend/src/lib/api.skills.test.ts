import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

// Skill packages: reads with the API key, changes with the operator
// session, and the error codes the Skills page acts on.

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

/** The one request sent, as [url, method, parsed body]. */
function sent(): [string, string, unknown] {
  expect(fetchMock).toHaveBeenCalledOnce();
  const [url, init] = fetchMock.mock.calls[0];
  return [String(url), init?.method ?? 'GET', init?.body ? JSON.parse(String(init.body)) : undefined];
}

const operatorHeader = () => new Headers(fetchMock.mock.calls[0][1]?.headers as HeadersInit).get('X-ALP-Operator');

describe('reads', () => {
  it('lists packages and reads one by its ID, keeping the slash of an imported ID', async () => {
    fetchMock.mockResolvedValue(json({ skills: [] }));
    const { fetchSkill } = await import('./api');

    await fetchSkill('imported:hermes/arxiv search');
    expect(sent()).toEqual(['/v1/skills/imported%3Ahermes/arxiv%20search', 'GET', undefined]);
  });

  it('searches the saved catalogs with the query and source in the URL', async () => {
    fetchMock.mockResolvedValue(json({ query: 'pdf', entries: [], sources: [], needs_refresh: false, truncated: false }));
    const { searchSkillCatalog } = await import('./api');

    await searchSkillCatalog('pdf & docs', 'hermes');
    expect(sent()).toEqual(['/v1/skills/catalog?query=pdf+%26+docs&source=hermes', 'GET', undefined]);
  });

  it('validates a draft without writing it', async () => {
    fetchMock.mockResolvedValue(json({ valid: true, problems: [], warnings: [] }));
    const { validateSkillDraft } = await import('./api');

    await validateSkillDraft({ name: 'notes', description: 'Take notes' });
    expect(sent()).toEqual(['/v1/skills/validate', 'POST', { draft: { name: 'notes', description: 'Take notes' } }]);
  });

  it('previews an install from the saved catalog', async () => {
    fetchMock.mockResolvedValue(json({ action: 'install' }));
    const { previewSkillInstall } = await import('./api');

    await previewSkillInstall({ source: 'hermes', name: 'arxiv', category: 'research' });
    expect(sent()).toEqual(['/v1/skills/install/preview', 'POST', { source: 'hermes', name: 'arxiv', category: 'research' }]);
  });
});

describe('changes', () => {
  it('sends the operator session with a refresh, the only download', async () => {
    await signIn();
    fetchMock.mockResolvedValue(json({ ok: true, outcomes: [] }));
    const { refreshSkillCatalog } = await import('./api');

    await refreshSkillCatalog();
    expect(sent()).toEqual(['/v1/skills/catalog/refresh', 'POST', {}]);
    expect(operatorHeader()).toBe(TOKEN);
  });

  it('installs exactly what the preview showed', async () => {
    await signIn();
    fetchMock.mockResolvedValue(json({ action: 'installed', package_id: 'imported:hermes/arxiv' }));
    const { installSkill } = await import('./api');

    await installSkill({ source: 'hermes', name: 'arxiv', expected_digest: 'sha256:abc', confirm_dangerous: true });
    expect(sent()).toEqual([
      '/v1/skills/install',
      'POST',
      { source: 'hermes', name: 'arxiv', expected_digest: 'sha256:abc', confirm_dangerous: true },
    ]);
  });

  it('creates, edits and removes a local skill', async () => {
    await signIn();
    fetchMock.mockImplementation(async () => json({ action: 'ok', package_id: 'local:notes', package: null, warnings: [] }));
    const { createLocalSkill, updateLocalSkill, removeSkill } = await import('./api');

    await createLocalSkill({ name: 'notes', description: 'Take notes', body: '# Notes' });
    await updateLocalSkill('local:notes', { expected_digest: 'sha256:1', requirements: {} as never });
    await removeSkill('local:notes');
    const calls = fetchMock.mock.calls.map(([url, init]) => [String(url), init?.method, init?.body ? JSON.parse(String(init.body)) : undefined]);
    expect(calls).toEqual([
      ['/v1/skills/local', 'POST', { name: 'notes', description: 'Take notes', body: '# Notes' }],
      ['/v1/skills/local%3Anotes', 'PUT', { expected_digest: 'sha256:1', requirements: {} }],
      ['/v1/skills/local%3Anotes', 'DELETE', undefined],
    ]);
  });

  it('names the agents that still use a skill it refuses to remove', async () => {
    await signIn();
    fetchMock.mockResolvedValue(json({
      detail: { code: 'assigned', message: 'Assigned to 1 agent', details: { agents: [{ id: 'a1', name: 'Scout' }] } },
    }, 409));
    const { removeSkill } = await import('./api');

    await expect(removeSkill('local:notes')).rejects.toMatchObject({
      status: 409,
      code: 'assigned',
      details: { agents: [{ id: 'a1', name: 'Scout' }] },
    });
  });

  it('drops a session the server refused and says the operator must sign in', async () => {
    await signIn();
    fetchMock.mockResolvedValue(json({ detail: 'This action needs an operator session. Sign in as the operator in Settings.' }, 401));
    const { removeSkill } = await import('./api');
    const { useOperatorSession } = await import('./operator-session');

    await expect(removeSkill('local:notes')).rejects.toMatchObject({ status: 401, code: 'operator_required' });
    expect(useOperatorSession.getState().session).toBeNull();
  });

  it('says when the server offers no operator sessions', async () => {
    fetchMock.mockResolvedValue(json({ detail: 'Operator sessions are not available on this server.' }, 403));
    const { refreshSkillCatalog } = await import('./api');

    await expect(refreshSkillCatalog('hermes')).rejects.toMatchObject({ status: 403, code: 'operator_unavailable' });
    expect(sent()[2]).toEqual({ source: 'hermes' });
  });

  it('keeps the code of a stale edit', async () => {
    await signIn();
    fetchMock.mockResolvedValue(json({ detail: { code: 'digest_mismatch', message: 'changed', details: {} } }, 409));
    const { updateLocalSkill } = await import('./api');

    await expect(updateLocalSkill('local:notes', { expected_digest: 'old' })).rejects.toMatchObject({ code: 'digest_mismatch' });
  });
});

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

// The operator session: the client sends `X-ALP-Operator` on every API and
// SSE request once it is signed in, keeps the token out of URLs and
// localStorage, drops a session the server no longer knows, and in the
// desktop app signs in with the launcher's credential.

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
  keys(): string[] {
    return [...this.store.keys()];
  }
}

const fetchMock = vi.fn<typeof fetch>();
let local: MemoryStorage;
let session: MemoryStorage;

const TOKEN = 'alp_op_session-token';

beforeEach(() => {
  vi.resetModules();
  fetchMock.mockReset();
  local = new MemoryStorage();
  session = new MemoryStorage();
  vi.stubGlobal('fetch', fetchMock);
  vi.stubGlobal('localStorage', local);
  vi.stubGlobal('sessionStorage', session);
});

afterEach(() => {
  vi.doUnmock('@tauri-apps/api/core');
  vi.unstubAllGlobals();
  vi.resetModules();
});

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });
}

function sse(chunks: string[]): Response {
  const encoder = new TextEncoder();
  const body = new ReadableStream<Uint8Array>({
    start(controller) {
      for (const chunk of chunks) controller.enqueue(encoder.encode(chunk));
      controller.close();
    },
  });
  return new Response(body, { headers: { 'Content-Type': 'text/event-stream' } });
}

async function signIn(server = '') {
  const { useOperatorSession } = await import('./operator-session');
  useOperatorSession.getState().setSession({
    token: TOKEN,
    server,
    operatorId: 'op-1',
    createdAt: 1,
    expiresAt: 4_000_000_000,
    controlTools: false,
  });
}

const sentHeaders = (call = 0) => new Headers(fetchMock.mock.calls[call][1]?.headers as HeadersInit);
const sentUrl = (call = 0) => String(fetchMock.mock.calls[call][0]);

describe('the operator header', () => {
  it('is sent by api.ts once signed in', async () => {
    await signIn();
    fetchMock.mockResolvedValue(json({ actions: [], count: 0 }));
    const { fetchPendingApprovals } = await import('./api');
    await fetchPendingApprovals();
    expect(sentHeaders().get('X-ALP-Operator')).toBe(TOKEN);
  });

  it('is not sent when signed out', async () => {
    fetchMock.mockResolvedValue(json({ actions: [], count: 0 }));
    const { fetchPendingApprovals, authHeaders } = await import('./api');
    await fetchPendingApprovals();
    expect(sentHeaders().has('X-ALP-Operator')).toBe(false);
    expect(authHeaders({ Accept: 'x' })).toEqual({ Accept: 'x' });
  });

  it('is sent beside the API key', async () => {
    local.setItem('alp-settings', JSON.stringify({ apiKey: 'sk-local' }));
    await signIn();
    const { authHeaders } = await import('./api');
    expect(authHeaders()).toEqual({ Authorization: 'Bearer sk-local', 'X-ALP-Operator': TOKEN });
  });

  it('is sent on the chat stream once signed in, and not otherwise', async () => {
    fetchMock.mockImplementation(async () => sse(['data: [DONE]\n\n']));
    const { streamChat } = await import('./sse');
    for await (const _ of streamChat({ model: 'm', messages: [], stream: true })) { /* drain */ }
    expect(sentHeaders(0).has('X-ALP-Operator')).toBe(false);

    await signIn();
    for await (const _ of streamChat({ model: 'm', messages: [], stream: true })) { /* drain */ }
    expect(sentHeaders(1).get('X-ALP-Operator')).toBe(TOKEN);
    expect(sentUrl(1)).not.toContain(TOKEN);
  });

  it('is sent on the research stream once signed in', async () => {
    await signIn();
    fetchMock.mockResolvedValue(sse(['data: {"type":"done"}\n\n']));
    const { streamResearch } = await import('./sse');
    for await (const _ of streamResearch('q')) { /* drain */ }
    expect(sentHeaders().get('X-ALP-Operator')).toBe(TOKEN);
  });

  it('is sent by the connectors client', async () => {
    await signIn();
    fetchMock.mockResolvedValue(json({ connectors: [] }));
    const { listConnectors } = await import('./connectors-api');
    await listConnectors();
    expect(sentHeaders().get('X-ALP-Operator')).toBe(TOKEN);
  });

  it('is not sent to a server other than the one that issued it', async () => {
    await signIn('http://127.0.0.1:8000');
    local.setItem('alp-settings', JSON.stringify({ apiUrl: 'http://127.0.0.1:9000' }));
    fetchMock.mockResolvedValue(json({ actions: [], count: 0 }));
    const { fetchPendingApprovals } = await import('./api');
    await fetchPendingApprovals();
    expect(sentHeaders().has('X-ALP-Operator')).toBe(false);
  });
});

describe('signInOperator', () => {
  it('sends the credential in the body only and keeps the session for this tab', async () => {
    fetchMock.mockResolvedValue(json({
      session: TOKEN, header: 'X-ALP-Operator', control_tools: true,
      operator_id: 'op-1', created_at: 10, expires_at: 20,
    }));
    const { signInOperator } = await import('./api');
    const result = await signInOperator('  bootstrap-credential  ');

    expect(sentUrl()).toBe('/v1/operator/session');
    expect(fetchMock.mock.calls[0][1]?.method).toBe('POST');
    expect(JSON.parse(String(fetchMock.mock.calls[0][1]?.body))).toEqual({ token: 'bootstrap-credential' });
    expect(result).toEqual({ token: TOKEN, server: '', operatorId: 'op-1', createdAt: 10, expiresAt: 20, controlTools: true });
    expect(session.getItem('alp-operator-session')).toContain(TOKEN);
    expect(local.keys()).toEqual([]);
  });

  it.each([
    [401, 'invalid'],
    [403, 'unavailable'],
    [500, 'error'],
  ] as const)('reports HTTP %i as %s without signing in', async (status, reason) => {
    fetchMock.mockResolvedValue(json({ detail: 'nope' }, status));
    const { signInOperator, OperatorSignInError } = await import('./api');
    const error = await signInOperator('wrong').catch((e: unknown) => e);
    expect(error).toBeInstanceOf(OperatorSignInError);
    expect((error as InstanceType<typeof OperatorSignInError>).reason).toBe(reason);
    expect(session.getItem('alp-operator-session')).toBeNull();
  });

  it('refuses an empty credential without asking the server', async () => {
    const { signInOperator } = await import('./api');
    await expect(signInOperator('   ')).rejects.toMatchObject({ reason: 'invalid' });
    expect(fetchMock).not.toHaveBeenCalled();
  });
});

describe('signOutOperator', () => {
  it('ends the session on the server with its header, then forgets it', async () => {
    await signIn();
    fetchMock.mockResolvedValue(json({ active: false }));
    const { signOutOperator } = await import('./api');
    const { useOperatorSession } = await import('./operator-session');
    await signOutOperator();
    expect(fetchMock.mock.calls[0][1]?.method).toBe('DELETE');
    expect(sentHeaders().get('X-ALP-Operator')).toBe(TOKEN);
    expect(useOperatorSession.getState().session).toBeNull();
    expect(session.getItem('alp-operator-session')).toBeNull();
  });

  it('forgets the session even when the server is unreachable', async () => {
    await signIn();
    fetchMock.mockRejectedValue(new TypeError('Failed to fetch'));
    const { signOutOperator } = await import('./api');
    const { useOperatorSession } = await import('./operator-session');
    await expect(signOutOperator()).rejects.toThrow();
    expect(useOperatorSession.getState().session).toBeNull();
  });
});

describe('fetchOperatorSessionStatus', () => {
  it('drops a session the server no longer knows', async () => {
    await signIn();
    fetchMock.mockResolvedValue(json({ available: true, local: true, control_tools: false, active: false }));
    const { fetchOperatorSessionStatus } = await import('./api');
    const { useOperatorSession } = await import('./operator-session');
    const status = await fetchOperatorSessionStatus();
    expect(status).toMatchObject({ available: true, local: true, active: false });
    expect(useOperatorSession.getState().session).toBeNull();
  });

  it('keeps an active session and its expiry in step with the server', async () => {
    await signIn();
    fetchMock.mockResolvedValue(json({
      available: true, local: true, control_tools: true, active: true,
      operator_id: 'op-1', created_at: 1, expires_at: 5_000_000_000,
    }));
    const { fetchOperatorSessionStatus } = await import('./api');
    const { useOperatorSession } = await import('./operator-session');
    const status = await fetchOperatorSessionStatus();
    expect(status).toEqual({
      available: true, local: true, controlTools: true, active: true,
      operatorId: 'op-1', createdAt: 1, expiresAt: 5_000_000_000,
    });
    expect(useOperatorSession.getState().session).toMatchObject({ token: TOKEN, expiresAt: 5_000_000_000, controlTools: true });
  });
});

describe('decideApproval', () => {
  it('posts the decision with the operator header', async () => {
    await signIn();
    fetchMock.mockResolvedValue(json({ status: 'approved', id: 'a 1' }));
    const { decideApproval } = await import('./api');
    await expect(decideApproval('a 1', true)).resolves.toEqual({ status: 'approved', id: 'a 1' });
    expect(sentUrl()).toBe('/v1/approvals/a%201/approve');
    expect(fetchMock.mock.calls[0][1]?.method).toBe('POST');
    expect(sentHeaders().get('X-ALP-Operator')).toBe(TOKEN);

    fetchMock.mockResolvedValue(json({ status: 'denied', id: 'a2' }));
    await decideApproval('a2', false);
    expect(sentUrl(1)).toBe('/v1/approvals/a2/deny');
  });

  it('reports a request that was already decided (409) with the status the server named', async () => {
    fetchMock.mockResolvedValue(json({ detail: 'Action is already expired' }, 409));
    const { decideApproval } = await import('./api');
    await expect(decideApproval('a1', true)).rejects.toMatchObject({
      name: 'ApprovalDecisionError', reason: 'decided', httpStatus: 409, actionStatus: 'expired',
    });
  });

  it('drops the stale session when the server asks for an operator session (401)', async () => {
    await signIn();
    fetchMock.mockResolvedValue(json({ detail: "Approving a run's action needs the operator session." }, 401));
    const { decideApproval } = await import('./api');
    const { useOperatorSession } = await import('./operator-session');
    await expect(decideApproval('a1', true)).rejects.toMatchObject({ reason: 'sign_in' });
    expect(useOperatorSession.getState().session).toBeNull();
  });

  it('keeps the session when a 401 is about the API key', async () => {
    await signIn();
    fetchMock.mockResolvedValue(json({ detail: 'Invalid API key' }, 401));
    const { decideApproval } = await import('./api');
    const { useOperatorSession } = await import('./operator-session');
    await expect(decideApproval('a1', true)).rejects.toMatchObject({ reason: 'error' });
    expect(useOperatorSession.getState().session?.token).toBe(TOKEN);
  });

  it.each([
    [403, 'Only the operator who started the run can decide it.', 'other_operator'],
    [403, 'Not allowed to decide this', 'forbidden'],
    [403, 'Operator sessions are not available on this server.', 'unavailable'],
    [404, 'Action not found', 'not_found'],
  ] as const)('reports HTTP %i "%s" as %s', async (status, detail, reason) => {
    fetchMock.mockResolvedValue(json({ detail }, status));
    const { decideApproval } = await import('./api');
    await expect(decideApproval('a1', false)).rejects.toMatchObject({ reason, httpStatus: status });
  });

  it('reports a request that never got an answer', async () => {
    fetchMock.mockRejectedValue(new TypeError('Failed to fetch'));
    const { decideApproval } = await import('./api');
    await expect(decideApproval('a1', true)).rejects.toMatchObject({ reason: 'network' });
  });
});

describe('desktop operator sign-in', () => {
  it('reads the launcher credential through the operator_bootstrap command', async () => {
    const invoke = vi.fn().mockResolvedValue('launcher-credential');
    vi.doMock('@tauri-apps/api/core', () => ({ invoke }));
    vi.stubGlobal('window', { __TAURI_INTERNALS__: {} });
    const { getDesktopOperatorBootstrap } = await import('./api');
    await expect(getDesktopOperatorBootstrap()).resolves.toBe('launcher-credential');
    expect(invoke).toHaveBeenCalledWith('operator_bootstrap');
  });

  it.each([
    ['the command fails', vi.fn().mockRejectedValue('no such command')],
    ['the app has no credential', vi.fn().mockResolvedValue(null)],
    ['the credential is blank', vi.fn().mockResolvedValue('  ')],
  ])('is null when %s', async (_label, invoke) => {
    vi.doMock('@tauri-apps/api/core', () => ({ invoke }));
    vi.stubGlobal('window', { __TAURI_INTERNALS__: {} });
    const { getDesktopOperatorBootstrap } = await import('./api');
    await expect(getDesktopOperatorBootstrap()).resolves.toBeNull();
  });

  it('is null in the browser and never calls the shell', async () => {
    const invoke = vi.fn();
    vi.doMock('@tauri-apps/api/core', () => ({ invoke }));
    vi.stubGlobal('window', {});
    const { getDesktopOperatorBootstrap } = await import('./api');
    await expect(getDesktopOperatorBootstrap()).resolves.toBeNull();
    expect(invoke).not.toHaveBeenCalled();
  });

  /** The desktop shell: its own server's URL and the launcher credential. */
  function desktopShell(apiBase: string | Error = 'http://127.0.0.1:8000') {
    const invoke = vi.fn(async (command: string) => {
      if (command === 'get_api_base') {
        if (apiBase instanceof Error) throw apiBase;
        return apiBase;
      }
      if (command === 'operator_bootstrap') return 'launcher-credential';
      throw new Error(`unexpected command ${command}`);
    });
    vi.doMock('@tauri-apps/api/core', () => ({ invoke }));
    vi.stubGlobal('window', { __TAURI_INTERNALS__: {} });
    return invoke;
  }

  /** True when any request carried the launcher credential. */
  const credentialSent = () =>
    fetchMock.mock.calls.some(([, init]) => String(init?.body ?? '').includes('launcher-credential'));

  it('signs in at startup when the desktop app has no active session', async () => {
    desktopShell();
    fetchMock
      .mockResolvedValueOnce(json({ available: true, local: true, control_tools: false, active: false }))
      .mockResolvedValueOnce(json({ session: TOKEN, control_tools: false, operator_id: 'op-1', created_at: 1, expires_at: 2 }));
    const { syncOperatorSession } = await import('./api');
    const status = await syncOperatorSession();
    expect(status).toMatchObject({ active: true, operatorId: 'op-1', expiresAt: 2 });
    expect(sentUrl(1)).toBe('http://127.0.0.1:8000/v1/operator/session');
    expect(JSON.parse(String(fetchMock.mock.calls[1][1]?.body))).toEqual({ token: 'launcher-credential' });
    expect(session.getItem('alp-operator-session')).toContain(TOKEN);
  });

  // Regression: the launcher credential went to whatever server getBase()
  // named, including an API URL from Settings. Another listener on this
  // computer (another port) or a remote host must never receive it.
  it.each([
    ['another port on this computer', 'http://127.0.0.1:9000'],
    ['another host name for this computer', 'http://localhost:8000'],
    ['a remote server', 'https://alp.example.com'],
  ])('never sends the launcher credential to %s from Settings', async (_label, apiUrl) => {
    desktopShell('http://127.0.0.1:8000');
    local.setItem('alp-settings', JSON.stringify({ apiUrl }));
    fetchMock.mockResolvedValue(json({ available: true, local: true, control_tools: false, active: false }));
    const { syncOperatorSession } = await import('./api');

    await expect(syncOperatorSession()).resolves.toMatchObject({ active: false });
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(sentUrl()).toBe(`${apiUrl}/v1/operator/session`);
    expect(credentialSent()).toBe(false);
    expect(session.getItem('alp-operator-session')).toBeNull();
  });

  it('signs in when Settings names the desktop app’s own server', async () => {
    desktopShell('http://127.0.0.1:8000');
    local.setItem('alp-settings', JSON.stringify({ apiUrl: 'http://127.0.0.1:8000/' }));
    fetchMock
      .mockResolvedValueOnce(json({ available: true, local: true, control_tools: false, active: false }))
      .mockResolvedValueOnce(json({ session: TOKEN, control_tools: false, operator_id: 'op-1', created_at: 1, expires_at: 2 }));
    const { syncOperatorSession } = await import('./api');

    await expect(syncOperatorSession()).resolves.toMatchObject({ active: true });
    expect(credentialSent()).toBe(true);
  });

  it('keeps the credential when the shell can’t name its own server', async () => {
    desktopShell(new Error('no such command'));
    fetchMock.mockResolvedValue(json({ available: true, local: true, control_tools: false, active: false }));
    const { syncOperatorSession } = await import('./api');

    await expect(syncOperatorSession()).resolves.toMatchObject({ active: false });
    expect(credentialSent()).toBe(false);
  });

  it('does not sign in again while the session is active', async () => {
    const invoke = vi.fn().mockResolvedValue('launcher-credential');
    vi.doMock('@tauri-apps/api/core', () => ({ invoke }));
    vi.stubGlobal('window', { __TAURI_INTERNALS__: {} });
    await signIn('http://127.0.0.1:8000');
    fetchMock.mockResolvedValue(json({ available: true, local: true, control_tools: false, active: true }));
    const { syncOperatorSession } = await import('./api');
    await syncOperatorSession();
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(invoke).not.toHaveBeenCalledWith('operator_bootstrap');
  });

  it('never signs in by itself in the browser', async () => {
    vi.stubGlobal('window', {});
    fetchMock.mockResolvedValue(json({ available: true, local: true, control_tools: false, active: false }));
    const { syncOperatorSession } = await import('./api');
    await expect(syncOperatorSession()).resolves.toMatchObject({ active: false });
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });
});

describe('sendAgentMessage', () => {
  it('streams tool calls, approval requests and decisions, then the answer', async () => {
    fetchMock.mockResolvedValue(sse([
      'event: tool_call_start\ndata: {"tool":"gmail_send","arguments":"{\\"to\\":\\"a@b.c\\"}"}\n\n',
      'event: approval_required\ndata: {"approval_id":"ap1","tool":"gmail_send","target":"connector:gmail/send",',
      '"effect":{"effect":"send","source":"connector","service":"gmail"},"reason":"Sends an email","description":"Run gmail_send",',
      '"preview":{"to":"a@b.c"},"expires_at":"2026-12-08T10:05:00.123456+00:00","timeout_seconds":300,"run_id":"r1","root_run_id":"r1"}\n\n',
      'event: approval_decision\ndata: {"approval_id":"ap1","tool":"gmail_send","status":"claimed","run_id":"r1"}\n\n',
      'event: tool_call_end\ndata: {"tool":"gmail_send","success":true,"latency":12.5,"result":"sent"}\n\n',
      'data: {"choices":[{"delta":{"content":"Done."}}]}\n\n',
      'data: {"choices":[{"delta":{},"finish_reason":"stop"}],"run_id":"r1"}\n\n',
      'data: [DONE]\n\n',
    ]));
    const { sendAgentMessage } = await import('./api');
    const events: unknown[] = [];
    const done = vi.fn();
    const message = await sendAgentMessage('agent-1', 'mail Bob', 'immediate', {
      onOpen: () => events.push('open'),
      onToolCallStart: (call) => events.push(['start', call]),
      onToolCallEnd: (call) => events.push(['end', call]),
      onApprovalRequired: (approval) => events.push(['approval', approval.id, approval.effect, approval.service, approval.preview]),
      onApprovalDecision: (decision) => events.push(['decision', decision]),
      onDone: done,
    });

    expect(JSON.parse(String(fetchMock.mock.calls[0][1]?.body))).toEqual({ content: 'mail Bob', mode: 'immediate', stream: true });
    expect(events).toEqual([
      'open',
      ['start', { tool: 'gmail_send', callId: undefined, arguments: '{"to":"a@b.c"}' }],
      ['approval', 'ap1', 'send', 'gmail', { to: 'a@b.c' }],
      ['decision', { approvalId: 'ap1', tool: 'gmail_send', status: 'claimed' }],
      ['end', { tool: 'gmail_send', callId: undefined, success: true, latency: 12.5, result: 'sent' }],
    ]);
    expect(done).toHaveBeenCalledWith('Done.', undefined, undefined);
    expect(message.content).toBe('Done.');
  });

  it('rejects with the server error when the run cannot start', async () => {
    fetchMock.mockResolvedValue(json({ detail: 'Agent is already running' }, 409));
    const { sendAgentMessage, ApiError } = await import('./api');
    const error = await sendAgentMessage('agent-1', 'hi', 'immediate').catch((e: unknown) => e);
    expect(error).toBeInstanceOf(ApiError);
    expect((error as InstanceType<typeof ApiError>).status).toBe(409);
  });

  it('rejects with the AbortError when stopped, so the caller can tell', async () => {
    const controller = new AbortController();
    // Like fetch: aborting errors the body of a response being read.
    fetchMock.mockImplementation(async (_url, init) => {
      const body = new ReadableStream<Uint8Array>({
        start(stream) {
          stream.enqueue(new TextEncoder().encode('event: tool_call_start\ndata: {"tool":"t"}\n\n'));
          init?.signal?.addEventListener('abort', () => stream.error(new DOMException('Aborted', 'AbortError')));
        },
      });
      return new Response(body, { headers: { 'Content-Type': 'text/event-stream' } });
    });
    const { sendAgentMessage } = await import('./api');
    const done = vi.fn();
    const run = sendAgentMessage('agent-1', 'hi', 'immediate', {
      signal: controller.signal,
      onToolCallStart: () => controller.abort(),
      onDone: done,
    });
    await expect(run).rejects.toMatchObject({ name: 'AbortError' });
    expect(fetchMock.mock.calls[0][1]?.signal).toBe(controller.signal);
    expect(done).not.toHaveBeenCalled();
  });
});

describe('isDesktopOwnServer', () => {
  it('matches only the same scheme, host and port', async () => {
    const { isDesktopOwnServer } = await import('./api');
    const own = 'http://127.0.0.1:8000';
    expect(isDesktopOwnServer('http://127.0.0.1:8000', own)).toBe(true);
    expect(isDesktopOwnServer('http://127.0.0.1:8000/v1', own)).toBe(true);
    expect(isDesktopOwnServer('http://127.0.0.1:8001', own)).toBe(false);
    expect(isDesktopOwnServer('https://127.0.0.1:8000', own)).toBe(false);
    expect(isDesktopOwnServer('http://localhost:8000', own)).toBe(false);
    expect(isDesktopOwnServer('http://127.0.0.1:8000@evil.example', own)).toBe(false);
  });

  it('is false without both servers or for other schemes', async () => {
    const { isDesktopOwnServer } = await import('./api');
    expect(isDesktopOwnServer('', 'http://127.0.0.1:8000')).toBe(false);
    expect(isDesktopOwnServer('http://127.0.0.1:8000', null)).toBe(false);
    expect(isDesktopOwnServer('not a url', 'http://127.0.0.1:8000')).toBe(false);
    expect(isDesktopOwnServer('file:///etc/passwd', 'file:///etc/passwd')).toBe(false);
  });
});

import { describe, expect, it } from 'vitest';
import { ApiError, type McpEffectiveState } from '@/lib/api';
import { translator } from '@/lib/locale';
import {
  apiErrorMessage,
  attachableServers,
  draftFromServer,
  draftToInput,
  effectiveStateCopy,
  emptyDraft,
  errorsFromApi,
  fieldDomId,
  formFieldFor,
  grantsNoTools,
  hasMaskedQuery,
  newRowKey,
  sameToolChoice,
  serverTarget,
  splitToolNames,
  testErrorMessage,
  toolChoiceOf,
  validateDraft,
  withTool,
  withToolMode,
  type McpDraft,
} from './mcp-ui';
import { attachment, configServer, httpServer, mcpPolicy, stdioServer } from './test-fixtures';

const en = translator('en');
const local = mcpPolicy();
const restricted = mcpPolicy({ mode: 'restricted', stdio_allowed: false });

function stdioDraft(overrides: Partial<McpDraft> = {}): McpDraft {
  return { ...emptyDraft(local), name: 'Files', command: 'npx', ...overrides };
}

function httpDraft(overrides: Partial<McpDraft> = {}): McpDraft {
  return { ...emptyDraft(restricted), name: 'Web', url: 'https://mcp.example.com/mcp', ...overrides };
}

describe('new server drafts', () => {
  it('start active, and with a command only where commands may run', () => {
    expect(emptyDraft(local)).toMatchObject({ transport: 'stdio', active: true });
    expect(emptyDraft(restricted)).toMatchObject({ transport: 'streamable_http', active: true });
  });

  it('load a saved server without its secrets', () => {
    const draft = draftFromServer(
      httpServer({ auth: 'bearer', has_token: true, include_tools: ['search'], exclude_tools: ['delete', 'drop'] }),
    );
    expect(draft).toMatchObject({ auth: 'bearer', tokenSaved: true, replaceToken: false, token: '' });
    expect(draft.includeTools).toBe('search');
    expect(draft.excludeTools).toBe('delete, drop');

    const stdio = draftFromServer(stdioServer({ env: [{ name: 'API_KEY', has_value: true }, { name: 'EMPTY', has_value: false }] }));
    expect(stdio.args.map((row) => row.value)).toEqual(['-y', '@modelcontextprotocol/server-filesystem', '/Users/me/notes']);
    expect(stdio.env.map((row) => [row.name, row.value, row.savedName])).toEqual([['API_KEY', '', 'API_KEY'], ['EMPTY', '', null]]);
  });
});

describe('draftToInput', () => {
  it('sends ordered arguments and keeps saved environment values it was not given', () => {
    const draft = stdioDraft({
      args: [{ key: newRowKey(), value: '--port' }, { key: newRowKey(), value: '8080' }],
      env: [
        { key: newRowKey(), name: 'API_KEY', value: '', savedName: 'API_KEY' },
        { key: newRowKey(), name: 'REGION', value: 'eu', savedName: null },
      ],
      includeTools: 'read, write\nlist',
      excludeTools: '',
    });
    expect(draftToInput(draft)).toEqual({
      transport: 'stdio',
      name: 'Files',
      command: 'npx',
      args: ['--port', '8080'],
      cwd: null,
      env: [{ name: 'API_KEY' }, { name: 'REGION', value: 'eu' }],
      include_tools: ['read', 'write', 'list'],
      exclude_tools: [],
      active: true,
    });
  });

  it('keeps or replaces a saved token, and sends none without authentication', () => {
    const saved = httpDraft({ auth: 'bearer', tokenSaved: true });
    expect(draftToInput(saved)).toMatchObject({ auth: 'bearer', token: { action: 'keep' } });
    expect(draftToInput({ ...saved, replaceToken: true, token: ' abc ' })).toMatchObject({ token: { action: 'replace', value: 'abc' } });

    const none = draftToInput({ ...saved, auth: 'none' });
    expect(none).toMatchObject({ auth: 'none' });
    expect(none).not.toHaveProperty('token');
  });

  it('splits tool filters on commas, spaces and new lines without repeats', () => {
    expect(splitToolNames(' a, b  c\n\na ,')).toEqual(['a', 'b', 'c']);
  });
});

describe('validateDraft', () => {
  const check = (draft: McpDraft, policy = local, original = null as Parameters<typeof validateDraft>[1]['original']) =>
    validateDraft(draft, { policy, original }, en);

  it('asks for a name and a command for a new server', () => {
    expect(check(emptyDraft(local))).toEqual({ name: 'Enter a name.', command: 'Enter the command to run.' });
  });

  it('points at the argument and variable rows that need attention', () => {
    const errors = check(
      stdioDraft({
        args: [{ key: newRowKey(), value: 'ok' }, { key: newRowKey(), value: '' }],
        env: [
          { key: newRowKey(), name: '1BAD', value: 'x', savedName: null },
          { key: newRowKey(), name: 'TOKEN', value: 'x', savedName: null },
          { key: newRowKey(), name: 'TOKEN', value: 'y', savedName: null },
          { key: newRowKey(), name: 'RENAMED', value: '', savedName: 'OLD' },
        ],
        cwd: 'relative/dir',
      }),
    );
    expect(Object.keys(errors).sort()).toEqual(['args[1]', 'cwd', 'env[0].name', 'env[2].name', 'env[3].value']);
    expect(errors['env[3].value']).toBe('Enter a value. The saved value belongs to OLD.');
  });

  it('refuses a command where this ALP server can’t start one', () => {
    expect(check(stdioDraft(), restricted).transport).toBe('This ALP server can’t start commands. Connect by URL instead.');
  });

  it('checks the URL, and requires https on a network-reachable server', () => {
    expect(check(httpDraft({ url: 'mcp.example.com' }), restricted).url).toMatch(/starts with https:\/\//);
    expect(check(httpDraft({ url: 'http://mcp.example.com/mcp' }), restricted).url).toMatch(/Use an https:\/\/ URL/);
    expect(check(httpDraft({ url: 'http://localhost:3000/mcp' }), local)).toEqual({});
    expect(check(httpDraft({ url: 'https://user:pw@mcp.example.com' }), local).url).toMatch(/user name and password/);
  });

  it('lets a masked query go back unchanged: the server keeps the saved values', () => {
    const original = httpServer({ url: 'https://mcp.example.com/mcp?key=***' });
    const draft = draftFromServer(original);
    expect(hasMaskedQuery(original.url!)).toBe(true);
    expect(hasMaskedQuery('https://mcp.example.com/mcp?key=real')).toBe(false);
    expect(check(draft, local, original)).toEqual({});
    expect(check({ ...draft, url: 'https://mcp.example.com/v2?key=***' }, local, original)).toEqual({});
  });

  it('asks for a token unless one is saved and kept', () => {
    expect(check(httpDraft({ auth: 'bearer' }), local).token).toBe('Enter the token.');
    expect(check(httpDraft({ auth: 'bearer', tokenSaved: true }), local)).toEqual({});
    expect(check(httpDraft({ auth: 'bearer', tokenSaved: true, replaceToken: true }), local).token).toBe('Enter the token.');
  });
});

describe('server errors on the form', () => {
  const draft = stdioDraft({
    args: [{ key: newRowKey(), value: 'a' }, { key: newRowKey(), value: 'b' }],
    env: [{ key: newRowKey(), name: 'API_KEY', value: '', savedName: null }],
  });

  it('maps every server field path to an input', () => {
    expect(formFieldFor('args[1]', draft)).toBe('args[1]');
    expect(formFieldFor('env.API_KEY', draft)).toBe('env[0].value');
    expect(formFieldFor('env.OTHER', draft)).toBe('env');
    expect(formFieldFor('env[0]', draft)).toBe('env[0].name');
    expect(formFieldFor('token.value', draft)).toBe('token');
    expect(formFieldFor('include_tools[3]', draft)).toBe('include_tools');
    expect(formFieldFor('expected_revision', draft)).toBeNull();
    expect(fieldDomId('f', 'env[0].value')).toBe('f-env-0-value');
    expect(fieldDomId('f', 'include_tools')).toBe('f-include-tools');
  });

  it('puts a structured field error under its input', () => {
    const error = new ApiError('has no saved value; enter one', { status: 422, code: 'invalid', field: 'env.API_KEY', fields: { 'env.API_KEY': 'has no saved value; enter one' } });
    expect(errorsFromApi(error, draft, en)).toEqual({ fields: { 'env[0].value': 'Has no saved value; enter one.' }, form: null });
  });

  it('puts FastAPI’s list-shaped errors under their inputs', () => {
    const error = new ApiError('…', { status: 422, code: 'invalid', fields: { 'args[1]': 'Input should be a valid string', name: 'String should have at most 64 characters' } });
    expect(errorsFromApi(error, draft, en).fields).toEqual({
      'args[1]': 'Input should be a valid string.',
      name: 'String should have at most 64 characters.',
    });
  });

  it('places field-less codes on the input they concern', () => {
    expect(errorsFromApi(new ApiError('taken', { status: 409, code: 'name_taken' }), draft, en).fields).toEqual({
      name: 'Another server already uses this name.',
    });
    expect(errorsFromApi(new ApiError('https', { status: 403, code: 'https_required' }), draft, en).fields).toHaveProperty('url');
  });

  it('explains everything else for the whole form', () => {
    const conflict = errorsFromApi(new ApiError('stale', { status: 409, code: 'revision_conflict' }), draft, en);
    expect(conflict).toEqual({ fields: {}, form: 'This server was changed elsewhere. Review the latest version, then try again.' });
    expect(apiErrorMessage(new ApiError('x', { code: 'unreachable' }), en)).toMatch(/Couldn’t reach the ALP server/);
    expect(errorsFromApi(new ApiError('expected_revision: bad', { code: 'invalid', fields: { expected_revision: 'bad' } }), draft, en).form)
      .toBe('The server rejected these settings: expected_revision: bad');
  });
});

describe('copy', () => {
  it('has a label and an explanation for every effective state', () => {
    const states: McpEffectiveState[] = [
      'active', 'unchecked', 'attachment_inactive', 'server_inactive', 'blocked',
      'unavailable', 'no_tools', 'unsupported', 'opted_out', 'management_off',
    ];
    const labels = states.map((state) => effectiveStateCopy(attachment({ effective_state: state }), en));
    for (const copy of labels) {
      expect(copy.label).not.toBe('');
      expect(copy.description).not.toBe('');
    }
    expect(new Set(labels.map((copy) => copy.label)).size).toBe(states.length);
  });

  it('says why an agent gets no tools', () => {
    const none = attachment({ effective_state: 'no_tools', tools_mode: 'selected', selected_tools: [] });
    expect(effectiveStateCopy(none, en).description).toBe('No tools are selected for this agent.');
    const filtered = attachment({ effective_state: 'no_tools' });
    expect(effectiveStateCopy(filtered, en).description).toBe('The server’s tool filters leave no tools for this agent.');
  });

  it('explains that OAuth sign-in isn’t supported, only bearer tokens', () => {
    expect(testErrorMessage('oauth_required', en)).toMatch(/OAuth.*doesn’t support.*bearer token only/);
    expect(testErrorMessage('made_up_code', en)).toBe('Couldn’t connect to the server.');
  });

  it('shows what a server runs, hiding config-file arguments', () => {
    expect(serverTarget(stdioServer({ args: ['-y', 'two words', ''] }), en)).toBe('npx -y "two words" ""');
    expect(serverTarget(configServer(), en)).toBe('calendar-mcp (2 hidden arguments)');
    expect(serverTarget(httpServer(), en)).toBe('https://mcp.example.com/mcp');
  });
});

describe('agent tool choice', () => {
  it('offers only managed servers the agent doesn’t use yet', () => {
    const servers = [stdioServer({ id: 'b', name: 'Beta' }), configServer(), stdioServer({ id: 'a', name: 'Alpha' }), httpServer({ id: 'files' })];
    expect(attachableServers(servers, [{ server_id: 'files' }]).map((server) => server.id)).toEqual(['a', 'b']);
  });

  it('starts “Selected tools” from the tools the agent gets now', () => {
    const current = attachment();
    const all = toolChoiceOf(current);
    expect(all).toEqual({ mode: 'all', names: [] });

    const selected = withToolMode(all, 'selected', current);
    expect(selected).toEqual({ mode: 'selected', names: ['read_file', 'write_file'] });
    expect(grantsNoTools(selected)).toBe(false);

    const none = withTool(withTool(selected, 'read_file', false), 'write_file', false);
    expect(none).toEqual({ mode: 'selected', names: [] });
    expect(grantsNoTools(none)).toBe(true);
    expect(grantsNoTools(all)).toBe(false);
  });

  it('compares choices without regard to order', () => {
    expect(sameToolChoice({ mode: 'selected', names: ['a', 'b'] }, { mode: 'selected', names: ['b', 'a'] })).toBe(true);
    expect(sameToolChoice({ mode: 'selected', names: [] }, { mode: 'all', names: [] })).toBe(false);
  });
});

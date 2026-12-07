/**
 * Pure helpers for the MCP server UI on the MCP Server page and the agent's
 * MCP Server tab: the edit form's draft, validation, server error mapping and
 * the copy for health, effective states and test failures.
 */
import { ApiError } from '@/lib/api';
import type {
  McpAttachment,
  McpAuth,
  McpEffectiveState,
  McpHealthState,
  McpPolicy,
  McpServer,
  McpServerInput,
  McpToolGrant,
  McpTransport,
} from '@/lib/api';
import type { Translate } from '@/lib/locale';

/** The server's input limits (src/alp/mcp/specs.py). */
export const MCP_LIMITS = {
  name: 64,
  command: 1024,
  args: 64,
  arg: 4096,
  url: 2048,
  token: 8192,
  env: 64,
} as const;

const ENV_NAME = /^[A-Za-z_][A-Za-z0-9_]{0,127}$/;

// ---------------------------------------------------------------------------
// The form draft
// ---------------------------------------------------------------------------

export interface ArgRow {
  key: string;
  value: string;
}

export interface EnvRow {
  key: string;
  name: string;
  /** Write-only. Empty keeps the saved value of `savedName`. */
  value: string;
  /** The name the server holds a value for, or null for a new variable. */
  savedName: string | null;
}

export interface McpDraft {
  transport: McpTransport;
  name: string;
  command: string;
  args: ArgRow[];
  cwd: string;
  env: EnvRow[];
  url: string;
  auth: McpAuth;
  /** The server holds a bearer token. */
  tokenSaved: boolean;
  /** Replace the saved token with `token`. */
  replaceToken: boolean;
  token: string;
  includeTools: string;
  excludeTools: string;
  active: boolean;
}

let rowCount = 0;

/** A stable React key for a new argument or variable row. */
export function newRowKey(): string {
  rowCount += 1;
  return `row-${rowCount}`;
}

/** A new server: active, and a command when this ALP server may start one. */
export function emptyDraft(policy: Pick<McpPolicy, 'stdio_allowed'> | null): McpDraft {
  return {
    transport: policy && !policy.stdio_allowed ? 'streamable_http' : 'stdio',
    name: '',
    command: '',
    args: [],
    cwd: '',
    env: [],
    url: '',
    auth: 'none',
    tokenSaved: false,
    replaceToken: false,
    token: '',
    includeTools: '',
    excludeTools: '',
    active: true,
  };
}

export function draftFromServer(server: McpServer): McpDraft {
  return {
    transport: server.transport,
    name: server.name,
    command: server.command ?? '',
    args: (server.args ?? []).map((value) => ({ key: newRowKey(), value })),
    cwd: server.cwd ?? '',
    env: (server.env ?? []).map((variable) => ({
      key: newRowKey(),
      name: variable.name,
      value: '',
      savedName: variable.has_value ? variable.name : null,
    })),
    url: server.url ?? '',
    auth: server.auth ?? 'none',
    tokenSaved: !!server.has_token,
    replaceToken: false,
    token: '',
    includeTools: server.include_tools.join(', '),
    excludeTools: server.exclude_tools.join(', '),
    active: server.active,
  };
}

/** Tool names from a filter field: commas, spaces or new lines separate them. */
export function splitToolNames(text: string): string[] {
  return [...new Set(text.split(/[\s,]+/).filter(Boolean))];
}

/**
 * True when the URL came back with masked query values (`?key=***`). The
 * server keeps the saved value of every parameter still sent as `***`.
 */
export function hasMaskedQuery(url: string): boolean {
  return /[?&][^=&#]*=\*\*\*(?=&|#|$)/.test(url);
}

/** Whether an environment row keeps its saved value. */
export function keepsSavedValue(row: EnvRow): boolean {
  return row.value === '' && row.savedName !== null && row.savedName === row.name.trim();
}

/** Whether the token field must be filled in. */
export function needsToken(draft: McpDraft): boolean {
  return draft.auth === 'bearer' && (!draft.tokenSaved || draft.replaceToken);
}

/** The request body for a draft. Saved secrets are kept unless replaced. */
export function draftToInput(draft: McpDraft): McpServerInput {
  const filters = {
    include_tools: splitToolNames(draft.includeTools),
    exclude_tools: splitToolNames(draft.excludeTools),
    active: draft.active,
  };
  if (draft.transport === 'stdio') {
    return {
      transport: 'stdio',
      name: draft.name.trim(),
      command: draft.command.trim(),
      args: draft.args.map((row) => row.value),
      cwd: draft.cwd.trim() || null,
      env: draft.env.map((row) => (keepsSavedValue(row) ? { name: row.name.trim() } : { name: row.name.trim(), value: row.value })),
      ...filters,
    };
  }
  return {
    transport: 'streamable_http',
    name: draft.name.trim(),
    url: draft.url.trim(),
    auth: draft.auth,
    ...(draft.auth === 'bearer'
      ? { token: needsToken(draft) ? { action: 'replace' as const, value: draft.token.trim() } : { action: 'keep' as const } }
      : {}),
    ...filters,
  };
}

// ---------------------------------------------------------------------------
// Validation and field errors
// ---------------------------------------------------------------------------

/**
 * Errors by form field: `name`, `transport`, `command`, `cwd`, `url`, `auth`,
 * `token`, `args`, `args[0]`, `env`, `env[0].name`, `env[0].value`,
 * `include_tools`, `exclude_tools`.
 */
export type FieldErrors = Record<string, string>;

/** Field keys in the order the form shows them, for focusing the first error. */
export function fieldOrder(draft: McpDraft): string[] {
  return [
    'name',
    'transport',
    'command',
    'args',
    ...draft.args.map((_, index) => `args[${index}]`),
    'cwd',
    'env',
    ...draft.env.flatMap((_, index) => [`env[${index}].name`, `env[${index}].value`]),
    'url',
    'auth',
    'token',
    'include_tools',
    'exclude_tools',
  ];
}

/** The id of the element a field's error belongs to. */
export function fieldDomId(prefix: string, key: string): string {
  return `${prefix}-${key.replace(/\[(\d+)\]/g, '-$1').replace(/[._]/g, '-')}`;
}

function isAbsolutePath(path: string): boolean {
  return /^(\/|~|[A-Za-z]:[\\/]|\\\\)/.test(path);
}

/** Checks a draft before it is sent. The server checks it again. */
export function validateDraft(
  draft: McpDraft,
  { policy, original }: { policy: McpPolicy | null; original: McpServer | null },
  t: Translate,
): FieldErrors {
  const errors: FieldErrors = {};
  const tooLong = (limit: number) => t('Use at most {1} characters.', { 1: limit });

  const name = draft.name.trim();
  if (!name) errors.name = t('Enter a name.');
  else if (name.length > MCP_LIMITS.name) errors.name = tooLong(MCP_LIMITS.name);

  if (draft.transport === 'stdio') {
    if (policy && !policy.stdio_allowed) {
      errors.transport = t('This ALP server can’t start commands. Connect by URL instead.');
    }
    const command = draft.command.trim();
    if (!command) errors.command = t('Enter the command to run.');
    else if (command.length > MCP_LIMITS.command) errors.command = tooLong(MCP_LIMITS.command);
    else if (/[\r\n]/.test(command)) errors.command = t('Put the command on one line and each argument in its own row.');

    if (draft.args.length > MCP_LIMITS.args) errors.args = t('Use at most {1} arguments.', { 1: MCP_LIMITS.args });
    draft.args.forEach((row, index) => {
      if (row.value === '') errors[`args[${index}]`] = t('Enter a value or remove this argument.');
      else if (row.value.length > MCP_LIMITS.arg) errors[`args[${index}]`] = tooLong(MCP_LIMITS.arg);
    });

    const cwd = draft.cwd.trim();
    if (cwd && !isAbsolutePath(cwd)) errors.cwd = t('Enter a full path.');

    if (draft.env.length > MCP_LIMITS.env) errors.env = t('Use at most {1} variables.', { 1: MCP_LIMITS.env });
    const seen = new Set<string>();
    draft.env.forEach((row, index) => {
      const variable = row.name.trim();
      if (!variable) errors[`env[${index}].name`] = t('Enter a name or remove this variable.');
      else if (!ENV_NAME.test(variable)) {
        errors[`env[${index}].name`] = t('Use letters, digits and underscores, and don’t start with a digit.');
      } else if (seen.has(variable)) errors[`env[${index}].name`] = t('This variable is already listed.');
      seen.add(variable);
      if (row.value === '' && row.savedName !== null && row.savedName !== variable && variable) {
        errors[`env[${index}].value`] = t('Enter a value. The saved value belongs to {1}.', { 1: row.savedName });
      }
    });
  } else {
    const url = draft.url.trim();
    let parsed: URL | null = null;
    try {
      parsed = new URL(url);
    } catch {
      parsed = null;
    }
    if (!url) errors.url = t('Enter the server’s URL.');
    else if (url.length > MCP_LIMITS.url) errors.url = tooLong(MCP_LIMITS.url);
    else if (!parsed || !['http:', 'https:'].includes(parsed.protocol) || !parsed.hostname) {
      errors.url = t('Enter a full URL that starts with https:// or http://.');
    } else if (parsed.username || parsed.password) {
      errors.url = t('Remove the user name and password from the URL. Use a bearer token instead.');
    } else if (parsed.hash) errors.url = t('Remove the # part from the URL.');
    else if (policy?.mode === 'restricted' && parsed.protocol !== 'https:') {
      errors.url = t('Use an https:// URL. This ALP server is reachable from the network.');
    }

    if (needsToken(draft)) {
      const token = draft.token.trim();
      if (!token) errors.token = t('Enter the token.');
      else if (token.length > MCP_LIMITS.token) errors.token = tooLong(MCP_LIMITS.token);
    }
  }
  return errors;
}

/** "must not be empty" → "Must not be empty." */
function asSentence(text: string): string {
  const trimmed = text.trim();
  if (!trimmed) return trimmed;
  const capital = trimmed[0].toUpperCase() + trimmed.slice(1);
  return /[.!?…]$/.test(capital) ? capital : `${capital}.`;
}

/** The form field a server-side error path belongs to, or null for the whole form. */
export function formFieldFor(path: string, draft: McpDraft): string | null {
  if (['name', 'transport', 'command', 'cwd', 'url', 'auth', 'args', 'env'].includes(path)) return path;
  if (path === 'token' || path.startsWith('token.')) return 'token';
  const arg = /^args\[(\d+)\]/.exec(path);
  if (arg) return `args[${arg[1]}]`;
  const row = /^env\[(\d+)\](?:\.(name|value))?/.exec(path);
  if (row) return `env[${row[1]}].${row[2] ?? 'name'}`;
  if (path.startsWith('env.')) {
    const variable = path.slice(4);
    const index = draft.env.findIndex((item) => item.name.trim() === variable);
    return index >= 0 ? `env[${index}].value` : 'env';
  }
  if (/^include_tools(\[|$)/.test(path)) return 'include_tools';
  if (/^exclude_tools(\[|$)/.test(path)) return 'exclude_tools';
  return null;
}

/** Codes the server sends without a field that still belong to one input. */
const CODE_FIELDS: Record<string, string> = {
  name_taken: 'name',
  stdio_unavailable: 'transport',
  https_required: 'url',
  destination_not_allowed: 'url',
};

/** A translated sentence for an API error code, or the server's own text. */
export function apiErrorMessage(err: unknown, t: Translate): string {
  if (!(err instanceof ApiError)) {
    return err instanceof Error && err.message ? err.message : t('Something went wrong. Try again.');
  }
  switch (err.code) {
    case 'unreachable':
      return t('Couldn’t reach the ALP server. Check that it’s running, then try again.');
    case 'management_disabled':
      return t('MCP server management is turned off on this ALP server.');
    case 'stdio_unavailable':
      return t('This ALP server can’t start commands. Connect by URL instead.');
    case 'https_required':
      return t('Use an https:// URL. This ALP server is reachable from the network.');
    case 'destination_not_allowed':
      return t('This ALP server doesn’t allow connections to that host.');
    case 'server_not_found':
      return t('This MCP server no longer exists.');
    case 'agent_not_found':
      return t('This agent no longer exists.');
    case 'attachment_not_found':
      return t('This server isn’t attached to the agent anymore.');
    case 'name_taken':
      return t('Another server already uses this name.');
    case 'revision_conflict':
      return t('This server was changed elsewhere. Review the latest version, then try again.');
    case 'read_only':
      return t('This server comes from config.toml. Change it there.');
    case 'server_inactive':
      return t('The server is inactive. Activate it first.');
    case 'agent_archived':
      return t('This agent is archived, so it can’t use MCP servers.');
    case 'agent_manager_disabled':
      return t('The agent manager is turned off, so servers can’t be managed here.');
    case 'shutting_down':
      return t('The ALP server is shutting down. Try again after it restarts.');
    case 'secrets_unavailable':
      return t('This ALP server can’t store secrets for MCP servers.');
    default:
      return err.message || t('Something went wrong. Try again.');
  }
}

/**
 * Maps a failed save or test onto the form: each field the server named
 * gets its reason, anything else becomes one message for the whole form.
 */
export function errorsFromApi(err: unknown, draft: McpDraft, t: Translate): { fields: FieldErrors; form: string | null } {
  const fields: FieldErrors = {};
  if (err instanceof ApiError) {
    const unmatched: string[] = [];
    for (const [path, message] of Object.entries(err.fields)) {
      const key = formFieldFor(path, draft);
      if (key && !fields[key]) fields[key] = asSentence(message);
      else if (!key) unmatched.push(`${path}: ${message}`);
    }
    if (!Object.keys(fields).length && CODE_FIELDS[err.code]) {
      fields[CODE_FIELDS[err.code]] = apiErrorMessage(err, t);
    }
    if (Object.keys(fields).length) {
      return {
        fields,
        form: unmatched.length ? t('The server rejected these settings: {1}', { 1: unmatched.join('; ') }) : null,
      };
    }
    if (err.code === 'invalid') {
      return { fields, form: t('The server rejected these settings: {1}', { 1: err.message }) };
    }
  }
  return { fields, form: apiErrorMessage(err, t) };
}

// ---------------------------------------------------------------------------
// Copy and tones
// ---------------------------------------------------------------------------

export type Tone = 'positive' | 'danger' | 'caution' | 'neutral' | 'live';

export function transportLabel(transport: McpTransport, t: Translate): string {
  return transport === 'stdio' ? t('Command (stdio)') : t('Streamable HTTP');
}

/** What a server connects to, for one line in a list. */
export function serverTarget(server: McpServer, t: Translate): string {
  if (server.transport !== 'stdio') return server.url ?? '';
  const command = server.command ?? '';
  if (server.args === null || server.args === undefined) {
    const hidden = server.arg_count ?? 0;
    return hidden > 0 ? `${command} ${t.plural(hidden, '({1} hidden argument)', '({1} hidden arguments)')}` : command;
  }
  const quoted = server.args.map((arg) => (arg === '' || /\s|"/.test(arg) ? JSON.stringify(arg) : arg));
  return [command, ...quoted].join(' ');
}

export function healthCopy(state: McpHealthState, t: Translate): { label: string; tone: Tone } {
  switch (state) {
    case 'connected':
      return { label: t('Connected'), tone: 'positive' };
    case 'connecting':
      return { label: t('Connecting…'), tone: 'live' };
    case 'error':
      return { label: t('Can’t connect'), tone: 'danger' };
    case 'inactive':
      return { label: t('Not connected'), tone: 'neutral' };
    default:
      return { label: t('Not checked yet'), tone: 'neutral' };
  }
}

/** A friendly sentence for a connection test's error code. Show the server's text with it. */
export function testErrorMessage(code: string | null, t: Translate): string {
  switch (code) {
    case 'connect_failed':
      return t('Couldn’t reach the server. Check the address or command, and that the server is running.');
    case 'timeout':
      return t('The server didn’t answer in time.');
    case 'http_status':
      return t('The server answered with an HTTP error.');
    case 'redirect':
      return t('The server redirected the request. Enter the address it redirects to.');
    case 'auth_required':
      return t('The server needs a bearer token.');
    case 'oauth_required':
      return t('The server asks for an OAuth sign-in, which ALP doesn’t support. ALP connects with a bearer token only.');
    case 'auth_rejected':
      return t('The server rejected the token. Check it, then try again.');
    case 'forbidden':
      return t('The server refused access with this token.');
    case 'session_expired':
      return t('The server ended the session. Try again.');
    case 'process_exited':
      return t('The command exited before it connected. Check its arguments and environment variables.');
    case 'spawn_failed':
      return t('The command couldn’t start. Check that it’s installed and spelled correctly.');
    case 'response_too_large':
      return t('The server’s response was too large.');
    case 'protocol':
      return t('The server didn’t respond like an MCP server.');
    case 'unsupported_protocol':
      return t('The server uses an MCP version that ALP doesn’t support.');
    case 'server_error':
      return t('The server returned an error.');
    case 'management_disabled':
      return t('MCP server management is turned off on this ALP server.');
    case 'stdio_unavailable':
      return t('This ALP server can’t start commands. Connect by URL instead.');
    case 'https_required':
      return t('Use an https:// URL. This ALP server is reachable from the network.');
    case 'destination_not_allowed':
      return t('This ALP server doesn’t allow connections to that host.');
    default:
      return t('Couldn’t connect to the server.');
  }
}

/** The badge, explanation and tone for an attachment's effective state. */
export function effectiveStateCopy(
  attachment: Pick<McpAttachment, 'effective_state' | 'tools_mode' | 'selected_tools'>,
  t: Translate,
): { label: string; description: string; tone: Tone } {
  const state: McpEffectiveState = attachment.effective_state;
  switch (state) {
    case 'active':
      return { label: t('Active'), description: t('The agent can use this server’s tools.'), tone: 'positive' };
    case 'unchecked':
      return {
        label: t('Not checked yet'),
        description: t('The agent connects when it first needs these tools.'),
        tone: 'neutral',
      };
    case 'attachment_inactive':
      return {
        label: t('Off for this agent'),
        description: t('Turn it on to let this agent use the server’s tools.'),
        tone: 'neutral',
      };
    case 'server_inactive':
      return {
        label: t('Server inactive'),
        description: t('The server is off for all agents. Activate it on the MCP Server page.'),
        tone: 'neutral',
      };
    case 'blocked':
      return {
        label: t('Blocked'),
        description: t('This ALP server’s policy doesn’t allow this server.'),
        tone: 'danger',
      };
    case 'unavailable':
      return { label: t('Can’t connect'), description: t('The server isn’t reachable right now.'), tone: 'danger' };
    case 'no_tools':
      return {
        label: t('No tools'),
        description:
          attachment.tools_mode === 'selected' && (attachment.selected_tools ?? []).length === 0
            ? t('No tools are selected for this agent.')
            : t('The server’s tool filters leave no tools for this agent.'),
        tone: 'caution',
      };
    case 'unsupported':
      return {
        label: t('No effect'),
        description: t('This agent type doesn’t use tools, so MCP servers have no effect.'),
        tone: 'caution',
      };
    case 'opted_out':
      return {
        label: t('Off in agent config'),
        description: t('The agent’s config sets mcp_tools = false, so it uses no MCP tools.'),
        tone: 'caution',
      };
    case 'management_off':
      return {
        label: t('Management off'),
        description: t('MCP server management is turned off on this ALP server.'),
        tone: 'caution',
      };
    default:
      return { label: t('Unknown'), description: '', tone: 'neutral' };
  }
}

/** States whose server-side reason adds detail worth showing. */
export function showsReason(state: McpEffectiveState): boolean {
  return state === 'blocked' || state === 'unavailable';
}

/** The policy explanation above the list, or null when everything is allowed. */
export function policyNotice(
  policy: McpPolicy | null,
  t: Translate,
): { title: string; body: string; hosts: string | null } | null {
  if (!policy) return null;
  if (!policy.management_enabled) {
    return {
      title: t('Server management is off'),
      body: t('You can’t add or change servers here. Servers from config.toml still work. To turn management on, change management under [tools.mcp] in config.toml, then restart ALP.'),
      hosts: null,
    };
  }
  if (!policy.stdio_allowed) {
    return {
      title: t('Commands are off'),
      body: `${t('This ALP server is reachable from the network, so it can’t start commands.')} ${t('Add servers by their https:// URL.')}`,
      hosts: policy.allowed_hosts.length ? policy.allowed_hosts.join(', ') : null,
    };
  }
  return null;
}

// ---------------------------------------------------------------------------
// Agent attachments
// ---------------------------------------------------------------------------

/** Managed servers the agent doesn't use yet, by name. Config servers can't be attached. */
export function attachableServers(servers: McpServer[], attachments: Pick<McpAttachment, 'server_id'>[]): McpServer[] {
  const attached = new Set(attachments.map((item) => item.server_id));
  return servers
    .filter((server) => server.source === 'managed' && !attached.has(server.id))
    .sort((a, b) => a.name.localeCompare(b.name));
}

/** The tool choice an attachment saved. */
export function toolChoiceOf(attachment: Pick<McpAttachment, 'tools_mode' | 'selected_tools'>): McpToolGrant {
  return { mode: attachment.tools_mode, names: attachment.tools_mode === 'selected' ? [...(attachment.selected_tools ?? [])] : [] };
}

/** "Selected tools" with nothing checked: the agent gets no tool from the server. */
export function grantsNoTools(choice: McpToolGrant): boolean {
  return choice.mode === 'selected' && choice.names.length === 0;
}

export function sameToolChoice(a: McpToolGrant, b: McpToolGrant): boolean {
  if (a.mode !== b.mode) return false;
  if (a.mode === 'all') return true;
  const left = [...a.names].sort();
  const right = [...b.names].sort();
  return left.length === right.length && left.every((name, index) => name === right[index]);
}

/**
 * Switches the mode. Moving to "Selected tools" starts from the tools the
 * agent gets now, so nothing is lost until the person unticks it.
 */
export function withToolMode(
  choice: McpToolGrant,
  mode: McpToolGrant['mode'],
  attachment: Pick<McpAttachment, 'tools'>,
): McpToolGrant {
  if (mode === choice.mode) return choice;
  if (mode === 'all') return { mode: 'all', names: [] };
  const granted = (attachment.tools ?? []).filter((tool) => tool.permitted_by_server && tool.available).map((tool) => tool.name);
  return { mode: 'selected', names: granted };
}

export function withTool(choice: McpToolGrant, name: string, on: boolean): McpToolGrant {
  const names = choice.names.filter((item) => item !== name);
  return { mode: 'selected', names: on ? [...names, name] : names };
}

/** "Scout, Writer and Mail" in the interface language. */
export function listNames(names: string[], locale: string): string {
  return new Intl.ListFormat(locale, { type: 'conjunction', style: 'long' }).format(names);
}

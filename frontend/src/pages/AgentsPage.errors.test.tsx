import { renderToStaticMarkup } from 'react-dom/server';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const mocks = vi.hoisted(() => ({
  toast: { error: vi.fn(), success: vi.fn() },
  updateManagedAgent: vi.fn(),
  previewManagedAgentUpdate: vi.fn(),
  archiveManagedAgent: vi.fn(),
  previewArchiveManagedAgent: vi.fn(),
  bindAgentChannel: vi.fn(),
  unbindAgentChannel: vi.fn(),
  triggerLearning: vi.fn(),
  connectSource: vi.fn(),
  startServerOAuth: vi.fn(),
}));

vi.mock('sonner', () => ({ toast: mocks.toast }));
vi.mock('@/lib/store', () => ({ useAppStore: vi.fn() }));
vi.mock('@/lib/api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/api')>()),
  updateManagedAgent: mocks.updateManagedAgent,
  previewManagedAgentUpdate: mocks.previewManagedAgentUpdate,
  archiveManagedAgent: mocks.archiveManagedAgent,
  previewArchiveManagedAgent: mocks.previewArchiveManagedAgent,
  bindAgentChannel: mocks.bindAgentChannel,
  unbindAgentChannel: mocks.unbindAgentChannel,
  triggerLearning: mocks.triggerLearning,
}));
vi.mock('@/lib/connectors-api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/connectors-api')>()),
  connectSource: mocks.connectSource,
  startServerOAuth: mocks.startServerOAuth,
}));

import {
  SignInStatus,
  ToolsPicker,
  agentSettingsChange,
  archiveAgentChange,
  connectAgentConnector,
  connectedConnectorSummary,
  connectorToolsEnabled,
  connectMessagingChannel,
  reconnectSendBlue,
  removeMessagingChannel,
  reportFailure,
  runAgentLearning,
} from './AgentsPage';
import { configPatch } from '@/lib/agent-plan';
import { ApiError, type AgentPlan, type ChannelBinding, type ManagedAgent } from '@/lib/api';
import { translator, type Translate, type TranslationValues } from '@/lib/locale';

const en = translator('en');

/** An English translator that brackets everything it returns, to show what went through t(). */
const bracketing: Translate = Object.assign(
  (english: string, values?: TranslationValues) => `[${en(english, values)}]`,
  { plural: (count: number, one: string, other: string) => `[${en.plural(count, one, other)}]` },
);

const agent: ManagedAgent = {
  id: 'a1',
  name: 'Scout',
  agent_type: 'monitor',
  config: { model: 'qwen3.5:9b', instruction: 'Old' },
  status: 'idle',
  summary_memory: '',
  created_at: 0,
  updated_at: 0,
  revision: 7,
};

/** A plan the server prepared against revision 7. */
const plan: AgentPlan = {
  action: 'update',
  agent_id: 'a1',
  expected_revision: 7,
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

const sendblue: ChannelBinding = {
  id: 'b1',
  agent_id: 'a1',
  channel_type: 'sendblue',
  config: { api_key_id: 'k', api_secret_key: 's', from_number: '+15550100' },
  session_id: '',
  routing_mode: 'dedicated',
};

/** The one error toast shown, as [title, description]. */
function shownError(): [string, string] {
  expect(mocks.toast.error).toHaveBeenCalledOnce();
  const [title, options] = mocks.toast.error.mock.calls[0];
  return [title, options.description];
}

beforeEach(() => {
  for (const mock of [
    mocks.toast.error,
    mocks.toast.success,
    mocks.updateManagedAgent,
    mocks.previewManagedAgentUpdate,
    mocks.archiveManagedAgent,
    mocks.previewArchiveManagedAgent,
    mocks.bindAgentChannel,
    mocks.unbindAgentChannel,
    mocks.triggerLearning,
    mocks.connectSource,
    mocks.startServerOAuth,
  ]) {
    mock.mockReset();
  }
});

describe('reportFailure', () => {
  it('puts what failed in the title and what to do in the description', () => {
    reportFailure('Couldn’t run learning', new Error('Failed: 500'), en);
    const [title, description] = shownError();

    expect(title).toBe('Couldn’t run learning');
    // A bare status code tells the reader nothing, so it is left out.
    expect(description).toBe('Check that the ALP server is running, then try again.');
  });

  it('keeps the server’s reason ahead of the next step', () => {
    reportFailure('Couldn’t connect Slack', new Error('invalid_auth'), en, 'Check the tokens, then try again.');

    expect(shownError()[1]).toBe('invalid_auth. Check the tokens, then try again.');
  });

  it('never apologises', () => {
    reportFailure('Couldn’t remove Slack', new Error('Network error!'), en);

    expect(shownError().join(' ')).not.toMatch(/sorry|apolog|oops/i);
  });

  // The default next step is in the app language.
  it('gives the default next step in the app language', () => {
    reportFailure('Lernen fehlgeschlagen', new Error('Failed: 500'), translator('de'));

    expect(shownError()).toEqual([
      'Lernen fehlgeschlagen',
      'Prüfe, ob der ALP-Server läuft, und versuche es erneut.',
    ]);
  });
});

// These toasts go through the translator, with values as placeholders.
describe('Agent action toasts go through the translator', () => {
  it('translates the archive review, with the agent’s name as a placeholder value', () => {
    const change = archiveAgentChange(agent, bracketing);

    expect(change.title).toBe('[Archive “Scout”?]');
    expect(change.applyLabel).toBe('[Archive Agent]');
    expect(change.destructive).toBe(true);
  });

  it('translates the channel name into both sentences of a failed removal', async () => {
    mocks.unbindAgentChannel.mockRejectedValue(new Error('Failed: 500'));

    await removeMessagingChannel('a1', 'b2', 'Slack', bracketing);

    expect(shownError()).toEqual([
      '[Couldn’t remove Slack]',
      '[Slack is still connected. Check that the ALP server is running, then try again.]',
    ]);
  });

  it('translates the default next step when no specific one is given', async () => {
    mocks.unbindAgentChannel.mockRejectedValue(new Error('Failed: 500'));

    await reconnectSendBlue('a1', sendblue, bracketing);

    expect(shownError()).toEqual([
      '[Couldn’t reconnect iMessage / SMS]',
      '[Check that the ALP server is running, then try again.]',
    ]);
  });

  it('keeps the server’s reason untranslated ahead of the translated next step', async () => {
    mocks.bindAgentChannel.mockRejectedValue(new Error('invalid_auth'));

    await connectMessagingChannel('a1', { type: 'slack', name: 'Slack' }, {}, bracketing);

    expect(shownError()).toEqual([
      '[Couldn’t connect Slack]',
      'invalid_auth. [Check the tokens you entered and that the ALP server is running, then choose Connect Slack again.]',
    ]);
  });
});

describe('Agent actions report their failures', () => {
  // Regression: the Overview tab sent the agent's whole config on every
  // edit. The server takes a PATCH of public fields with the revision the
  // edit was made against, so only the changed field may go out.
  it('previews and saves only the changed instruction, with the revision', async () => {
    mocks.previewManagedAgentUpdate.mockResolvedValue(plan);
    mocks.updateManagedAgent.mockResolvedValue({ ...agent, plan });

    const change = agentSettingsChange(agent, configPatch(agent.config, { instruction: '  New  ' }), {
      title: 'Save the instruction?',
      applyLabel: 'Save Instruction',
    });
    expect(change.revision).toBe(7);

    await expect(change.preview(7)).resolves.toBe(plan);
    expect(mocks.previewManagedAgentUpdate).toHaveBeenCalledWith('a1', { config: { instruction: 'New' } }, 7);

    await change.apply({ ...plan, expected_revision: 8 });
    expect(mocks.updateManagedAgent).toHaveBeenCalledWith('a1', { config: { instruction: 'New' } }, 8);
  });

  it('sends a model change without the rest of the config', async () => {
    mocks.updateManagedAgent.mockResolvedValue({ ...agent, plan });

    await agentSettingsChange(agent, configPatch(agent.config, { model: 'llama3.2:3b' }), { title: '', applyLabel: '' }).apply(plan);

    expect(mocks.updateManagedAgent).toHaveBeenCalledWith('a1', { config: { model: 'llama3.2:3b' } }, 7);
  });

  it('clears an emptied instruction instead of sending an empty string', () => {
    expect(configPatch(agent.config, { instruction: '   ' })).toEqual({ instruction: null });
    expect(configPatch(agent.config, { instruction: 'Old' })).toEqual({});
  });

  it('turns connector tools off with a one-field patch', async () => {
    mocks.updateManagedAgent.mockResolvedValue({ ...agent, plan });

    await agentSettingsChange(agent, { connector_tools: false }, { title: '', applyLabel: '' }).apply(plan);

    expect(mocks.updateManagedAgent).toHaveBeenCalledWith('a1', { config: { connector_tools: false } }, 7);
  });

  it('previews the archive, then archives with the plan’s revision', async () => {
    mocks.previewArchiveManagedAgent.mockResolvedValue({ ...plan, action: 'archive' });
    mocks.archiveManagedAgent.mockResolvedValue({ status: 'archived', plan });
    const change = archiveAgentChange(agent, en);

    await change.preview(null);
    expect(mocks.previewArchiveManagedAgent).toHaveBeenCalledWith('a1', null);
    await change.apply({ ...plan, expected_revision: 9 });
    expect(mocks.archiveManagedAgent).toHaveBeenCalledWith('a1', 9);
    expect(change.title).toBe('Archive “Scout”?');
  });

  it('reports a failed connector connection with the server’s reason', async () => {
    mocks.connectSource.mockRejectedValue(new Error('The Client ID is malformed.'));

    await expect(connectAgentConnector('gmail', 'Gmail', { token: 't' }, en)).resolves.toBe(false);

    const [title, description] = shownError();
    expect(title).toBe('Couldn’t connect Gmail');
    expect(description).toBe(
      'The Client ID is malformed. Check the details you entered and that the ALP server is running, then choose Connect again.',
    );
  });

  // Regression: the agent's connector tab posted the OAuth client ID and
  // secret, ignored `oauth_required` and never opened the consent page, so
  // Google connectors and Outlook stayed unconnected there.
  it('opens the provider’s sign-in page when an OAuth connector asks for it', async () => {
    mocks.connectSource.mockResolvedValue({
      connector_id: 'outlook',
      connected: false,
      status: 'oauth_required',
      oauth_start: '/v1/connectors/outlook/oauth/start',
    });
    mocks.startServerOAuth.mockResolvedValue(undefined);
    const onSignIn = vi.fn();

    await expect(
      connectAgentConnector('outlook', 'Outlook', { code: 'id:secret' }, en, onSignIn),
    ).resolves.toBe(true);

    expect(mocks.connectSource).toHaveBeenCalledWith('outlook', { code: 'id:secret' });
    expect(mocks.startServerOAuth).toHaveBeenCalledWith('outlook', '/v1/connectors/outlook/oauth/start');
    expect(onSignIn).toHaveBeenCalledOnce();
    expect(mocks.toast.error).not.toHaveBeenCalled();
  });

  it('does not open a sign-in page for a connector that connected at once', async () => {
    mocks.connectSource.mockResolvedValue({ connector_id: 'notion', connected: true, status: 'connected' });
    const onSignIn = vi.fn();

    await expect(connectAgentConnector('notion', 'Notion', { token: 't' }, en, onSignIn)).resolves.toBe(true);

    expect(mocks.startServerOAuth).not.toHaveBeenCalled();
    expect(onSignIn).not.toHaveBeenCalled();
  });

  it('reports a sign-in that timed out, in the reader’s language', async () => {
    mocks.connectSource.mockResolvedValue({
      connector_id: 'gdrive',
      connected: false,
      status: 'oauth_required',
      oauth_start: '/v1/connectors/gdrive/oauth/start',
    });
    mocks.startServerOAuth.mockRejectedValue(new Error('Authorization timed out — please try again.'));

    await expect(
      connectAgentConnector('gdrive', 'Google Drive', { code: 'id:secret' }, bracketing),
    ).resolves.toBe(false);

    const [title, description] = shownError();
    expect(title).toBe('[Couldn’t connect Google Drive]');
    expect(description).toContain('[Authorization timed out — please try again.]');
  });

  it('gives an agent connector tools unless its config turns them off', () => {
    expect(connectorToolsEnabled({ config: {} })).toBe(true);
    expect(connectorToolsEnabled({ config: { connector_tools: true } })).toBe(true);
    expect(connectorToolsEnabled({ config: { connector_tools: false } })).toBe(false);
  });

  it('says the sign-in page is open only while it waits', () => {
    expect(renderToStaticMarkup(<SignInStatus active />)).toContain('Opening the sign-in page…');
    const idle = renderToStaticMarkup(<SignInStatus active={false} />);
    // The live region stays in the page, empty, so the text is announced when it appears.
    expect(idle).toContain('role="status"');
    expect(idle).not.toContain('Opening the sign-in page');
  });

  it('reports a failed Slack setup', async () => {
    mocks.bindAgentChannel.mockRejectedValue(new Error('Failed: 400'));

    await expect(
      connectMessagingChannel('a1', { type: 'slack', name: 'Slack' }, { bot_token: 'xoxb', app_token: 'xapp' }, en),
    ).resolves.toBe(false);

    expect(mocks.bindAgentChannel).toHaveBeenCalledWith('a1', 'slack', { bot_token: 'xoxb', app_token: 'xapp' });
    const [title, description] = shownError();
    expect(title).toBe('Couldn’t connect Slack');
    expect(description).toContain('choose Connect Slack again');
  });

  it('reports a failed Slack removal', async () => {
    mocks.unbindAgentChannel.mockRejectedValue(new Error('Failed: 500'));

    await expect(removeMessagingChannel('a1', 'b2', 'Slack', en)).resolves.toBe(false);

    const [title, description] = shownError();
    expect(title).toBe('Couldn’t remove Slack');
    expect(description).toContain('Slack is still connected.');
  });

  it('reports a failed learning run', async () => {
    mocks.triggerLearning.mockRejectedValue(new Error('Failed: 500'));

    await expect(runAgentLearning('a1', en)).resolves.toBe(false);

    const [title, description] = shownError();
    expect(title).toBe('Couldn’t run learning');
    expect(description).toContain('choose Run Learning again');
  });

  it('reports a SendBlue reconnect that could not remove the old bridge', async () => {
    mocks.unbindAgentChannel.mockRejectedValue(new Error('Failed: 500'));

    await expect(reconnectSendBlue('a1', sendblue, en)).resolves.toBe(false);

    expect(mocks.bindAgentChannel).not.toHaveBeenCalled();
    expect(shownError()).toEqual([
      'Couldn’t reconnect iMessage / SMS',
      'Check that the ALP server is running, then try again.',
    ]);
  });

  it('says how to set SendBlue up again when the old bridge is gone', async () => {
    mocks.unbindAgentChannel.mockResolvedValue(undefined);
    mocks.bindAgentChannel.mockRejectedValue(new Error('Failed: 502'));

    await expect(reconnectSendBlue('a1', sendblue, en)).resolves.toBe(false);

    expect(mocks.bindAgentChannel).toHaveBeenCalledWith('a1', 'sendblue', sendblue.config);
    const [title, description] = shownError();
    expect(title).toBe('Couldn’t reconnect iMessage / SMS');
    expect(description).toContain('The old connection was removed. Choose Set Up');
  });

  it('says to sign in when the server wants the operator session for a channel', async () => {
    mocks.bindAgentChannel.mockRejectedValue(
      new ApiError('This action needs an operator session.', { status: 401, code: 'operator_required' }),
    );

    await expect(
      connectMessagingChannel('a1', { type: 'slack', name: 'Slack' }, { bot_token: 'xoxb', app_token: 'xapp' }, en),
    ).resolves.toBe(false);

    expect(shownError()).toEqual([
      'Couldn’t connect Slack',
      'This needs the operator session. Sign in as the operator in Settings, then try again.',
    ]);
  });

  it('says a server without operator sessions can’t remove a channel from here', async () => {
    mocks.unbindAgentChannel.mockRejectedValue(
      new ApiError('Operator sessions are not available on this server.', { status: 403, code: 'operator_unavailable' }),
    );

    await expect(removeMessagingChannel('a1', 'b2', 'Slack', translator('de'))).resolves.toBe(false);

    const [, description] = shownError();
    expect(description).toBe(
      translator('de')('This server doesn’t offer operator sessions, so this can’t be changed from here.'),
    );
    expect(description).not.toContain('operator sessions');
  });

  it('reconnects SendBlue with its saved settings', async () => {
    mocks.unbindAgentChannel.mockResolvedValue(undefined);
    mocks.bindAgentChannel.mockResolvedValue(sendblue);

    await expect(reconnectSendBlue('a1', sendblue, en)).resolves.toBe(true);
    expect(mocks.toast.error).not.toHaveBeenCalled();
  });
});

describe('ToolsPicker load states', () => {
  const noop = () => {};

  it('shows an inline error with Try Again when the tools fail to load', () => {
    const html = renderToStaticMarkup(
      <ToolsPicker tools={[]} selected={[]} onChange={noop} loadState="error" onRetry={noop} />,
    );

    expect(html).toContain('role="alert"');
    expect(html).toContain('Couldn’t load the available tools. Check that the ALP server is running, then choose Try Again.');
    expect(html).toMatch(/<button[^>]*>Try Again<\/button>/);
    expect(html).not.toContain('Loading available tools');
  });

  it('shows loading only while the request is in flight', () => {
    const loading = renderToStaticMarkup(
      <ToolsPicker tools={[]} selected={[]} onChange={noop} loadState="loading" />,
    );
    const empty = renderToStaticMarkup(
      <ToolsPicker tools={[]} selected={[]} onChange={noop} loadState="ready" />,
    );

    expect(loading).toContain('Loading available tools…');
    expect(empty).not.toContain('Loading available tools');
    expect(empty).toContain('No tools are available.');
  });
});

describe('connectedConnectorSummary', () => {
  it('shows what a connector synced and how many tools it adds', () => {
    expect(connectedConnectorSummary({ chunks: 1200, syncs: true }, 'emails', 3, en)).toEqual({
      text: `${(1200).toLocaleString('en')} emails · 3 tools`,
      tone: 'positive',
    });
  });

  it('says a tools-only connector adds tools, not data', () => {
    expect(connectedConnectorSummary({ chunks: 0, syncs: false }, undefined, 1, en)).toEqual({
      text: 'Agents can use its tools · 1 tool',
      tone: 'positive',
    });
  });

  it('leaves the tool count out until it is known, or when it could not be loaded', () => {
    expect(connectedConnectorSummary({ chunks: 0, syncs: true }, 'emails', undefined, en)).toEqual({
      text: 'Connected — no data synced yet',
      tone: 'caution',
    });
    expect(connectedConnectorSummary({ chunks: 0, syncs: false }, undefined, null, en).text).toBe('Agents can use its tools');
  });

  it('counts the units it learned from the Apple connectors', () => {
    expect(connectedConnectorSummary({ chunks: 1, syncs: true }, 'reminders', undefined, en).text).toBe('1 reminder');
    expect(connectedConnectorSummary({ chunks: 2, syncs: true }, 'tracks', undefined, en).text).toBe('2 tracks');
    expect(connectedConnectorSummary({ chunks: 3, syncs: true }, 'records', undefined, en).text).toBe('3 records');
  });

  it('translates every part', () => {
    const summary = connectedConnectorSummary({ chunks: 0, syncs: false }, undefined, 2, bracketing);
    expect(summary.text).toBe('[Agents can use its tools] · [2 tools]');
  });
});

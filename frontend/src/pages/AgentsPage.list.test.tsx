import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { mount, textIn } from '@/test/mount';

const api = vi.hoisted(() => ({
  fetchManagedAgents: vi.fn(),
  fetchManagedAgent: vi.fn(),
  pauseManagedAgent: vi.fn(),
  resumeManagedAgent: vi.fn(),
  sendAgentMessage: vi.fn(),
  openExternalUrl: vi.fn(),
  sendblueVerify: vi.fn(),
  bindAgentChannel: vi.fn(),
  sendblueRegisterWebhook: vi.fn(),
}));
const toastError = vi.hoisted(() => vi.fn());
const toastSuccess = vi.hoisted(() => vi.fn());
vi.mock('sonner', () => ({ toast: { error: toastError, success: toastSuccess } }));
vi.mock('@/lib/api', async (original) => ({
  ...(await original<typeof import('@/lib/api')>()),
  ...api,
  fetchUngrantedAgents: async () => [],
  fetchTemplates: async () => [],
  fetchAgentTasks: async () => [],
  fetchAgentChannels: async () => [],
  fetchAgentTraces: async () => [],
  fetchLearningLog: async () => [],
  sendblueHealth: async () => ({}),
}));
vi.mock('@/lib/operator-access', async (original) => ({
  ...(await original<typeof import('@/lib/operator-access')>()),
  useOperatorAccess: () => 'signed-in',
}));
vi.mock('@/lib/useAgentEvents', () => ({ useAgentEvents: () => {} }));
vi.mock('react-router', async (original) => ({
  ...(await original<typeof import('react-router')>()),
  useLocation: () => ({ pathname: '/agents', state: null }),
  useNavigate: () => vi.fn(),
}));

import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { ApiError, type ManagedAgent } from '@/lib/api';
import { useAppStore } from '@/lib/store';
import { AgentsPage } from './AgentsPage';

const scout: ManagedAgent = {
  id: 'a1', name: 'Scout', agent_type: 'monitor', config: {}, status: 'idle',
  summary_memory: '', created_at: 0, updated_at: 0, revision: 1,
};
const LOAD_ERROR = 'Couldn’t load the agents.';
const POLL_MS = 5000;

const pages: { unmount: () => void }[] = [];
const settle = () => vi.advanceTimersByTimeAsync(10);

async function openPage() {
  const page = mount(<AgentsPage />);
  pages.push(page);
  await settle();
  return page;
}

/** Everything the page shows by itself: its text, and the names of the components it holds. */
const shown = (page: ReturnType<typeof mount>) => ({
  error: page.has('AgentsLoadError'),
  empty: page.has('EmptyState'),
});

beforeEach(() => {
  vi.useFakeTimers();
  vi.stubGlobal('window', { matchMedia: () => ({ matches: false }) });
  for (const mock of [...Object.values(api), toastError, toastSuccess]) mock.mockReset();
  api.fetchManagedAgents.mockResolvedValue([scout]);
  api.fetchManagedAgent.mockResolvedValue(scout);
  useAppStore.setState({ managedAgents: [], selectedAgentId: null });
});

afterEach(() => {
  pages.splice(0).forEach((page) => page.unmount());
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe('when the agent list does not load', () => {
  it('keeps the agents and the open agent, and offers to try again', async () => {
    useAppStore.setState({ selectedAgentId: 'a1' });
    const page = await openPage();
    expect(shown(page)).toEqual({ error: false, empty: false });

    api.fetchManagedAgents.mockRejectedValue(new Error('Failed: 500'));
    await page.get('InteractTab').props.onRunStateChange();
    expect(useAppStore.getState().managedAgents).toEqual([scout]);
    expect(page.get('InteractTab').props.agentId).toBe('a1');
    expect(shown(page).error).toBe(true);

    page.get('BackButton').props.onClick();
    expect(page.get('AgentCard').props.agent).toBe(scout);
    expect(shown(page)).toEqual({ error: true, empty: false });

    api.fetchManagedAgents.mockResolvedValue([scout]);
    await page.get('AgentsLoadError').props.onRetry();
    expect(shown(page).error).toBe(false);
  });

  it('does not claim that there are no agents, and lets one be created once the server answers', async () => {
    api.fetchManagedAgents.mockRejectedValue(new TypeError('Load failed'));
    const page = await openPage();
    expect(shown(page)).toEqual({ error: true, empty: false });

    // The server is back: the next poll finds it, without a click.
    api.fetchManagedAgents.mockResolvedValue([scout]);
    await vi.advanceTimersByTimeAsync(POLL_MS);
    expect(shown(page)).toEqual({ error: false, empty: false });
    page.press('New Agent');
    expect(page.has('LaunchWizard')).toBe(true);
  });

  it('turns New Agent off until the server has answered', async () => {
    // The list of an earlier visit is still there.
    useAppStore.setState({ managedAgents: [scout] });
    api.fetchManagedAgents.mockRejectedValue(new Error('Failed: 503'));
    const page = await openPage();
    const create = page.find('New Agent', ({ props }) => !!props.onClick && textIn(props.children).includes('New Agent'));

    expect(create.props.disabled).toBe(true);
  });

  it('shows an empty list only when the server has no agents or no agent manager', async () => {
    api.fetchManagedAgents.mockResolvedValue([]);
    expect(shown(await openPage())).toEqual({ error: false, empty: true });

    useAppStore.setState({ managedAgents: [scout] });
    api.fetchManagedAgents.mockRejectedValue(new Error('Failed: 404'));
    const off = await openPage();
    expect(shown(off)).toEqual({ error: false, empty: true });
    expect(off.find('the notice', ({ props }) => String(props.message).includes('turned off'))).toBeTruthy();
  });
});

describe('pausing and resuming an agent', () => {
  it('says when the pause waits for the current run, and offers to take it back', async () => {
    const page = await openPage();
    const waiting: ManagedAgent = { ...scout, status: 'running', pause_pending: true };
    api.pauseManagedAgent.mockResolvedValue({ status: 'running', pause_pending: true });
    api.fetchManagedAgents.mockResolvedValue([waiting]);

    await page.get('AgentCard').props.onPause('a1');
    expect(toastSuccess).toHaveBeenLastCalledWith('The agent pauses when its current run ends');

    const card = mount(page.get('AgentCard'));
    pages.push(card);
    const html = renderToStaticMarkup(card.render());
    expect([html.includes('Pause Scout'), html.includes('Resume Scout')]).toEqual([false, true]);

    toastSuccess.mockReset();
    api.pauseManagedAgent.mockResolvedValue({ status: 'paused', pause_pending: false });
    await page.get('AgentCard').props.onPause('a1');
    expect(toastSuccess).not.toHaveBeenCalled();
  });

  it('says when it did not work', async () => {
    const page = await openPage();
    const { onPause, onResume } = page.get('AgentCard').props;

    api.pauseManagedAgent.mockRejectedValue(new Error('Failed: 500'));
    await onPause('a1');
    expect(toastError).toHaveBeenLastCalledWith('Couldn’t pause the agent', {
      description: 'Check that the ALP server is running, then try again.',
    });

    api.resumeManagedAgent.mockRejectedValue(new Error('The agent is archived.'));
    await onResume('a1');
    expect(toastError).toHaveBeenLastCalledWith('Couldn’t resume the agent', {
      description: 'The agent is archived. Check that the ALP server is running, then try again.',
    });
  });
});

describe('the question for an agent', () => {
  it.each([{ isComposing: true, keyCode: 13 }, { isComposing: false, keyCode: 229 }])(
    'is not sent by the Enter of an input method (%j)',
    async (composing) => {
      useAppStore.setState({ selectedAgentId: 'a1' });
      const page = await openPage();
      const tab = mount(page.get('InteractTab'));
      pages.push(tab);
      tab.get('textarea').props.onChange({ target: { value: '東京' } });
      const press = (nativeEvent: object) => {
        const event = { key: 'Enter', shiftKey: false, preventDefault: vi.fn(), nativeEvent };
        tab.get('textarea').props.onKeyDown(event);
        return event;
      };

      expect(press(composing).preventDefault).not.toHaveBeenCalled();
      expect(api.sendAgentMessage).not.toHaveBeenCalled();

      press({ isComposing: false, keyCode: 13 });
      expect(api.sendAgentMessage).toHaveBeenCalledWith('a1', '東京', 'immediate', expect.anything());
    },
  );
});

describe('the SendBlue setup', () => {
  async function openWizard() {
    useAppStore.setState({ selectedAgentId: 'a1' });
    const page = await openPage();
    page.get('DetailTabList').props.onChange('messaging');
    const wizard = mount(mount(page.get('MessagingTab')).get('SendBlueWizard'));
    wizard.press('Set Up');
    return wizard;
  }

  it('says to sign in as the operator when registering the webhook needs it', async () => {
    const wizard = await openWizard();
    api.sendblueVerify.mockResolvedValue({ valid: true, numbers: ['+15550100'], raw: null });
    api.sendblueRegisterWebhook.mockRejectedValue(
      new ApiError('This action needs an operator session.', { status: 401, code: 'operator_required' }),
    );
    wizard.press('Verify & Find Number');
    await settle();
    wizard.press('Activate Phone Number');
    await settle();
    // Not by itself: SendBlue cannot reach the local address of this page.
    expect(api.sendblueRegisterWebhook).not.toHaveBeenCalled();

    const step = mount(wizard.get('SendBlueWebhookStep'));
    step.find('the address', ({ props }) => !!props.onChange).props.onChange({ target: { value: 'https://abc.ngrok.app' } });
    step.press('Register Webhook');
    await settle();
    const html = renderToStaticMarkup(<MemoryRouter>{step.render()}</MemoryRouter>);

    expect(html).toContain('Sign in as the operator to do this.');
    expect(html).toContain('href="/settings#settings-operator"');
    expect(html).not.toContain('Check that ngrok is running');
  });

  it('opens the sign-up in the system browser, and says when it does not', async () => {
    const wizard = await openWizard();
    api.openExternalUrl.mockRejectedValue('not allowed');
    wizard.press('Open SendBlue Sign-Up');
    await settle();

    expect(api.openExternalUrl).toHaveBeenCalledWith('https://dashboard.sendblue.com/company-signup');
    expect(toastError).toHaveBeenCalledWith(
      'Couldn’t open the link in your browser. Copy the address and open it yourself.',
    );
  });
});

describe('an agent that failed without a message', () => {
  // The Logs tab lists the failed run only when traces are recorded.
  it('points to the server log, which always has the reason', async () => {
    await openPage();
    await vi.advanceTimersByTimeAsync(POLL_MS);
    api.fetchManagedAgents.mockResolvedValue([{ ...scout, status: 'error', summary_memory: 'ERROR: ' }]);
    await vi.advanceTimersByTimeAsync(POLL_MS);

    expect(toastError).toHaveBeenLastCalledWith('Agent “Scout” failed', { description: 'Check the ALP server log for details.' });
  });
});

describe('the activity log of an agent', () => {
  // Without traces, which are off by default, only the questions are logged.
  it('says which setting lists the other runs', async () => {
    useAppStore.setState({ selectedAgentId: 'a1' });
    const page = await openPage();
    page.get('DetailTabList').props.onChange('logs');
    const logs = mount(page.get('LogsTab'));
    pages.push(logs);

    const html = renderToStaticMarkup(logs.render());
    expect(html).toContain('No activity yet.');
    expect(html).toMatch(/<code dir="ltr"[^>]*>\[traces\] enabled = true<\/code>/);
  });
});

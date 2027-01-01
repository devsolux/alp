import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { mount, textIn } from '@/test/mount';

const api = vi.hoisted(() => ({
  fetchManagedAgents: vi.fn(),
  createManagedAgent: vi.fn(),
  searchMemory: vi.fn(),
  sendblueRegisterWebhook: vi.fn(),
  bindAgentChannel: vi.fn(),
}));
vi.mock('@/lib/api', async (original) => ({
  ...(await original<typeof import('@/lib/api')>()),
  ...api,
  getMemoryStats: async () => ({ backend: 'sqlite', entries: 3 }),
}));

import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { ApiError, type ManagedAgent } from '@/lib/api';
import { ConnectorsPage, SendBlueSection } from './ConnectorsPage';

const assistant = { id: 'a1', name: 'My Assistant' } as ManagedAgent;
const settle = () => new Promise((resolve) => setTimeout(resolve, 5));

const pages: { unmount: () => void }[] = [];

async function openTab(name: string) {
  const page = mount(<ConnectorsPage />);
  pages.push(page);
  page.press(name);
  await settle();
  page.render();
  await settle();
  return page;
}

beforeEach(() => {
  vi.stubGlobal('window', { addEventListener: () => {}, removeEventListener: () => {} });
  for (const mock of Object.values(api)) mock.mockReset();
  api.createManagedAgent.mockResolvedValue(assistant);
});

afterEach(() => {
  pages.splice(0).forEach((page) => page.unmount());
  vi.unstubAllGlobals();
});

describe('Messaging Channels when the agents do not load', () => {
  it('creates no second assistant, and uses the existing one after Try Again', async () => {
    api.fetchManagedAgents.mockRejectedValue(new Error('Failed: 500'));
    const page = await openTab('Messaging Channels');

    expect(api.createManagedAgent).not.toHaveBeenCalled();
    expect(page.has('Loader2')).toBe(false);

    api.fetchManagedAgents.mockResolvedValue([assistant]);
    page.get('AgentsLoadError').props.onRetry();
    await settle();
    page.render();
    await settle();

    expect(page.get('MessagingSection').props.agentId).toBe('a1');
    expect(page.has('AgentsLoadError')).toBe(false);
    expect(api.createManagedAgent).not.toHaveBeenCalled();
  });

  it('still creates the first assistant when the server has none', async () => {
    api.fetchManagedAgents.mockResolvedValue([]);
    const page = await openTab('Messaging Channels');

    expect(api.createManagedAgent).toHaveBeenCalledOnce();
    expect(page.get('MessagingSection').props.agentId).toBe('a1');
  });
});

describe('registering the SendBlue webhook', () => {
  function lastStep(onDone = () => {}) {
    const section = mount(<SendBlueSection agentId="a1" onDone={onDone} onRemove={() => {}} />);
    const type = (id: string, value: string) =>
      section.find(`the field ${id}`, ({ props }) => String(props.id).endsWith(id) && !!props.onChange)
        .props.onChange({ target: { value } });
    type('-key', 'k');
    type('-secret', 's');
    section.press('Next');
    type('-phone', '+15550100100');
    section.press('Next');
    return { section, type };
  }

  async function register(refusal: Error) {
    api.sendblueRegisterWebhook.mockRejectedValue(refusal);
    const { section, type } = lastStep();
    type('-webhook', 'https://abc.ngrok.app');
    section.press('Register Webhook');
    await settle();
    const alert = section.find('an alert', ({ props }) => props.role === 'alert');
    return renderToStaticMarkup(<MemoryRouter>{alert}</MemoryRouter>);
  }

  it('says to sign in as the operator, with the link, when the server asks for it', async () => {
    const html = await register(new ApiError('This action needs an operator session.', { status: 401, code: 'operator_required' }));

    expect(html).toContain('Sign in as the operator to do this.');
    expect(html).toContain('href="/settings#settings-operator"');
    expect(html).not.toContain('Check the forwarding URL');
  });

  it('keeps the server’s reason for every other failure', async () => {
    const html = await register(new ApiError('webhook_url is required', { status: 400 }));

    expect(html).toContain('Couldn’t register the webhook. Check the forwarding URL');
    expect(html).toContain('webhook_url is required');
  });

  it('does not hide a failed registration behind Connect', async () => {
    api.sendblueRegisterWebhook.mockRejectedValue(new ApiError('no tunnel', { status: 502 }));
    const onDone = vi.fn();
    const { section, type } = lastStep(onDone);
    type('-webhook', 'https://abc.ngrok.app');
    section.press('Connect');
    await settle();
    expect(section.find('an alert', ({ props }) => props.role === 'alert')).toBeTruthy();
    expect(api.bindAgentChannel).not.toHaveBeenCalled();

    // The webhook can still be left for later.
    type('-webhook', '');
    section.press('Connect');
    await settle();
    expect(api.bindAgentChannel).toHaveBeenCalledOnce();
    expect(onDone).toHaveBeenCalledOnce();
  });
});

describe('searching the memory', () => {
  async function search() {
    const section = mount((await openTab('Memory')).get('MemorySection'));
    pages.push(section);
    section.find('the search field', ({ props }) => props.type === 'search').props.onChange({ target: { value: 'trip' } });
    const submit = async () => {
      section.get('form').props.onSubmit({ preventDefault: () => {} });
      await settle();
    };
    await submit();
    return { section, submit };
  }
  const alert = (section: ReturnType<typeof mount>) =>
    textIn(section.find('an alert', ({ props }) => props.role === 'alert'));
  const NO_MATCH = 'No memories match that search.';

  it('shows why it failed instead of reporting no matches', async () => {
    api.fetchManagedAgents.mockResolvedValue([]);
    api.searchMemory.mockRejectedValue(new Error('Failed to search memory'));
    const { section, submit } = await search();

    expect(alert(section)).toBe('Failed to search memory');
    expect(textIn(section.render())).not.toContain(NO_MATCH);

    // The next search starts clean.
    api.searchMemory.mockResolvedValue([]);
    await submit();
    expect(() => alert(section)).toThrow('Not rendered');
    expect(textIn(section.render())).toContain(NO_MATCH);
  });
});

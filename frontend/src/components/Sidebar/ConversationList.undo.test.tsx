import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { mount } from '@/test/mount';

const toast = vi.hoisted(() => vi.fn());
vi.mock('sonner', () => ({ toast }));
vi.mock('react-router', () => ({ useNavigate: () => vi.fn(), useLocation: () => ({ pathname: '/' }) }));

beforeEach(() => {
  const saved = new Map<string, string>();
  vi.stubGlobal('localStorage', {
    getItem: (key: string) => saved.get(key) ?? null,
    setItem: (key: string, value: string) => { saved.set(key, value); },
  });
  vi.resetModules();
});

afterEach(() => vi.unstubAllGlobals());

describe('undoing a deleted chat', () => {
  it('brings back the whole last answer', async () => {
    const { useAppStore } = await import('@/lib/store');
    const { ConversationList } = await import('./ConversationList');
    const app = () => useAppStore.getState();
    const id = app().createConversation('m');
    app().addMessage(id, { id: 'u', role: 'user', content: 'Plan a trip', timestamp: 1 });
    app().addMessage(id, { id: 'a', role: 'assistant', content: '', timestamp: 2 });
    app().updateLastAssistant(id, 'Day one: the old town.');

    mount(<ConversationList searchQuery="" />).press('Delete “Plan a trip”');
    expect(app().conversations).toEqual([]);

    const [, { action }] = toast.mock.calls[0];
    expect(action.label).toBe('Undo');
    action.onClick();

    expect(app().activeId).toBe(id);
    expect(app().messages.map((message) => message.content)).toEqual(['Plan a trip', 'Day one: the old town.']);
    app().selectConversation(id);
    expect(app().messages[1].content).toBe('Day one: the old town.');
  });
});

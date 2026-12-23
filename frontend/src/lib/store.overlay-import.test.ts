import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const panel = vi.hoisted(() => ({ file: null as unknown }));
vi.mock('@tauri-apps/api/core', () => ({ invoke: async () => JSON.stringify(panel.file) }));

const texts = (messages: { content: string }[]) => messages.map((message) => message.content);
const chat = (...contents: string[]) => ({
  id: 'ov1',
  title: 'Quick chat',
  messages: contents.map((content, i) => ({
    id: `ov1_${i}`, role: i % 2 ? 'assistant' : 'user', content, timestamp: i + 1,
  })),
});

beforeEach(() => {
  vi.resetModules();
  const entries = new Map<string, string>();
  vi.stubGlobal('localStorage', {
    getItem: (key: string) => entries.get(key) ?? null,
    setItem: (key: string, value: string) => void entries.set(key, value),
    removeItem: (key: string) => void entries.delete(key),
  });
});
afterEach(() => vi.unstubAllGlobals());

async function store() {
  const { useAppStore } = await import('./store');
  return () => useAppStore.getState();
}

describe('importing the quick-chat conversation', () => {
  it('does not bring a deleted chat back until the panel adds to it', async () => {
    panel.file = chat('q', 'a');
    let state = await store();
    await state().importOverlayConversation();
    expect(state().conversations.map((conversation) => conversation.id)).toEqual(['ov1']);

    state().deleteConversation('ov1');
    await state().importOverlayConversation();
    expect(state().conversations).toEqual([]);

    // The choice outlives a restart.
    vi.resetModules();
    state = await store();
    await state().importOverlayConversation();
    expect(state().conversations).toEqual([]);

    panel.file = chat('q', 'a', 'q2', 'a2');
    await state().importOverlayConversation();
    expect(texts(state().conversations[0].messages)).toEqual(['q', 'a', 'q2', 'a2']);
  });

  it('leaves history empty after Settings clears it', async () => {
    panel.file = chat('q', 'a');
    const state = await store();
    await state().importOverlayConversation();
    localStorage.removeItem('alp-conversations');
    state().loadConversations();
    await state().importOverlayConversation();
    expect(state().conversations).toEqual([]);
  });

  it('adds the panel\'s new messages to what was typed in the main window', async () => {
    panel.file = chat('q', 'a');
    const state = await store();
    await state().importOverlayConversation();
    state().selectConversation('ov1');
    state().addMessage('ov1', { id: 'm1', role: 'user', content: 'main question', timestamp: 3 });
    state().addMessage('ov1', { id: 'm2', role: 'assistant', content: 'main answer', timestamp: 4 });

    panel.file = chat('q', 'a', 'q2', 'a2', 'q3');
    await state().importOverlayConversation();
    const all = ['q', 'a', 'main question', 'main answer', 'q2', 'a2', 'q3'];
    expect(texts(state().conversations[0].messages)).toEqual(all);
    // The open chat shows them too.
    expect(texts(state().messages)).toEqual(all);
  });

  it('waits while an answer streams into the same chat', async () => {
    panel.file = chat('q', 'a');
    const { useAppStore } = await import('./store');
    const state = () => useAppStore.getState();
    await state().importOverlayConversation();
    const streamState = state().streamState;
    useAppStore.setState({ streamState: { ...streamState, isStreaming: true, conversationId: 'ov1' } });
    panel.file = chat('q', 'a', 'q2', 'a2');
    await state().importOverlayConversation();
    expect(texts(state().conversations[0].messages)).toEqual(['q', 'a']);

    useAppStore.setState({ streamState });
    await state().importOverlayConversation();
    expect(texts(state().conversations[0].messages)).toEqual(['q', 'a', 'q2', 'a2']);
  });
});

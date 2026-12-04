import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

class MemoryStorage {
  private store = new Map<string, string>();

  getItem(key: string): string | null {
    return this.store.get(key) ?? null;
  }

  setItem(key: string, value: string): void {
    this.store.set(key, String(value));
  }

  removeItem(key: string): void {
    this.store.delete(key);
  }
}

beforeEach(() => {
  vi.resetModules();
  (globalThis as unknown as { localStorage: MemoryStorage }).localStorage =
    new MemoryStorage();
});

afterEach(() => {
  (globalThis as unknown as { localStorage?: MemoryStorage }).localStorage =
    undefined;
});

async function freshStore() {
  return (await import('./store')).useAppStore;
}

describe('conversation stream ownership', () => {
  it('persists background stream updates without replacing the active messages', async () => {
    const store = await freshStore();
    const sourceId = store.getState().createConversation('test-model');
    store.getState().addMessage(sourceId, {
      id: 'assistant',
      role: 'assistant',
      content: '',
      timestamp: 1,
    });

    const activeId = store.getState().createConversation('test-model');
    store.getState().setStreamState({
      conversationId: sourceId,
      isStreaming: true,
      content: 'streamed response',
    });
    store.getState().updateLastAssistant(sourceId, 'streamed response');

    expect(store.getState().activeId).toBe(activeId);
    expect(store.getState().messages).toEqual([]);

    store.getState().selectConversation(sourceId);
    expect(store.getState().messages).toHaveLength(1);
    expect(store.getState().messages[0].content).toBe('streamed response');
  });

  it('stops a stream started by an input that has since unmounted', async () => {
    // The InputArea that sends a message keeps no private handle on the
    // stream: after navigating away and back, the new InputArea's Stop button
    // must still abort the original request.
    const store = await freshStore();
    const controller = new AbortController();
    store.getState().attachStreamController(controller);
    store.getState().setStreamState({ conversationId: 'c1', isStreaming: true });

    store.getState().stopStream();

    expect(controller.signal.aborted).toBe(true);
    expect(store.getState().streamState.isStreaming).toBe(false);
    // The aborted sender must not reset state again when it unwinds.
    expect(store.getState().releaseStreamController(controller)).toBe(false);
  });

  it('does not let a finished stream clear the state of a newer one', async () => {
    const store = await freshStore();
    const older = new AbortController();
    const newer = new AbortController();
    store.getState().attachStreamController(older);
    store.getState().attachStreamController(newer);

    expect(store.getState().releaseStreamController(older)).toBe(false);
    expect(store.getState().releaseStreamController(newer)).toBe(true);

    store.getState().stopStream();
    expect(newer.signal.aborted).toBe(false);
  });

  it('keeps the stream-owning conversation until generation stops', async () => {
    const store = await freshStore();
    const sourceId = store.getState().createConversation('test-model');
    const activeId = store.getState().createConversation('test-model');
    store.getState().setStreamState({
      conversationId: sourceId,
      isStreaming: true,
    });

    store.getState().deleteConversation(sourceId);
    expect(
      store.getState().conversations.map((conversation) => conversation.id),
    ).toContain(sourceId);
    expect(store.getState().activeId).toBe(activeId);

    store.getState().resetStream();
    store.getState().deleteConversation(sourceId);
    expect(
      store.getState().conversations.map((conversation) => conversation.id),
    ).not.toContain(sourceId);
  });
});

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const toastError = vi.hoisted(() => vi.fn());
vi.mock('sonner', () => ({ toast: { error: toastError } }));

const CONVERSATIONS_KEY = 'alp-conversations';

class MemoryStorage {
  private store = new Map<string, string>();
  full = false;

  getItem(key: string): string | null {
    return this.store.get(key) ?? null;
  }

  setItem(key: string, value: string): void {
    if (this.full) throw new DOMException('quota exceeded', 'QuotaExceededError');
    this.store.set(key, String(value));
  }

  removeItem(key: string): void {
    this.store.delete(key);
  }
}

beforeEach(() => {
  vi.resetModules();
  toastError.mockReset();
  (globalThis as unknown as { localStorage: MemoryStorage }).localStorage =
    new MemoryStorage();
});

afterEach(() => {
  (globalThis as unknown as { localStorage?: MemoryStorage }).localStorage =
    undefined;
});

async function freshStoreModule() {
  return await import('./store');
}

describe('stored app language', () => {
  it('follows the device language when settings have no language field', async () => {
    localStorage.setItem('alp-settings', JSON.stringify({ theme: 'dark' }));
    const { useAppStore } = await freshStoreModule();
    expect(useAppStore.getState().settings).toMatchObject({ language: 'system', theme: 'dark' });
  });

  it.each(['en', 'de', 'tr', 'es', 'fr', 'ar'] as const)('persists %s through a reload', async (language) => {
    const first = (await freshStoreModule()).useAppStore.getState();
    first.updateSettings({ language });
    vi.resetModules();
    expect((await freshStoreModule()).useAppStore.getState().settings.language).toBe(language);
  });

  it('persists a return to automatic after a manual choice', async () => {
    localStorage.setItem('alp-settings', JSON.stringify({ language: 'de' }));
    const { useAppStore } = await freshStoreModule();
    useAppStore.getState().updateSettings({ language: 'system' });
    vi.resetModules();
    expect((await freshStoreModule()).useAppStore.getState().settings.language).toBe('system');
  });

  it.each([['es-MX'], ['nl'], ['toString'], [''], [7], [null]])('reads the invalid saved language %j as Automatic', async (language) => {
    localStorage.setItem('alp-settings', JSON.stringify({ language }));
    expect((await freshStoreModule()).useAppStore.getState().settings.language).toBe('system');
  });

  it('starts with Automatic when the settings can’t be read', async () => {
    localStorage.setItem('alp-settings', '{not json');
    expect((await freshStoreModule()).useAppStore.getState().settings.language).toBe('system');
  });

  it('never writes the detected language into the settings', async () => {
    vi.stubGlobal('navigator', { languages: ['tr-TR'], language: 'tr-TR' });
    try {
      const { useAppStore } = await freshStoreModule();
      const { resolveLocale } = await import('./locale');
      expect(resolveLocale(useAppStore.getState().settings.language)).toBe('tr');
      useAppStore.getState().updateSettings({ theme: 'dark' });
      expect(JSON.parse(localStorage.getItem('alp-settings')!)).toMatchObject({ language: 'system', theme: 'dark' });
    } finally {
      vi.unstubAllGlobals();
    }
  });

  // The change applies, but the app must say that it won't last.
  it('applies a language it can’t save and says so in that language', async () => {
    const { useAppStore } = await freshStoreModule();
    const { updateSettings } = useAppStore.getState();
    expect(updateSettings({ language: 'en' })).toBe(true);
    expect(toastError).not.toHaveBeenCalled();

    (localStorage as unknown as MemoryStorage).full = true;
    expect(updateSettings({ language: 'de' })).toBe(false);
    expect(useAppStore.getState().settings.language).toBe('de');
    expect(JSON.parse(localStorage.getItem('alp-settings')!).language).toBe('en');
    expect(toastError).toHaveBeenCalledWith(
      'Die Einstellung konnte nicht gespeichert werden',
      expect.objectContaining({ id: 'alp-settings-not-saved' }),
    );
  });
});

describe('stored conversation history', () => {
  it('keeps a generated title intact across supplementary characters', async () => {
    const { useAppStore } = await freshStoreModule();
    const { createConversation, addMessage } = useAppStore.getState();
    const id = createConversation();
    addMessage(id, { id: 'one', role: 'user', content: '😊'.repeat(51), timestamp: 1 });
    expect(useAppStore.getState().conversations[0].title).toBe('😊'.repeat(50) + '...');
  });

  it('starts with an empty history when the stored blob has no conversations', async () => {
    // A stored `{"version":1}` must not crash the store module at import:
    // the app would never render again until site data was cleared by hand.
    localStorage.setItem(CONVERSATIONS_KEY, JSON.stringify({ version: 1 }));

    const { useAppStore } = await freshStoreModule();

    expect(useAppStore.getState().conversations).toEqual([]);
    expect(useAppStore.getState().messages).toEqual([]);
  });

  it('drops conversations and messages the chat cannot render', async () => {
    localStorage.setItem(CONVERSATIONS_KEY, JSON.stringify({
      version: 1,
      activeId: 'good',
      conversations: {
        good: {
          id: 'good',
          title: 'Kept',
          createdAt: 1,
          updatedAt: 2,
          model: 'm',
          messages: [
            { id: 'u', role: 'user', content: 'hi', timestamp: 1 },
            { id: 'bad-content', role: 'assistant', content: { html: '<b>' }, timestamp: 2 },
            {
              id: 'a',
              role: 'assistant',
              content: 'answer',
              timestamp: 3,
              toolCalls: [
                { id: 't1', tool: 'search', arguments: '{}', status: 'success', result: 'ok' },
                { id: 't2', tool: 'search', arguments: '{}', status: 'exploded' },
                { id: 't3', tool: 'search', arguments: '{}', status: 'success', result: { raw: 1 } },
              ],
              researchSources: 'not a list',
            },
          ],
        },
        broken: { id: 'broken', title: 'No messages' },
      },
    }));

    const { useAppStore } = await freshStoreModule();
    const state = useAppStore.getState();

    expect(state.conversations.map((c) => c.id)).toEqual(['good']);
    expect(state.messages.map((m) => m.id)).toEqual(['u', 'a']);
    expect(state.messages[1].toolCalls?.map((t) => t.id)).toEqual(['t1']);
    expect(state.messages[1]).not.toHaveProperty('researchSources');
  });

  it('keeps desktop overlay messages, which carry no id, under ids that stay stable', async () => {
    localStorage.setItem(CONVERSATIONS_KEY, JSON.stringify({
      version: 1,
      activeId: 'ov',
      conversations: {
        ov: {
          id: 'ov', title: 'Overlay chat', createdAt: 1, updatedAt: 1, model: 'm',
          messages: [
            { role: 'user', content: 'q', timestamp: 1 },
            { role: 'assistant', content: 'a', timestamp: 2 },
          ],
        },
      },
    }));

    const first = (await freshStoreModule()).useAppStore.getState().messages.map((m) => m.id);
    vi.resetModules();
    const second = (await freshStoreModule()).useAppStore.getState().messages.map((m) => m.id);

    expect(first).toEqual(['ov-m0', 'ov-m1']);
    expect(second).toEqual(first);
  });

  it('imports the overlay conversation from the desktop shell', async () => {
    vi.doMock('@tauri-apps/api/core', () => ({
      invoke: vi.fn().mockResolvedValue(JSON.stringify({
        id: 'overlay-1',
        title: 'Quick question',
        messages: [
          { role: 'user', content: 'q', timestamp: 1 },
          { role: 'assistant', content: 'a', timestamp: 2 },
          { role: 'assistant', content: 42, timestamp: 3 },
        ],
      })),
    }));
    try {
      const { useAppStore } = await freshStoreModule();
      await useAppStore.getState().importOverlayConversation();

      const saved = JSON.parse(localStorage.getItem(CONVERSATIONS_KEY) ?? '{}');
      expect(saved.conversations['overlay-1'].messages.map((m: { id: string }) => m.id))
        .toEqual(['overlay-1-m0', 'overlay-1-m1']);
    } finally {
      vi.doUnmock('@tauri-apps/api/core');
    }
  });

  it('titles an untitled overlay conversation in the language in use', async () => {
    localStorage.setItem('alp-settings', JSON.stringify({ language: 'de' }));
    vi.doMock('@/locales/translations', () => ({
      translations: { 'Overlay chat': ['Overlay-Chat', '', '', '', ''] },
    }));
    vi.doMock('@tauri-apps/api/core', () => ({
      invoke: vi.fn().mockResolvedValue(JSON.stringify({
        id: 'overlay-2',
        messages: [
          { role: 'user', content: 'q', timestamp: 1 },
          { role: 'assistant', content: 'a', timestamp: 2 },
        ],
      })),
    }));
    try {
      const { useAppStore } = await freshStoreModule();
      await useAppStore.getState().importOverlayConversation();

      // The title is saved with the chat, so it is written in German now.
      const saved = JSON.parse(localStorage.getItem(CONVERSATIONS_KEY) ?? '{}');
      expect(saved.conversations['overlay-2'].title).toBe('Overlay-Chat');
    } finally {
      vi.doUnmock('@tauri-apps/api/core');
      vi.doUnmock('@/locales/translations');
    }
  });

  it('ignores an active id that is not one of the conversations', async () => {
    localStorage.setItem(CONVERSATIONS_KEY, JSON.stringify({
      version: 1,
      activeId: 'toString',
      conversations: {},
    }));

    const { useAppStore } = await freshStoreModule();

    expect(useAppStore.getState().activeId).toBeNull();
    expect(useAppStore.getState().messages).toEqual([]);
  });

  it('rejects files that are not a conversation export', async () => {
    const { parseConversationStore } = await freshStoreModule();

    expect(parseConversationStore(null)).toBeNull();
    expect(parseConversationStore({ version: 2, conversations: {} })).toBeNull();
    expect(parseConversationStore({ version: 1, conversations: [] })).toBeNull();
    expect(parseConversationStore({ version: 1, conversations: {} })).toEqual({
      version: 1,
      conversations: {},
      activeId: null,
    });
  });

  it('leaves a missing title empty so the interface can name it in the active language', async () => {
    const { parseConversationStore } = await freshStoreModule();
    const parsed = parseConversationStore({ version: 1, conversations: { a: { messages: [] } } });
    expect(parsed?.conversations.a.title).toBe('');
  });

  it('stops showing the open chat once Settings clears the history', async () => {
    const { useAppStore } = await freshStoreModule();
    const id = useAppStore.getState().createConversation('m');
    useAppStore.getState().addMessage(id, { id: 'u', role: 'user', content: 'secret', timestamp: 1 });
    expect(useAppStore.getState().messages).toHaveLength(1);

    localStorage.removeItem(CONVERSATIONS_KEY);
    useAppStore.getState().loadConversations();

    expect(useAppStore.getState().activeId).toBeNull();
    expect(useAppStore.getState().messages).toEqual([]);
  });

  it('shows the imported active conversation after an import', async () => {
    const { useAppStore } = await freshStoreModule();
    const id = useAppStore.getState().createConversation('m');
    useAppStore.getState().addMessage(id, { id: 'old', role: 'user', content: 'old', timestamp: 1 });

    localStorage.setItem(CONVERSATIONS_KEY, JSON.stringify({
      version: 1,
      activeId: 'imported',
      conversations: {
        imported: {
          id: 'imported', title: 'Imported', createdAt: 1, updatedAt: 1, model: 'm',
          messages: [{ id: 'new', role: 'user', content: 'new', timestamp: 1 }],
        },
      },
    }));
    useAppStore.getState().loadConversations();

    expect(useAppStore.getState().activeId).toBe('imported');
    expect(useAppStore.getState().messages.map((m) => m.id)).toEqual(['new']);
  });
});

describe('when storage is full', () => {
  it('keeps the session consistent, warns once, and saves again once space frees up', async () => {
    const storage = localStorage as unknown as MemoryStorage;
    const { useAppStore, conversationHistoryJson } = await freshStoreModule();
    const app = () => useAppStore.getState();
    const id = app().createConversation('m');
    app().addMessage(id, { id: 'u1', role: 'user', content: 'first', timestamp: 1 });
    app().addMessage(id, { id: 'a1', role: 'assistant', content: 'first answer', timestamp: 2 });

    storage.full = true;
    // A full storage must not throw here: that would lose the typed message or
    // leave the chat stuck in "Generating", and the next read would return the
    // old history, so the new reply would overwrite the previous answer.
    expect(() => {
      app().addMessage(id, { id: 'u2', role: 'user', content: 'second', timestamp: 3 });
      app().addMessage(id, { id: 'a2', role: 'assistant', content: '', timestamp: 4 });
      app().updateLastAssistant(id, 'second answer');
    }).not.toThrow();

    expect(app().messages.map((m) => [m.id, m.content])).toEqual([
      ['u1', 'first'],
      ['a1', 'first answer'],
      ['u2', 'second'],
      ['a2', 'second answer'],
    ]);
    expect(toastError).toHaveBeenCalledOnce();
    expect(conversationHistoryJson()).toContain('second answer');

    storage.full = false;
    app().updateLastAssistant(id, 'second answer, finished');

    const saved = JSON.parse(localStorage.getItem(CONVERSATIONS_KEY) ?? '{}');
    expect(saved.conversations[id].messages.map((m: { id: string }) => m.id))
      .toEqual(['u1', 'a1', 'u2', 'a2']);
  });
});

describe('undoing a deleted conversation', () => {
  it('puts the conversation and its messages back, and reopens it when it was open', async () => {
    const stored = {
      id: 'c1',
      title: 'Trip plan',
      createdAt: 1,
      updatedAt: 5,
      model: 'm',
      messages: [{ id: 'u', role: 'user', content: 'hi', timestamp: 1 }],
    };
    localStorage.setItem(CONVERSATIONS_KEY, JSON.stringify({
      version: 1,
      activeId: 'c1',
      conversations: { c1: stored, c2: { ...stored, id: 'c2', title: 'Other', updatedAt: 3 } },
    }));

    const { useAppStore } = await freshStoreModule();
    const removed = useAppStore.getState().deleteConversation('c1')!;
    expect(useAppStore.getState().conversations.map((c) => c.id)).toEqual(['c2']);

    useAppStore.getState().restoreConversation(removed, true);

    const state = useAppStore.getState();
    expect(state.conversations.map((c) => c.id)).toEqual(['c1', 'c2']);
    expect(state.activeId).toBe('c1');
    expect(state.messages.map((m) => m.id)).toEqual(['u']);
    // And it survives a reload.
    expect(JSON.parse(localStorage.getItem(CONVERSATIONS_KEY)!).conversations.c1.title).toBe('Trip plan');
  });
});

describe('a tool call that was still running when its answer ended', () => {
  const running = { id: 't1', tool: 'web_search', arguments: '{}', status: 'running' };
  const stored = JSON.stringify({
    version: 1,
    activeId: 'c1',
    conversations: {
      c1: {
        id: 'c1', title: 'Trip', createdAt: 1, updatedAt: 1, model: 'm',
        messages: [
          { id: 'u', role: 'user', content: 'hi', timestamp: 1 },
          { id: 'a', role: 'assistant', content: '', timestamp: 2, toolCalls: [{ ...running, id: 't0', status: 'success' }, running] },
        ],
      },
    },
  });

  it('has failed once the chat is loaded again or imported', async () => {
    localStorage.setItem(CONVERSATIONS_KEY, stored);
    const { useAppStore, parseConversationStore } = await freshStoreModule();

    expect(useAppStore.getState().messages[1].toolCalls?.map((call) => call.status)).toEqual(['success', 'error']);
    const imported = parseConversationStore(JSON.parse(stored))!;
    expect(imported.conversations.c1.messages[1].toolCalls?.map((call) => call.status)).toEqual(['success', 'error']);
  });

  it('keeps running while the answer still streams, also when the person leaves the chat and comes back', async () => {
    localStorage.setItem(CONVERSATIONS_KEY, stored);
    const { useAppStore } = await freshStoreModule();
    const app = () => useAppStore.getState();
    app().attachStreamController(new AbortController());
    app().setStreamState({ conversationId: 'c1', isStreaming: true });

    app().createConversation('m');
    app().selectConversation('c1');
    expect(app().messages[1].toolCalls?.[1].status).toBe('running');

    app().stopStream();
    app().selectConversation('c1');
    expect(app().messages[1].toolCalls?.[1].status).toBe('error');
  });
});

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

let stored: Map<string, string>;

/** The store as a window of this width loads it, with whatever the last one saved. */
async function open(innerWidth: number) {
  vi.resetModules();
  vi.stubGlobal('window', { innerWidth });
  return (await import('./store')).useAppStore;
}

beforeEach(() => {
  stored = new Map();
  vi.stubGlobal('localStorage', {
    getItem: (key: string) => stored.get(key) ?? null,
    setItem: (key: string, value: string) => void stored.set(key, value),
  });
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('the window layout', () => {
  it('starts with the sections open and the system panel closed', async () => {
    const store = await open(1440);

    expect(store.getState().workspaceNavOpen).toBe(true);
    expect(store.getState().systemPanelOpen).toBe(false);
  });

  it('comes back as it was left', async () => {
    const first = await open(1440);
    first.getState().toggleSystemPanel();
    first.getState().toggleWorkspaceNav();

    const next = await open(1440);
    expect(next.getState().systemPanelOpen).toBe(true);
    expect(next.getState().workspaceNavOpen).toBe(false);
  });

  it('keeps the system panel closed in a small window without forgetting it', async () => {
    (await open(1440)).getState().toggleSystemPanel();

    const small = await open(900);
    expect(small.getState().systemPanelOpen).toBe(false);
    small.getState().toggleWorkspaceNav();

    expect((await open(1440)).getState().systemPanelOpen).toBe(true);
  });

  it('starts fresh when the stored layout is damaged', async () => {
    stored.set('alp-layout', '{');

    expect((await open(1440)).getState().workspaceNavOpen).toBe(true);
  });
});

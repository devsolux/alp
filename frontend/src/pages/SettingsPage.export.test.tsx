import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { mount } from '@/test/mount';

const invoke = vi.hoisted(() => vi.fn());
const toast = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn() }));
vi.mock('@tauri-apps/api/core', () => ({ invoke }));
vi.mock('sonner', () => ({ toast }));
// The sections that ask the server for their values have tests of their own.
vi.mock('@/hooks/useServerSettings', () => ({
  useServerSettings: () => ({ load: { kind: 'loading' }, restartRequired: [], save: vi.fn() }),
}));

const history = {
  version: 1,
  activeId: 'c1',
  conversations: {
    c1: {
      id: 'c1', title: 'Trip', createdAt: 1, updatedAt: 2, model: 'm',
      messages: [{ id: 'u', role: 'user', content: 'Plan a trip', timestamp: 1 }],
    },
  },
};

beforeEach(() => {
  vi.stubGlobal('localStorage', {
    getItem: (key: string) => (key === 'alp-conversations' ? JSON.stringify(history) : null),
    setItem: () => {},
  });
  vi.stubGlobal('window', { __TAURI_INTERNALS__: {}, location: { hash: '' }, addEventListener: () => {} });
  vi.stubGlobal('fetch', vi.fn(async () => new Response('{}', { status: 503 })));
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.clearAllMocks();
});

/** Presses Export in the desktop app, whose Save dialog answers `dialog`. */
async function exportWith(dialog: () => Promise<boolean>) {
  invoke.mockImplementation(async (command: string) => (command === 'save_text_file' ? dialog() : undefined));
  vi.resetModules();
  const { SettingsPage } = await import('./SettingsPage');
  await mount(<SettingsPage />).press('Export');
  return invoke.mock.calls.find(([command]) => command === 'save_text_file')?.[1] as
    { fileName: string; contents: string } | undefined;
}

describe('exporting the conversations in the desktop app', () => {
  it('saves the history through the Save dialog, as the webview ignores download links', async () => {
    const saved = await exportWith(async () => true);

    expect(saved?.fileName).toMatch(/^alp-export-\d{4}-\d{2}-\d{2}\.json$/);
    expect(JSON.parse(saved!.contents).conversations.c1.messages[0].content).toBe('Plan a trip');
    expect(toast.success).toHaveBeenCalledWith(`Saved ${saved!.fileName}`);
  });

  it('says nothing when the person cancels the dialog', async () => {
    await exportWith(async () => false);

    expect(toast.success).not.toHaveBeenCalled();
    expect(toast.error).not.toHaveBeenCalled();
  });

  it('says why the file could not be saved', async () => {
    await exportWith(() => Promise.reject('The disk is full.'));

    expect(toast.error).toHaveBeenCalledWith('Couldn’t export the conversations', { description: 'The disk is full.' });
    expect(toast.success).not.toHaveBeenCalled();
  });
});

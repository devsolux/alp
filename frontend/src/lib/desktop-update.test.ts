import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { DesktopUpdate, DesktopUpdateProgress } from './api';

const mocks = vi.hoisted(() => ({
  check: vi.fn(),
  install: vi.fn(),
  relaunch: vi.fn(),
}));
vi.mock('./api', () => ({
  checkForDesktopUpdate: mocks.check,
  installDesktopUpdate: mocks.install,
  relaunchDesktopApp: mocks.relaunch,
}));

import { isAutoUpdateDisabled, setAutoUpdateDisabled, useDesktopUpdate } from './desktop-update';

const v101: DesktopUpdate = { version: '1.0.1', currentVersion: '1.0.0', notes: null };
const v102: DesktopUpdate = { version: '1.0.2', currentVersion: '1.0.0', notes: null };

beforeEach(() => {
  vi.clearAllMocks();
  useDesktopUpdate.setState({ phase: 'idle', update: null, progress: null, error: null, dismissed: false });
});

describe('desktop update flow', () => {
  it('offers what the check found, and nothing when the app is current', async () => {
    mocks.check.mockResolvedValueOnce(v101);
    await useDesktopUpdate.getState().check();
    expect(useDesktopUpdate.getState()).toMatchObject({ phase: 'available', update: v101 });

    mocks.check.mockResolvedValueOnce(null);
    await useDesktopUpdate.getState().check();
    expect(useDesktopUpdate.getState()).toMatchObject({ phase: 'idle', update: null });
  });

  it('keeps an install that started while a check was running', async () => {
    mocks.check.mockResolvedValueOnce(v101);
    await useDesktopUpdate.getState().check();

    let answer!: (update: DesktopUpdate | null) => void;
    mocks.check.mockReturnValueOnce(new Promise((resolve) => { answer = resolve; }));
    const check = useDesktopUpdate.getState().check();
    mocks.install.mockReturnValue(new Promise(() => {}));
    void useDesktopUpdate.getState().install();
    answer(v102);

    await expect(check).resolves.toEqual(v101);
    expect(useDesktopUpdate.getState()).toMatchObject({ phase: 'downloading', update: v101 });
    void useDesktopUpdate.getState().install();
    expect(mocks.install).toHaveBeenCalledOnce();
  });

  it('lets a failed check reject so Settings can say so', async () => {
    mocks.check.mockRejectedValueOnce(new Error('offline'));
    await expect(useDesktopUpdate.getState().check()).rejects.toThrow('offline');
    expect(useDesktopUpdate.getState().phase).toBe('idle');
  });

  it('keeps "Later" for the same version and offers a newer one again', async () => {
    mocks.check.mockResolvedValue(v101);
    await useDesktopUpdate.getState().check();
    useDesktopUpdate.getState().dismiss();
    await useDesktopUpdate.getState().check();
    expect(useDesktopUpdate.getState().dismissed).toBe(true);

    mocks.check.mockResolvedValue(v102);
    await useDesktopUpdate.getState().check();
    expect(useDesktopUpdate.getState()).toMatchObject({ update: v102, dismissed: false });
  });

  it('reports download progress and ends ready to relaunch', async () => {
    mocks.check.mockResolvedValueOnce(v101);
    await useDesktopUpdate.getState().check();
    const seen: Array<number | null> = [];
    mocks.install.mockImplementationOnce(async (onProgress: (p: DesktopUpdateProgress) => void) => {
      onProgress({ event: 'started', data: { contentLength: 200 } });
      onProgress({ event: 'progress', data: { chunkLength: 50 } });
      seen.push(useDesktopUpdate.getState().progress);
      onProgress({ event: 'progress', data: { chunkLength: 150 } });
      seen.push(useDesktopUpdate.getState().progress);
      onProgress({ event: 'finished' });
    });

    await useDesktopUpdate.getState().install();
    expect(seen).toEqual([25, 100]);
    expect(useDesktopUpdate.getState()).toMatchObject({ phase: 'ready', progress: 100 });
  });

  it('does not replace an update that is downloading or installed', async () => {
    useDesktopUpdate.setState({ phase: 'ready', update: v101 });
    mocks.check.mockResolvedValue(v102);
    await expect(useDesktopUpdate.getState().check()).resolves.toEqual(v101);
    expect(mocks.check).not.toHaveBeenCalled();
  });

  it('shows an install failure until dismissed', async () => {
    useDesktopUpdate.setState({ phase: 'available', update: v101 });
    mocks.install.mockRejectedValueOnce(new Error('The update could not be installed.'));
    await useDesktopUpdate.getState().install();
    expect(useDesktopUpdate.getState()).toMatchObject({
      phase: 'error',
      error: 'The update could not be installed.',
    });

    useDesktopUpdate.getState().dismiss();
    expect(useDesktopUpdate.getState()).toMatchObject({ phase: 'idle', update: null, error: null });
  });

  it('installs only an update on offer', async () => {
    await useDesktopUpdate.getState().install();
    expect(mocks.install).not.toHaveBeenCalled();
  });
});

describe('automatic checks setting', () => {
  it('round-trips through localStorage', () => {
    const store = new Map<string, string>();
    vi.stubGlobal('localStorage', {
      getItem: (k: string) => store.get(k) ?? null,
      setItem: (k: string, v: string) => store.set(k, v),
      removeItem: (k: string) => store.delete(k),
    });
    try {
      expect(isAutoUpdateDisabled()).toBe(false);
      setAutoUpdateDisabled(true);
      expect(isAutoUpdateDisabled()).toBe(true);
      setAutoUpdateDisabled(false);
      expect(isAutoUpdateDisabled()).toBe(false);
    } finally {
      vi.unstubAllGlobals();
    }
  });
});

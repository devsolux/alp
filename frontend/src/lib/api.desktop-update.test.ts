import { afterEach, describe, expect, it, vi } from 'vitest';

// The desktop shell owns the update policy (stable releases newer than the running app). The
// webview only reaches it through these two commands, with no endpoint, proxy or target.

class FakeChannel<T> {
  onmessage: (message: T) => void = () => {};
}

async function freshApi(invoke: ReturnType<typeof vi.fn>) {
  vi.resetModules();
  vi.doMock('@tauri-apps/api/core', () => ({ invoke, Channel: FakeChannel }));
  vi.stubGlobal('window', { __TAURI_INTERNALS__: {} });
  return await import('./api');
}

afterEach(() => {
  vi.doUnmock('@tauri-apps/api/core');
  vi.unstubAllGlobals();
  vi.resetModules();
});

describe('desktop update commands', () => {
  it('checks through the narrow command with no arguments', async () => {
    const update = { version: '1.0.1', currentVersion: '1.0.0', notes: null };
    const invoke = vi.fn().mockResolvedValue(update);
    const { checkForDesktopUpdate } = await freshApi(invoke);

    await expect(checkForDesktopUpdate()).resolves.toEqual(update);
    expect(invoke).toHaveBeenCalledWith('check_for_update');
  });

  it('surfaces the shell message when a check fails', async () => {
    const invoke = vi.fn().mockRejectedValue('Could not check for updates.');
    const { checkForDesktopUpdate } = await freshApi(invoke);

    await expect(checkForDesktopUpdate()).rejects.toThrow('Could not check for updates.');
  });

  it('installs with a progress channel and forwards its events', async () => {
    const events: unknown[] = [];
    const invoke = vi.fn().mockImplementation(async (_cmd: string, args: { onEvent: FakeChannel<unknown> }) => {
      args.onEvent.onmessage({ event: 'started', data: { contentLength: 10 } });
      args.onEvent.onmessage({ event: 'finished' });
    });
    const { installDesktopUpdate } = await freshApi(invoke);

    await installDesktopUpdate((event) => events.push(event));
    expect(invoke).toHaveBeenCalledWith('install_update', { onEvent: expect.any(FakeChannel) });
    expect(events).toEqual([
      { event: 'started', data: { contentLength: 10 } },
      { event: 'finished' },
    ]);
  });

  it('does nothing outside the desktop app', async () => {
    vi.resetModules();
    vi.stubGlobal('window', {});
    const { checkForDesktopUpdate, installDesktopUpdate } = await import('./api');

    await expect(checkForDesktopUpdate()).resolves.toBeNull();
    await expect(installDesktopUpdate()).rejects.toThrow('desktop app only');
  });
});

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

// About gets everything from the installed app. It never asks a server.

const fetchMock = vi.fn<typeof fetch>();
const invoke = vi.fn();
const stop = vi.fn();
const listen = vi.fn<(event: string, handler: (event: unknown) => void) => Promise<() => void>>();

beforeEach(() => {
  vi.resetModules();
  fetchMock.mockReset();
  invoke.mockReset();
  stop.mockReset();
  listen.mockReset().mockResolvedValue(stop);
  vi.stubGlobal('fetch', fetchMock);
  vi.doMock('@tauri-apps/api/core', () => ({ invoke }));
  vi.doMock('@tauri-apps/api/event', () => ({ listen }));
});

afterEach(() => {
  vi.doUnmock('@tauri-apps/api/core');
  vi.doUnmock('@tauri-apps/api/event');
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const desktop = () => vi.stubGlobal('window', { __TAURI_INTERNALS__: {} });

describe('fetchAboutInfo', () => {
  it('reads the running app and makes no request', async () => {
    desktop();
    const info = { name: 'ALP', version: '1.9.0', date: null, notes: null };
    invoke.mockResolvedValue(info);
    const { fetchAboutInfo } = await import('./api');

    await expect(fetchAboutInfo()).resolves.toEqual(info);
    expect(invoke.mock.calls).toEqual([['about_info']]);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it('is only there in the desktop app', async () => {
    const { fetchAboutInfo } = await import('./api');

    await expect(fetchAboutInfo()).rejects.toThrow('About needs the desktop app.');
    expect(invoke).not.toHaveBeenCalled();
  });
});

describe('onAboutRequest', () => {
  it('passes on every choice of the menu item until it is stopped', async () => {
    desktop();
    const open = vi.fn();
    const { onAboutRequest } = await import('./api');

    const unsubscribe = onAboutRequest(open);
    await vi.waitFor(() => expect(listen).toHaveBeenCalledWith('open-about', expect.any(Function)));
    listen.mock.calls[0][1]({});
    listen.mock.calls[0][1]({});
    expect(open.mock.calls).toEqual([[], []]);

    unsubscribe();
    await vi.waitFor(() => expect(stop).toHaveBeenCalledOnce());
  });

  it('listens to nothing in the browser', async () => {
    const { onAboutRequest } = await import('./api');

    onAboutRequest(vi.fn())();
    expect(listen).not.toHaveBeenCalled();
  });

  it('reports a listener that could not be set up', async () => {
    desktop();
    listen.mockRejectedValue('denied');
    const error = vi.spyOn(console, 'error').mockImplementation(() => {});
    const { onAboutRequest } = await import('./api');

    onAboutRequest(vi.fn())();
    await vi.waitFor(() => expect(error).toHaveBeenCalledOnce());
  });
});

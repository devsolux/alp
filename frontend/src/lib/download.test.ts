import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const invoke = vi.fn();
vi.mock('@tauri-apps/api/core', () => ({ invoke }));

beforeEach(() => {
  vi.resetModules();
  invoke.mockReset();
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  vi.useRealTimers();
});

describe('saveTextFile', () => {
  it('uses the desktop Save dialog in the app, never a download link', async () => {
    const createElement = vi.fn();
    vi.stubGlobal('window', { __TAURI_INTERNALS__: {} });
    vi.stubGlobal('document', { createElement });
    invoke.mockResolvedValue(true);
    const { saveTextFile } = await import('./download');

    await expect(saveTextFile('Launch.toml', 'format = "alp-team"')).resolves.toBe(true);

    expect(invoke).toHaveBeenCalledWith('save_text_file', { fileName: 'Launch.toml', contents: 'format = "alp-team"' });
    expect(createElement).not.toHaveBeenCalled();
  });

  it('reports a cancelled Save dialog as not saved', async () => {
    vi.stubGlobal('window', { __TAURI_INTERNALS__: {} });
    invoke.mockResolvedValue(false);
    const { saveTextFile } = await import('./download');
    await expect(saveTextFile('Launch.toml', '')).resolves.toBe(false);
  });

  it('downloads through a link in the browser and frees the file afterwards', async () => {
    vi.useFakeTimers();
    const link = { href: '', download: '', rel: '', click: vi.fn(), remove: vi.fn() };
    const appendChild = vi.fn();
    vi.stubGlobal('document', { createElement: vi.fn(() => link), body: { appendChild } });
    vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:team');
    const revokeObjectURL = vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {});
    const { saveTextFile } = await import('./download');

    await expect(saveTextFile('Launch.toml', 'format = "alp-team"')).resolves.toBe(true);

    expect(invoke).not.toHaveBeenCalled();
    expect(link).toMatchObject({ href: 'blob:team', download: 'Launch.toml' });
    expect(link.click).toHaveBeenCalledOnce();
    expect(link.remove).toHaveBeenCalledOnce();
    expect(revokeObjectURL).not.toHaveBeenCalled();
    vi.runAllTimers();
    expect(revokeObjectURL).toHaveBeenCalledWith('blob:team');
  });
});

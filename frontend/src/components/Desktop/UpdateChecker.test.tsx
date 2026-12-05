import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it, vi } from 'vitest';

// Zustand renders its initial state on the server, so feed the banner a plain
// state object instead of the real store.
const state = vi.hoisted(() => ({
  current: {} as Record<string, unknown>,
}));

vi.mock('../../lib/desktop-update', () => ({
  UPDATE_CHECK_INTERVAL_MS: 1_800_000,
  isAutoUpdateDisabled: () => false,
  setAutoUpdateDisabled: () => {},
  useDesktopUpdate: (select: (s: Record<string, unknown>) => unknown) => select(state.current),
}));

import { UpdateChecker } from './UpdateChecker';

function render(overrides: Record<string, unknown>) {
  state.current = {
    phase: 'idle',
    update: null,
    progress: null,
    error: null,
    dismissed: false,
    install: vi.fn(),
    relaunch: vi.fn(),
    dismiss: vi.fn(),
    ...overrides,
  };
  return renderToStaticMarkup(<UpdateChecker />);
}

describe('UpdateChecker banner', () => {
  it('renders nothing while idle', () => {
    expect(render({ phase: 'idle' })).toBe('');
  });

  it('offers the update with named actions and theme colours only', () => {
    const html = render({ phase: 'available', update: { version: '1.0.1' } });

    expect(html).toContain('role="status"');
    expect(html).toContain('1.0.1');
    expect(html).toContain('>Download and Install</button>');
    expect(html).toContain('>Later</button>');
    expect(html).toContain('>Turn Off Automatic Checks</button>');
    expect(html).not.toMatch(/#[0-9a-fA-F]{3,8}\b|rgba?\(/);
    expect(html).not.toMatch(/style="[^"]*(color|background)/);
  });

  it('reports download progress through a progress bar', () => {
    const html = render({ phase: 'downloading', progress: 42 });

    expect(html).toMatch(/role="progressbar"[^>]*aria-valuenow="42"/);
    expect(html).toContain('Downloading the update…');
  });

  it('shows what went wrong when the update fails', () => {
    const html = render({ phase: 'error', error: 'Restart ALP to finish the update.' });

    expect(html).toContain('Couldn’t finish the update. Restart ALP to finish the update.');
    expect(html).toContain('text-danger');
  });

  it('reports a failure in one sentence, with or without a reason', () => {
    expect(render({ phase: 'error', error: 'Could not install the update' }))
      .toContain('>Couldn’t finish the update. Could not install the update</span>');
    expect(render({ phase: 'error', error: null })).toContain('>Couldn’t finish the update.</span>');
  });

  it('stays hidden after the user chose Later', () => {
    expect(render({ phase: 'available', update: { version: '1.0.1' }, dismissed: true })).toBe('');
  });
});

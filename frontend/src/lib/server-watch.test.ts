import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { getSetupStatus, type SetupStatus } from '@/lib/api';
import { watchDesktopServer } from './server-watch';

vi.mock('@/lib/api', () => ({ getSetupStatus: vi.fn() }));

const ready = { phase: 'ready', server_ready: true, error: null } as SetupStatus;
const ended = {
  ...ready,
  phase: 'server',
  server_ready: false,
  error: 'The ALP server stopped unexpectedly.',
  error_code: 'server_stopped',
} as SetupStatus;

const shell = vi.mocked(getSetupStatus);

beforeEach(() => {
  vi.useFakeTimers();
  shell.mockReset();
});
afterEach(() => {
  vi.useRealTimers();
});

describe('watchDesktopServer', () => {
  it('reports once that the server ended, then stops asking', async () => {
    shell.mockResolvedValue(ready);
    const onEnded = vi.fn();
    watchDesktopServer(onEnded);
    await vi.advanceTimersByTimeAsync(10_000);
    expect(onEnded).not.toHaveBeenCalled();

    shell.mockResolvedValue(ended);
    await vi.advanceTimersByTimeAsync(10_000);
    expect(onEnded).toHaveBeenCalledTimes(1);

    const asked = shell.mock.calls.length;
    await vi.advanceTimersByTimeAsync(10_000);
    expect(shell).toHaveBeenCalledTimes(asked);
  });

  it.each([
    ['the shell gives no answer', null],
    ['the server is being started again', { ...ended, phase: 'starting', error: null } as SetupStatus],
  ])('keeps the app open while %s', async (_case, status) => {
    shell.mockResolvedValue(status);
    const onEnded = vi.fn();
    watchDesktopServer(onEnded);
    await vi.advanceTimersByTimeAsync(10_000);
    expect(onEnded).not.toHaveBeenCalled();
  });

  it('ignores an answer that arrives after it was stopped', async () => {
    let answer = (_status: SetupStatus) => {};
    shell.mockReturnValue(new Promise((resolve) => { answer = resolve; }));
    const onEnded = vi.fn();
    const stop = watchDesktopServer(onEnded);
    await vi.advanceTimersByTimeAsync(2_000);
    stop();
    answer(ended);
    await vi.advanceTimersByTimeAsync(10_000);
    expect(onEnded).not.toHaveBeenCalled();
    expect(shell).toHaveBeenCalledTimes(1);
  });
});

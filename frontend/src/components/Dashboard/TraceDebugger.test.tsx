import { beforeEach, describe, expect, it, vi } from 'vitest';

const api = vi.hoisted(() => ({ fetchTraces: vi.fn() }));
vi.mock('@/lib/api', () => api);

import { loadTraces, TRACES_LOAD_ERROR } from './TraceDebugger';

beforeEach(() => {
  api.fetchTraces.mockReset();
});

describe('Trace Debugger loading', () => {
  it('loads the 50 most recent traces through the API client', async () => {
    const traces = [{ id: 't1', query: 'hello', steps: [], created_at: null }];
    api.fetchTraces.mockResolvedValue(traces);

    await expect(loadTraces()).resolves.toEqual({ traces, error: null });
    expect(api.fetchTraces).toHaveBeenCalledWith(50);
  });

  it('turns a failure into a message that says what to do', async () => {
    api.fetchTraces.mockRejectedValue(new Error('Failed: 401'));

    await expect(loadTraces()).resolves.toEqual({ traces: [], error: TRACES_LOAD_ERROR });
    expect(TRACES_LOAD_ERROR).toMatch(/Check that the ALP server is running/);
  });
});

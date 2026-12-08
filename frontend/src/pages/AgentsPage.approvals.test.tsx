import { describe, expect, it, vi } from 'vitest';

vi.mock('sonner', () => ({ toast: { error: vi.fn(), success: vi.fn() } }));
vi.mock('@/lib/store', () => ({ useAppStore: vi.fn() }));

import {
  liveItemsWithApproval,
  liveItemsWithDecision,
  liveItemsWithToolEnd,
  liveItemsWithToolStart,
  runStartError,
  type LiveItem,
} from './AgentsPage';
import { ApiError } from '@/lib/api';
import { translator } from '@/lib/locale';
import type { ToolApproval } from '@/types';

const en = translator('en');

const approval = (extra: Partial<ToolApproval> = {}): ToolApproval => ({
  id: 'ap1',
  tool: 'gmail_send',
  target: 'connector:gmail/send',
  effect: 'send',
  reason: 'Sends an email for you',
  description: '',
  preview: {},
  deadline: 0,
  runId: 'run-1',
  status: 'pending',
  ...extra,
});

const statuses = (items: LiveItem[]) =>
  items.map((item) => (item.kind === 'tool' ? `${item.id}:${item.tool.status}` : item.id));

describe('the agent run stream', () => {
  it('ends the call with the same call id when two calls of one tool run at once', () => {
    let items: LiveItem[] = [];
    items = liveItemsWithToolStart(items, { tool: 'web_search', callId: 'c1', arguments: '{"q":"a"}' }, 't1');
    items = liveItemsWithToolStart(items, { tool: 'web_search', callId: 'c2', arguments: '{"q":"b"}' }, 't2');
    items = liveItemsWithToolEnd(items, { tool: 'web_search', callId: 'c2', success: false, result: 'boom' });
    expect(statuses(items)).toEqual(['t1:running', 't2:error']);
    items = liveItemsWithToolEnd(items, { tool: 'web_search', callId: 'c1', success: true, latency: 12 });
    expect(statuses(items)).toEqual(['t1:success', 't2:error']);
    expect(items[0].kind === 'tool' && items[0].tool.latency).toBe(12);
  });

  it('ends the oldest running call of that tool when the stream sends no call id', () => {
    let items: LiveItem[] = [{ kind: 'note', id: 'n1', label: 'Run started' }];
    items = liveItemsWithToolStart(items, { tool: 'read_file', arguments: '{}' }, 't1');
    items = liveItemsWithToolStart(items, { tool: 'read_file', arguments: '{}' }, 't2');
    items = liveItemsWithToolEnd(items, { tool: 'read_file', success: true, result: 'ok' });
    expect(statuses(items)).toEqual(['n1', 't1:success', 't2:running']);
  });

  it('leaves the list alone when no running call matches', () => {
    const items = liveItemsWithToolStart([], { tool: 'read_file', arguments: '{}' }, 't1');
    expect(liveItemsWithToolEnd(items, { tool: 'write_file', success: true })).toEqual(items);
  });

  it('shows an approval request once and puts it in its final state', () => {
    let items: LiveItem[] = liveItemsWithToolStart([], { tool: 'gmail_send', callId: 'c1', arguments: '{}' }, 't1');
    items = liveItemsWithApproval(items, approval());
    items = liveItemsWithApproval(items, approval({ reason: 'again' }));
    expect(items.filter((item) => item.kind === 'approval')).toHaveLength(1);

    items = liveItemsWithDecision(items, { approvalId: 'ap1', tool: 'gmail_send', status: 'denied' });
    const card = items.find((item) => item.kind === 'approval');
    expect(card?.kind === 'approval' && card.approval).toMatchObject({ reason: 'again', status: 'denied' });
  });

  it('ignores a decision for another request', () => {
    const items = liveItemsWithApproval([], approval());
    const next = liveItemsWithDecision(items, { approvalId: 'other', tool: 't', status: 'claimed' });
    expect(next[0].kind === 'approval' && next[0].approval.status).toBe('pending');
  });

  it('says the agent is busy when a run is already going', () => {
    expect(runStartError(new ApiError('Agent is already running', { status: 409 }), en))
      .toBe('The agent is already running. Wait for it to finish, then ask again.');
    expect(runStartError(new TypeError('Failed to fetch'), en))
      .toBe('Couldn’t start the run. Check that the ALP server is running, then ask again.');
  });
});

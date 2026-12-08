import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it, vi } from 'vitest';

vi.mock('sonner', () => ({ toast: { error: vi.fn(), success: vi.fn() } }));
vi.mock('@/lib/store', () => ({ useAppStore: vi.fn() }));

import { ApprovalBellItem, approvalBellEntry } from './ApprovalBell';
import type { PendingApproval } from '@/lib/api';

const action = (extra: Partial<PendingApproval> = {}): PendingApproval => ({
  id: 'ap1',
  kind: 'interactive',
  action_type: 'tool_call',
  description: 'Run gmail_send',
  permission_key: 'connector:gmail/send',
  tier: 'high',
  status: 'pending',
  created_at: new Date().toISOString(),
  expires_at: new Date(Date.now() + 300_000).toISOString(),
  decision_at: null,
  target: 'connector:gmail/send',
  effect: 'send',
  run_id: 'run-1',
  preview: { tool: 'gmail_send', reason: 'Sends an email for you', arguments: { to: 'bob@example.com', body: '[redacted]' } },
  ...extra,
});

const proactive = action({
  kind: 'proactive',
  action_type: 'send_digest',
  description: 'Send the morning digest',
  tier: 'medium',
  effect: '',
  target: '',
  preview: {},
  payload: { channel: 'email' },
});

function render(a: PendingApproval, expanded = false) {
  return renderToStaticMarkup(
    <ApprovalBellItem action={a} detailsId="details-1" expanded={expanded} busy={false} onToggle={vi.fn()} onDecide={vi.fn()} />,
  );
}

describe('approvalBellEntry', () => {
  it('names the tool and the reason of a live chat run’s request', () => {
    expect(approvalBellEntry(action())).toEqual({
      title: 'gmail_send',
      live: true,
      text: 'Sends an email for you',
      details: [{ key: 'to', value: 'bob@example.com' }, { key: 'body', value: '[redacted]' }],
      plan: null,
    });
  });

  it('falls back to the target and the description', () => {
    expect(approvalBellEntry(action({ preview: {} }))).toEqual({
      title: 'connector:gmail/send', live: true, text: 'Run gmail_send', details: null, plan: null,
    });
  });

  it('keeps proactive actions as they were', () => {
    expect(approvalBellEntry(proactive)).toEqual({
      title: 'send_digest',
      live: false,
      text: 'Send the morning digest',
      details: [{ key: '', value: '{\n  "channel": "email"\n}' }],
      plan: null,
    });
  });

  it('reads the plan of an agent change from the preview', () => {
    const plan = { summary: 'Grant Files to Scout', changes: ['Grant MCP server Files'], warnings: ['Files is not connected'] };
    expect(approvalBellEntry(action({ preview: { tool: 'agent_grants', plan } })).plan).toEqual(plan);
  });
});

describe('ApprovalBellItem', () => {
  it('marks a request from a live chat run and shows its effect', () => {
    const html = render(action());
    expect(html).toContain('From a live chat run');
    expect(html).toContain('Sends on your behalf');
    expect(html).not.toContain('High risk');
    expect(html).toMatch(/<button[^>]*aria-label="Approve gmail_send"/);
    expect(html).toMatch(/<button[^>]*aria-label="Deny gmail_send"/);
  });

  it('lists the redacted arguments when expanded', () => {
    const html = render(action(), true);
    expect(html).toContain('aria-expanded="true" aria-controls="details-1"');
    expect(html).toMatch(/<dl id="details-1"[^>]*>.*<dt[^>]*>body<\/dt><dd[^>]*>\[redacted\]<\/dd>/);
  });

  it('shows the plan of an agent change as plain text', () => {
    const html = render(action({
      preview: {
        tool: 'agent_grants',
        plan: { summary: 'Grant Files to Scout', changes: ['Grant MCP server Files', '<b>x</b>'], warnings: ['Files is not connected'] },
      },
    }));
    expect(html).toContain('What will change');
    expect(html).toContain('Grant Files to Scout');
    expect(html).toMatch(/<ul aria-label="Changes"[^>]*>.*Grant MCP server Files/);
    expect(html).toMatch(/<ul aria-label="Warnings"[^>]*>.*Files is not connected/);
    expect(html).toContain('&lt;b&gt;x&lt;/b&gt;');
    expect(html).not.toContain('<b>x</b>');
  });

  it('shows a proactive action without the live badge', () => {
    const html = render(proactive, true);
    expect(html).not.toContain('From a live chat run');
    expect(html).toContain('Medium risk');
    expect(html).toMatch(/<pre id="details-1"/);
    expect(html).toMatch(/<button[^>]*aria-label="Approve send_digest"/);
  });
});

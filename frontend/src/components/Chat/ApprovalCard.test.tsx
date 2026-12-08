import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('sonner', () => ({ toast: { error: vi.fn() } }));
vi.mock('@/lib/store', () => ({ useAppStore: vi.fn() }));

import {
  ApprovalCard,
  ApprovalCardView,
  approvalCardDisplay,
  submitApprovalDecision,
  type ApprovalFeedback,
} from './ApprovalCard';
import { translator } from '@/lib/locale';
import type { ToolApproval, ToolApprovalStatus } from '@/types';

const en = translator('en');
const NOW = 1_000_000;

const approval = (extra: Partial<ToolApproval> = {}): ToolApproval => ({
  id: 'ap1',
  tool: 'gmail_send',
  target: 'connector:gmail/send',
  effect: 'send',
  service: 'gmail',
  reason: 'Sends an email for you',
  description: 'Run gmail_send',
  preview: { to: 'bob@example.com', password: '[redacted]' },
  deadline: NOW + 245_000,
  runId: 'run-1',
  status: 'pending',
  ...extra,
});

const idle: ApprovalFeedback = { kind: 'idle' };

function render(a: ToolApproval, { live = true, now = NOW, feedback = idle, announcement = '' } = {}) {
  const display = approvalCardDisplay(a, { live, now, feedback }, en);
  return renderToStaticMarkup(
    <ApprovalCardView approval={a} display={display} feedback={feedback} announcement={announcement} onDecide={vi.fn()} />,
  );
}

describe('approval card states', () => {
  it('offers Approve and Deny with the time left while the run waits', () => {
    expect(approvalCardDisplay(approval(), { live: true, now: NOW, feedback: idle }, en)).toEqual({
      canDecide: true, statusText: '', tone: 'pending', remainingMs: 245_000,
    });
  });

  it('shows the countdown, effect, reason and redacted arguments', () => {
    const html = render(approval());
    expect(html).toContain('gmail_send needs your approval');
    expect(html).toContain('Sends on your behalf');
    expect(html).toContain('Sends an email for you');
    expect(html).toMatch(/<dt[^>]*>to<\/dt><dd[^>]*>bob@example.com<\/dd>/);
    expect(html).toMatch(/<dt[^>]*>password<\/dt><dd[^>]*>\[redacted\]<\/dd>/);
    expect(html).toMatch(/role="timer"[^>]*>.*Expires in 4:05<\/span>/);
    // The generic "Run <tool>" description adds nothing to the title.
    expect(html).not.toContain('Run gmail_send');
  });

  it('names the tool in the buttons and labels the card for assistive technology', () => {
    const html = render(approval());
    expect(html).toMatch(/<button[^>]*aria-label="Deny gmail_send"[^>]*>/);
    expect(html).toMatch(/<button[^>]*aria-label="Approve gmail_send"[^>]*>/);
    const titleId = html.match(/<span id="([^"]+)"[^>]*>gmail_send needs your approval/)?.[1];
    expect(titleId).toBeTruthy();
    expect(html).toContain(`role="group" aria-labelledby="${titleId}"`);
    expect(html).toContain('role="status"');
  });

  it('keeps the global focus ring on its buttons', () => {
    const buttons = render(approval()).match(/<button[^>]*>/g) ?? [];
    expect(buttons).toHaveLength(2);
    for (const button of buttons) expect(button).toContain('focus-visible:ring-2');
  });

  it('disables both buttons but keeps them focusable while the decision is sent', () => {
    const html = render(approval(), { feedback: { kind: 'sending', approve: true } });
    const buttons = html.match(/<button[^>]*>/g) ?? [];
    expect(buttons).toHaveLength(2);
    for (const button of buttons) {
      expect(button).toContain('aria-disabled="true"');
      expect(button).not.toMatch(/\sdisabled=""/);
    }
  });

  it.each([
    ['claimed', 'Approved. ALP is running it now.', 'positive'],
    ['executed', 'Approved and done.', 'positive'],
    ['failed', 'Approved, but the action failed.', 'danger'],
    ['unknown', 'Approved, but ALP couldn’t confirm that it finished. Check the result before you try again.', 'caution'],
    ['denied', 'Denied. Nothing was changed.', 'neutral'],
    ['expired', 'No decision in time, so it didn’t run. Nothing was changed.', 'neutral'],
    ['cancelled', 'The run stopped before a decision, so it didn’t run. Nothing was changed.', 'neutral'],
    ['conflict', 'Not run: the tool changed while it waited for you. Nothing was changed.', 'caution'],
    ['busy', 'Not run: too many requests were waiting for approval. Try again in a moment.', 'caution'],
    ['ended', 'This request has ended.', 'neutral'],
  ] as const)('says what %s means and offers no buttons', (status, text, tone) => {
    const a = approval({ status: status as ToolApprovalStatus });
    expect(approvalCardDisplay(a, { live: true, now: NOW, feedback: idle }, en)).toEqual({
      canDecide: false, statusText: text, tone, remainingMs: null,
    });
    const html = render(a);
    expect(html).toContain(text);
    expect(html).not.toContain('<button');
    expect(html).not.toContain('role="timer"');
  });

  it('can no longer be decided once its run’s stream has closed', () => {
    const display = approvalCardDisplay(approval(), { live: false, now: NOW, feedback: idle }, en);
    expect(display).toMatchObject({ canDecide: false, statusText: 'The run ended before you decided, so it didn’t run. Nothing was changed.' });
  });

  it('stops offering a decision when the time is up, before the server says so', () => {
    const display = approvalCardDisplay(approval(), { live: true, now: NOW + 245_000, feedback: idle }, en);
    expect(display).toMatchObject({ canDecide: false, statusText: 'No decision in time, so it didn’t run. Nothing was changed.' });
  });

  it('has no countdown when the event named no expiry', () => {
    expect(approvalCardDisplay(approval({ deadline: 0 }), { live: true, now: NOW, feedback: idle }, en))
      .toMatchObject({ canDecide: true, remainingMs: null });
  });

  it('waits for the run after the decision is sent', () => {
    expect(approvalCardDisplay(approval(), { live: true, now: NOW, feedback: { kind: 'sent', approve: true } }, en))
      .toMatchObject({ canDecide: false, statusText: 'You approved it. Waiting for ALP to run it…' });
    expect(approvalCardDisplay(approval(), { live: true, now: NOW, feedback: { kind: 'sent', approve: false } }, en))
      .toMatchObject({ canDecide: false, statusText: 'You denied it. Waiting for ALP to confirm…' });
  });

  // Regression: a decision the server accepted was shown as "No decision in
  // time" when the countdown ran out before the decision event arrived.
  it('keeps waiting for the outcome after the countdown runs out', () => {
    expect(approvalCardDisplay(approval(), { live: true, now: NOW + 300_000, feedback: { kind: 'sent', approve: true } }, en))
      .toMatchObject({ canDecide: false, statusText: 'You approved it. Waiting for ALP to run it…', remainingMs: null });
  });

  // Regression: a decision the server accepted was shown as "The run ended
  // before you decided… Nothing was changed" when the stream closed before
  // the decision event arrived.
  it('does not claim nothing changed when the stream closed after an approval', () => {
    expect(approvalCardDisplay(approval(), { live: false, now: NOW, feedback: { kind: 'sent', approve: true } }, en)).toEqual({
      canDecide: false,
      statusText: 'Approved, but ALP couldn’t confirm that it finished. Check the result before you try again.',
      tone: 'caution',
      remainingMs: null,
    });
    expect(approvalCardDisplay(approval(), { live: false, now: NOW, feedback: { kind: 'sent', approve: false } }, en))
      .toMatchObject({ canDecide: false, statusText: 'Denied. Nothing was changed.' });
  });

  it('replaces the buttons with the reason when retrying can’t help', () => {
    const feedback: ApprovalFeedback = { kind: 'failed', message: 'Too late: this request expired. Nothing was changed.', final: true };
    const html = render(approval(), { feedback });
    expect(html).toContain('Too late: this request expired. Nothing was changed.');
    expect(html).not.toContain('<button');
  });

  it('keeps the buttons and alerts when the decision can be tried again', () => {
    const feedback: ApprovalFeedback = { kind: 'failed', message: 'Sign in as the operator in Settings to decide this request.', final: false };
    const html = render(approval(), { feedback });
    expect(html).toContain('<p role="alert" class="mt-1.5 text-callout text-danger">Sign in as the operator in Settings to decide this request.</p>');
    expect(html.match(/<button/g)).toHaveLength(2);
  });

  it('announces through its live region', () => {
    expect(render(approval(), { announcement: 'ALP needs your approval to run gmail_send.' }))
      .toContain('<p role="status" class="sr-only">ALP needs your approval to run gmail_send.</p>');
  });

  it('marks an effect it doesn’t know as unknown', () => {
    expect(render(approval({ effect: '' }))).toContain('Effect unknown');
  });

  it('shows the service’s own claim without trusting it', () => {
    expect(render(approval({ advisory: 'read' }))).toContain('The service calls this “read”. ALP doesn’t rely on that.');
  });

  it('renders a request from history without announcing it', () => {
    const html = renderToStaticMarkup(<ApprovalCard approval={approval({ status: 'denied' })} live={false} />);
    expect(html).toContain('Denied. Nothing was changed.');
    expect(html).toContain('<p role="status" class="sr-only"></p>');
  });
});

describe('approve and deny', () => {
  const fetchMock = vi.fn<typeof fetch>();

  beforeEach(() => {
    fetchMock.mockReset();
    vi.stubGlobal('fetch', fetchMock);
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  const json = (body: unknown, status = 200) =>
    new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });

  it('approves through the approvals endpoint', async () => {
    fetchMock.mockResolvedValue(json({ status: 'approved', id: 'ap1' }));
    await expect(submitApprovalDecision('ap1', true, en)).resolves.toEqual({ kind: 'sent', approve: true });
    expect(String(fetchMock.mock.calls[0][0])).toBe('/v1/approvals/ap1/approve');
    expect(fetchMock.mock.calls[0][1]?.method).toBe('POST');
  });

  it('denies through the approvals endpoint', async () => {
    fetchMock.mockResolvedValue(json({ status: 'denied', id: 'ap1' }));
    await expect(submitApprovalDecision('ap1', false, en)).resolves.toEqual({ kind: 'sent', approve: false });
    expect(String(fetchMock.mock.calls[0][0])).toBe('/v1/approvals/ap1/deny');
  });

  it('explains a 409 and takes the buttons away', async () => {
    fetchMock.mockResolvedValue(json({ detail: 'Action is already expired' }, 409));
    await expect(submitApprovalDecision('ap1', true, en)).resolves.toEqual({
      kind: 'failed', message: 'Too late: this request expired. Nothing was changed.', final: true,
    });
  });

  it('asks to sign in on a 401 and keeps the buttons', async () => {
    fetchMock.mockResolvedValue(json({ detail: "Approving a run's action needs the operator session." }, 401));
    await expect(submitApprovalDecision('ap1', true, en)).resolves.toEqual({
      kind: 'failed', message: 'Sign in as the operator in Settings to decide this request.', final: false,
    });
  });

  it('says another operator owns the run on a 403', async () => {
    fetchMock.mockResolvedValue(json({ detail: 'Only the operator who started the run can decide it.' }, 403));
    await expect(submitApprovalDecision('ap1', false, en)).resolves.toEqual({
      kind: 'failed', message: 'Only the operator who started this run can decide it.', final: true,
    });
  });
});

describe('approval plan', () => {
  it('shows what an agent change will do, as plain text', () => {
    const html = render(approval({
      tool: 'agent_update',
      plan: { summary: 'Change Scout', changes: ['Model: “a” → “b”', '<img src=x>'], warnings: ['Scout is running'] },
    }));

    expect(html).toMatch(/<section aria-labelledby="[^"]+"[^>]*><h3 id="[^"]+"[^>]*>What will change<\/h3>/);
    expect(html).toContain('Change Scout');
    expect(html).toMatch(/<ul aria-label="Changes"[^>]*>.*Model: “a” → “b”/);
    expect(html).toMatch(/<ul aria-label="Warnings"[^>]*>.*Scout is running/);
    expect(html).toContain('&lt;img src=x&gt;');
    expect(html).not.toContain('<img');
  });

  it('shows nothing extra without a plan', () => {
    expect(render(approval())).not.toContain('What will change');
  });
});

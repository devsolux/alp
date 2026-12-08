import { describe, expect, it, vi } from 'vitest';

vi.mock('sonner', () => ({ toast: { error: vi.fn() } }));

import {
  ALREADY_DECIDED_FALLBACK,
  ALREADY_DECIDED_TEXT,
  APPROVAL_INTERRUPTED_TEXT,
  APPROVAL_STATUS_TEXT,
  ApprovalDecisionError,
  DECISION_FAILURE_TEXT,
  EFFECT_LABELS,
  UNKNOWN_EFFECT,
  applyApprovalDecision,
  approvalDecisionError,
  approvalDeadline,
  decisionFeedback,
  effectBadge,
  formatCountdown,
  parseApprovalDecision,
  parseApprovalPlan,
  parseApprovalRequired,
  parseServerTime,
  previewEntries,
  sanitizeApproval,
  upsertApproval,
} from './approvals';
import { translator } from './locale';
import { parseConversationStore } from './store';
import { translations } from '@/locales/translations';

const en = translator('en');
const RECEIVED = Date.parse('2026-12-08T10:00:00Z');

const required = {
  approval_id: 'ap1',
  tool: 'gmail_send',
  target: 'connector:gmail/send',
  effect: { effect: 'send', source: 'connector', service: 'gmail', advisory: 'read' },
  reason: 'Sends an email for you',
  description: 'Run gmail_send',
  preview: { to: 'bob@example.com', password: '[redacted]' },
  expires_at: '2026-12-08T10:05:00.123456+00:00',
  timeout_seconds: 300,
  run_id: 'run-1',
  root_run_id: 'run-1',
};

describe('approval_required', () => {
  it('becomes a pending request with the redacted preview', () => {
    expect(parseApprovalRequired(required, RECEIVED)).toEqual({
      id: 'ap1',
      tool: 'gmail_send',
      target: 'connector:gmail/send',
      effect: 'send',
      service: 'gmail',
      advisory: 'read',
      reason: 'Sends an email for you',
      description: 'Run gmail_send',
      preview: { to: 'bob@example.com', password: '[redacted]' },
      deadline: Date.parse('2026-12-08T10:05:00.123Z'),
      runId: 'run-1',
      status: 'pending',
    });
  });

  it('reads a bare effect string, as stored actions carry it', () => {
    expect(parseApprovalRequired({ ...required, effect: 'write' }, RECEIVED)?.effect).toBe('write');
  });

  it.each([
    ['no approval id', { ...required, approval_id: '' }],
    ['no tool', { ...required, tool: undefined }],
    ['not an object', 'approval'],
    ['an array', [required]],
  ])('is ignored with %s', (_label, value) => {
    expect(parseApprovalRequired(value, RECEIVED)).toBeNull();
  });

  it('treats a preview that is not an object as empty', () => {
    expect(parseApprovalRequired({ ...required, preview: 'x' }, RECEIVED)?.preview).toEqual({});
  });

  it('keeps the plan of an agent change', () => {
    const plan = { summary: 'Grant Files to Scout', changes: ['Grant MCP server Files'], warnings: [] };
    expect(parseApprovalRequired({ ...required, plan }, RECEIVED)?.plan).toEqual(plan);
    expect(parseApprovalRequired(required, RECEIVED)).not.toHaveProperty('plan');
  });
});

describe('parseApprovalPlan', () => {
  it('keeps text lines only, trimmed and capped', () => {
    const changes = [...Array.from({ length: 60 }, (_, i) => `change ${i}`), 3, null, '  '];
    const plan = parseApprovalPlan({ summary: '  Archive Scout ', changes, warnings: ['Stops 2 schedules', { x: 1 }] });
    expect(plan?.summary).toBe('Archive Scout');
    expect(plan?.changes).toHaveLength(50);
    expect(plan?.changes[0]).toBe('change 0');
    expect(plan?.warnings).toEqual(['Stops 2 schedules']);
  });

  it('is null when there is nothing to show', () => {
    expect(parseApprovalPlan(undefined)).toBeNull();
    expect(parseApprovalPlan('plan')).toBeNull();
    expect(parseApprovalPlan({ summary: ' ', changes: [], warnings: 'x' })).toBeNull();
  });
});

describe('approvalDeadline', () => {
  it('uses the server’s expiry when the clocks agree', () => {
    expect(approvalDeadline('2026-12-08T10:05:02+00:00', 300, RECEIVED)).toBe(Date.parse('2026-12-08T10:05:02Z'));
  });

  it('counts the timeout from arrival when the server’s clock is off', () => {
    expect(approvalDeadline('2026-12-08T11:05:00+00:00', 300, RECEIVED)).toBe(RECEIVED + 300_000);
  });

  it('falls back to whichever one the event has', () => {
    expect(approvalDeadline(undefined, 60, RECEIVED)).toBe(RECEIVED + 60_000);
    expect(approvalDeadline('2026-12-08T10:01:00Z', undefined, RECEIVED)).toBe(RECEIVED + 60_000);
    expect(approvalDeadline(undefined, undefined, RECEIVED)).toBe(0);
  });

  it('reads Python’s microsecond timestamps', () => {
    expect(parseServerTime('2026-12-08T10:00:00.999999+00:00')).toBe(Date.parse('2026-12-08T10:00:00.999Z'));
    expect(parseServerTime('')).toBeNaN();
  });
});

describe('approval_decision', () => {
  it.each(['claimed', 'denied', 'expired', 'cancelled', 'conflict', 'busy', 'executed', 'failed', 'unknown'] as const)(
    'keeps the %s status',
    (status) => {
      expect(parseApprovalDecision({ approval_id: 'ap1', tool: 't', status })).toEqual({ approvalId: 'ap1', tool: 't', status });
    },
  );

  it('reads a status this version doesn’t know as ended', () => {
    expect(parseApprovalDecision({ approval_id: 'ap1', status: 'teleported' })?.status).toBe('ended');
  });

  it('is ignored without an approval id', () => {
    expect(parseApprovalDecision({ status: 'denied' })).toBeNull();
  });

  it('puts only the decided request in its final state', () => {
    const one = parseApprovalRequired(required, RECEIVED)!;
    const two = { ...one, id: 'ap2' };
    const next = applyApprovalDecision([one, two], { approvalId: 'ap2', tool: 't', status: 'denied' });
    expect(next.map((a) => a.status)).toEqual(['pending', 'denied']);
    expect(one.status).toBe('pending');
  });

  it('adds a request once and replaces it when it comes again', () => {
    const one = parseApprovalRequired(required, RECEIVED)!;
    const list = upsertApproval(upsertApproval([], one), { ...one, reason: 'again' });
    expect(list).toHaveLength(1);
    expect(list[0].reason).toBe('again');
  });
});

describe('stored requests', () => {
  it('keeps renderable requests and drops broken ones from saved chats', () => {
    const approval = parseApprovalRequired(required, RECEIVED)!;
    const store = parseConversationStore({
      version: 1,
      activeId: 'c1',
      conversations: {
        c1: {
          messages: [
            {
              id: 'm1',
              role: 'assistant',
              content: '',
              approvals: [approval, { id: 'x', tool: 't', status: 'maybe' }, { tool: 't', status: 'denied' }, 'junk'],
            },
            { id: 'm2', role: 'assistant', content: '', approvals: 'not a list' },
          ],
        },
      },
    });
    const [first, second] = store!.conversations.c1.messages;
    expect(first.approvals).toEqual([approval]);
    expect(second.approvals).toBeUndefined();
  });

  it('fills in fields an older entry lacks', () => {
    expect(sanitizeApproval({ id: 'a', tool: 't', status: 'executed', deadline: 'soon' })).toEqual({
      id: 'a', tool: 't', target: '', effect: '', reason: '', description: '', preview: {}, deadline: 0, runId: '', status: 'executed',
    });
  });
});

describe('decision errors', () => {
  it.each([
    ['expired', 'Too late: this request expired. Nothing was changed.'],
    ['denied', 'This request was already denied.'],
    ['executed', 'This request was already approved.'],
    ['cancelled', 'This request was cancelled because its run stopped.'],
    ['pending', 'This request was already decided.'],
  ])('explains a 409 for an action that is already %s, and offers no retry', (status, message) => {
    const error = approvalDecisionError(409, `Action is already ${status}`);
    expect(decisionFeedback(error, en)).toEqual({ message, final: true });
  });

  it('asks to sign in on a 401 and keeps the buttons for after', () => {
    const error = approvalDecisionError(401, 'This action needs an operator session. Sign in as the operator in Settings.');
    expect(error.reason).toBe('sign_in');
    expect(decisionFeedback(error, en)).toEqual({
      message: 'Sign in as the operator in Settings to decide this request.',
      final: false,
    });
  });

  it('says only the run’s operator can decide on a 403', () => {
    const error = approvalDecisionError(403, 'Only the operator who started the run can decide it.');
    expect(decisionFeedback(error, en)).toEqual({ message: 'Only the operator who started this run can decide it.', final: true });
  });

  it('says a vanished request is gone on a 404', () => {
    expect(decisionFeedback(approvalDecisionError(404, 'Action not found'), en)).toEqual({
      message: 'ALP no longer has this request. It may have ended.',
      final: true,
    });
  });

  it('keeps the buttons when the server could not be reached', () => {
    expect(decisionFeedback(new ApprovalDecisionError('network', 'Failed to fetch'), en)).toEqual({
      message: 'Check that the ALP server is running, then try again.',
      final: false,
    });
    expect(decisionFeedback(new TypeError('x'), en).final).toBe(false);
  });

  it('shows the server’s own message for anything else', () => {
    expect(decisionFeedback(approvalDecisionError(500, 'Database is locked'), en)).toEqual({
      message: 'Database is locked',
      final: false,
    });
  });

  it('translates the explanation', () => {
    const error = approvalDecisionError(409, 'Action is already expired');
    expect(decisionFeedback(error, translator('de')).message).toBe('Zu spät: Diese Anfrage ist abgelaufen. Es wurde nichts geändert.');
  });
});

describe('wording', () => {
  // These reach t() through variables, so the literal-message check in
  // i18n.test.tsx cannot see them.
  it('has a translation row for every status, effect and error text', () => {
    const sources = [
      ...Object.values(APPROVAL_STATUS_TEXT),
      APPROVAL_INTERRUPTED_TEXT,
      ...Object.values(EFFECT_LABELS).map((effect) => effect.label),
      UNKNOWN_EFFECT.label,
      ...Object.values(ALREADY_DECIDED_TEXT),
      ALREADY_DECIDED_FALLBACK,
      ...Object.values(DECISION_FAILURE_TEXT),
    ];
    const missing = sources.filter((text) => !Object.prototype.hasOwnProperty.call(translations, text));
    expect(missing).toEqual([]);
  });

  it('labels every effect, and an unknown one as such', () => {
    expect(effectBadge('send')).toEqual({ label: 'Sends on your behalf', tone: 'caution' });
    expect(effectBadge('privileged').tone).toBe('danger');
    expect(effectBadge('')).toBe(UNKNOWN_EFFECT);
    expect(effectBadge('toString')).toBe(UNKNOWN_EFFECT);
  });

  it('shows the preview as rows to read', () => {
    expect(previewEntries({ to: 'bob', count: 3, draft: true, cc: null, labels: ['a', 'b'] })).toEqual([
      { key: 'to', value: 'bob' },
      { key: 'count', value: '3' },
      { key: 'draft', value: 'true' },
      { key: 'cc', value: '—' },
      { key: 'labels', value: '[\n  "a",\n  "b"\n]' },
    ]);
  });

  it('counts down in minutes and seconds in the locale’s digits', () => {
    expect(formatCountdown(245_000, 'en')).toBe('4:05');
    expect(formatCountdown(500, 'en')).toBe('0:01');
    expect(formatCountdown(-1, 'en')).toBe('0:00');
    expect(formatCountdown(65_000, 'ar')).toBe(`${(1).toLocaleString('ar')}:${(5).toLocaleString('ar', { minimumIntegerDigits: 2 })}`);
  });
});

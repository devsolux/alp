import type { ApprovalPlan, ToolApproval, ToolApprovalStatus } from '@/types';
import { localeTag, type Locale, type Translate } from '@/lib/locale';
import { errorText } from '@/lib/error-text';

// ---------------------------------------------------------------------------
// Guarded tool calls that wait for the operator
// ---------------------------------------------------------------------------
//
// A run streams `approval_required` when a guarded call needs the operator,
// then `approval_decision` with how it ended. The inline card in chat, the
// Agents page and the Approval Bell decide through the same endpoints
// (`/v1/approvals/{id}/approve|deny`). Everything here is pure, so the
// parsing, wording and error handling are tested without a DOM.

const asRecord = (value: unknown): Record<string, unknown> | null =>
  value && typeof value === 'object' && !Array.isArray(value) ? (value as Record<string, unknown>) : null;

const text = (value: unknown): string => (typeof value === 'string' ? value : '');

const FINAL_STATUSES = new Set<ToolApprovalStatus>([
  'claimed', 'denied', 'expired', 'cancelled', 'conflict', 'busy', 'unavailable',
  'executed', 'failed', 'unknown', 'ended',
]);

/** A decision status from the server; one this version does not know is `ended`. */
export function approvalStatus(value: unknown): ToolApprovalStatus {
  if (value === 'pending') return 'pending';
  return typeof value === 'string' && FINAL_STATUSES.has(value as ToolApprovalStatus)
    ? (value as ToolApprovalStatus)
    : 'ended';
}

/**
 * An ISO 8601 time from the server in milliseconds, or NaN. Python writes
 * microseconds ("…:05.123456+00:00"), which not every engine parses, so the
 * fraction is cut to milliseconds first.
 */
export function parseServerTime(value: unknown): number {
  if (typeof value !== 'string' || !value) return NaN;
  return Date.parse(value.replace(/(\.\d{3})\d+/, '$1'));
}

/** How far the server's expiry may differ from the timeout before the clocks count as out of step. */
const CLOCK_SKEW_MS = 5000;

/**
 * When a request expires, in milliseconds on this device's clock, or 0 when
 * the event says neither. `expires_at` is on the server's clock; the timeout
 * counts from when the event arrived. They agree when both clocks do (a local
 * server); on a remote server with a different clock the timeout is right.
 */
export function approvalDeadline(expiresAt: unknown, timeoutSeconds: unknown, receivedAt: number): number {
  const byClock = parseServerTime(expiresAt);
  if (typeof timeoutSeconds === 'number' && Number.isFinite(timeoutSeconds) && timeoutSeconds > 0) {
    const byTimeout = receivedAt + timeoutSeconds * 1000;
    return Number.isFinite(byClock) && Math.abs(byClock - byTimeout) <= CLOCK_SKEW_MS ? byClock : byTimeout;
  }
  return Number.isFinite(byClock) ? byClock : 0;
}

/** The most lines of a plan the card shows; the server caps its own lists too. */
const MAX_PLAN_LINES = 50;

const textList = (value: unknown): string[] =>
  Array.isArray(value)
    ? value.filter((item): item is string => typeof item === 'string' && item.trim() !== '').slice(0, MAX_PLAN_LINES)
    : [];

/**
 * The prepared change of an approval (`plan` in `approval_required`, or
 * `preview.plan` of a pending action), or null when there is nothing to show.
 */
export function parseApprovalPlan(value: unknown): ApprovalPlan | null {
  const data = asRecord(value);
  if (!data) return null;
  const plan: ApprovalPlan = {
    summary: text(data.summary).trim(),
    changes: textList(data.changes),
    warnings: textList(data.warnings),
  };
  return plan.summary || plan.changes.length || plan.warnings.length ? plan : null;
}

/** The `approval_required` payload as a pending request, or null when it is not one. */
export function parseApprovalRequired(value: unknown, receivedAt: number = Date.now()): ToolApproval | null {
  const data = asRecord(value);
  if (!data) return null;
  const id = text(data.approval_id);
  const tool = text(data.tool);
  if (!id || !tool) return null;
  // The stream sends {effect, source, service?, advisory?}; a stored action a bare string.
  const effectInfo = asRecord(data.effect);
  const approval: ToolApproval = {
    id,
    tool,
    target: text(data.target),
    effect: effectInfo ? text(effectInfo.effect) : text(data.effect),
    reason: text(data.reason),
    description: text(data.description),
    preview: asRecord(data.preview) ?? {},
    deadline: approvalDeadline(data.expires_at, data.timeout_seconds, receivedAt),
    runId: text(data.run_id),
    status: 'pending',
  };
  if (effectInfo && text(effectInfo.service)) approval.service = text(effectInfo.service);
  if (effectInfo && text(effectInfo.advisory)) approval.advisory = text(effectInfo.advisory);
  const plan = parseApprovalPlan(data.plan);
  if (plan) approval.plan = plan;
  return approval;
}

export interface ApprovalDecision {
  approvalId: string;
  tool: string;
  status: ToolApprovalStatus;
}

/** The `approval_decision` payload, or null when it is not one. */
export function parseApprovalDecision(value: unknown): ApprovalDecision | null {
  const data = asRecord(value);
  if (!data) return null;
  const approvalId = text(data.approval_id);
  if (!approvalId) return null;
  return { approvalId, tool: text(data.tool), status: approvalStatus(data.status) };
}

/** `approvals` with `approval` added, or replacing the request with its id. */
export function upsertApproval(approvals: readonly ToolApproval[], approval: ToolApproval): ToolApproval[] {
  const index = approvals.findIndex((item) => item.id === approval.id);
  if (index === -1) return [...approvals, approval];
  const next = [...approvals];
  next[index] = approval;
  return next;
}

/** `approvals` with the decided request in its final state. */
export function applyApprovalDecision(
  approvals: readonly ToolApproval[],
  decision: ApprovalDecision,
): ToolApproval[] {
  return approvals.map((item) => (item.id === decision.approvalId ? { ...item, status: decision.status } : item));
}

const STATUSES = new Set<string>(['pending', ...FINAL_STATUSES]);

/** A stored request the chat can render, or null. */
export function sanitizeApproval(value: unknown): ToolApproval | null {
  const data = asRecord(value);
  if (!data || typeof data.id !== 'string' || !data.id || typeof data.tool !== 'string') return null;
  if (typeof data.status !== 'string' || !STATUSES.has(data.status)) return null;
  const approval: ToolApproval = {
    id: data.id,
    tool: data.tool,
    target: text(data.target),
    effect: text(data.effect),
    reason: text(data.reason),
    description: text(data.description),
    preview: asRecord(data.preview) ?? {},
    deadline: typeof data.deadline === 'number' && Number.isFinite(data.deadline) ? data.deadline : 0,
    runId: text(data.runId),
    status: data.status as ToolApprovalStatus,
  };
  if (text(data.service)) approval.service = text(data.service);
  if (text(data.advisory)) approval.advisory = text(data.advisory);
  const plan = parseApprovalPlan(data.plan);
  if (plan) approval.plan = plan;
  return approval;
}

// ---------------------------------------------------------------------------
// Wording
// ---------------------------------------------------------------------------

export type ApprovalTone = 'positive' | 'neutral' | 'caution' | 'danger';

/** English sources for t(): what each final status means for the person. */
export const APPROVAL_STATUS_TEXT: Readonly<Record<Exclude<ToolApprovalStatus, 'pending'>, string>> = {
  claimed: 'Approved. ALP is running it now.',
  executed: 'Approved and done.',
  failed: 'Approved, but the action failed.',
  unknown: 'Approved, but ALP couldn’t confirm that it finished. Check the result before you try again.',
  denied: 'Denied. Nothing was changed.',
  expired: 'No decision in time, so it didn’t run. Nothing was changed.',
  cancelled: 'The run stopped before a decision, so it didn’t run. Nothing was changed.',
  conflict: 'Not run: the tool changed while it waited for you. Nothing was changed.',
  busy: 'Not run: too many requests were waiting for approval. Try again in a moment.',
  unavailable: 'Not run: no one could approve it in this run. Nothing was changed.',
  ended: 'This request has ended.',
};

/** The request was still pending when its run's stream closed. */
export const APPROVAL_INTERRUPTED_TEXT = 'The run ended before you decided, so it didn’t run. Nothing was changed.';

export const APPROVAL_STATUS_TONE: Readonly<Record<Exclude<ToolApprovalStatus, 'pending'>, ApprovalTone>> = {
  claimed: 'positive',
  executed: 'positive',
  failed: 'danger',
  unknown: 'caution',
  denied: 'neutral',
  expired: 'neutral',
  cancelled: 'neutral',
  conflict: 'caution',
  busy: 'caution',
  unavailable: 'neutral',
  ended: 'neutral',
};

/** English sources for t(): the effect badge. Colour only reinforces the label. */
export const EFFECT_LABELS: Readonly<Record<string, { label: string; tone: ApprovalTone }>> = {
  read: { label: 'Reads', tone: 'neutral' },
  write: { label: 'Changes data', tone: 'caution' },
  send: { label: 'Sends on your behalf', tone: 'caution' },
  admin: { label: 'Manages ALP', tone: 'danger' },
  privileged: { label: 'Privileged access', tone: 'danger' },
};

export const UNKNOWN_EFFECT = { label: 'Effect unknown', tone: 'caution' } as const;

export function effectBadge(effect: string): { label: string; tone: ApprovalTone } {
  return Object.prototype.hasOwnProperty.call(EFFECT_LABELS, effect) ? EFFECT_LABELS[effect] : UNKNOWN_EFFECT;
}

/** The redacted arguments as rows to read: strings as they are, everything else as JSON. */
export function previewEntries(preview: Readonly<Record<string, unknown>>): Array<{ key: string; value: string }> {
  return Object.entries(preview).map(([key, value]) => ({ key, value: previewValue(value) }));
}

function previewValue(value: unknown): string {
  if (typeof value === 'string') return value;
  if (value === null || value === undefined) return '—';
  if (typeof value === 'number' || typeof value === 'boolean') return String(value);
  try {
    return JSON.stringify(value, null, 2) ?? String(value);
  } catch {
    return String(value);
  }
}

/** "4:05": minutes and seconds left, in the locale's digits. */
export function formatCountdown(ms: number, locale: Locale): string {
  const total = Math.max(0, Math.ceil(ms / 1000));
  const minutes = new Intl.NumberFormat(localeTag(locale)).format(Math.floor(total / 60));
  const seconds = new Intl.NumberFormat(localeTag(locale), { minimumIntegerDigits: 2 }).format(total % 60);
  return `${minutes}:${seconds}`;
}

// ---------------------------------------------------------------------------
// Decision errors
// ---------------------------------------------------------------------------

/**
 * Why a decision failed:
 * - `decided`: 409, the request was already decided, expired or ran
 * - `sign_in`: 401, deciding a chat run's request needs the operator session
 * - `other_operator`: 403, another operator started the run
 * - `forbidden`: 403, any other refusal
 * - `unavailable`: 403, this server offers no operator sessions
 * - `not_found`: 404
 * - `network`: the request never got an answer
 * - `error`: anything else; the message is the server's
 */
export type ApprovalDecisionFailure =
  | 'decided'
  | 'sign_in'
  | 'other_operator'
  | 'forbidden'
  | 'unavailable'
  | 'not_found'
  | 'network'
  | 'error';

export class ApprovalDecisionError extends Error {
  readonly reason: ApprovalDecisionFailure;
  readonly httpStatus: number;
  /** For `decided`: the status the server named ("expired", "denied"…). */
  readonly actionStatus: string | null;

  constructor(
    reason: ApprovalDecisionFailure,
    message: string,
    { httpStatus = 0, actionStatus = null }: { httpStatus?: number; actionStatus?: string | null } = {},
  ) {
    super(message);
    this.name = 'ApprovalDecisionError';
    this.reason = reason;
    this.httpStatus = httpStatus;
    this.actionStatus = actionStatus;
  }
}

/** True when a 401 says the operator session is missing, not the API key. */
export function needsOperatorSession(status: number, detail: string): boolean {
  return status === 401 && /operator session/i.test(detail);
}

/** The error for a failed decision response with the server's `detail` text. */
export function approvalDecisionError(status: number, detail: string): ApprovalDecisionError {
  const message = detail || `Decision failed (HTTP ${status})`;
  if (status === 409) {
    const named = /already\s+([a-z_]+)/i.exec(detail)?.[1]?.toLowerCase() ?? null;
    return new ApprovalDecisionError('decided', message, { httpStatus: status, actionStatus: named });
  }
  if (needsOperatorSession(status, detail)) return new ApprovalDecisionError('sign_in', message, { httpStatus: status });
  if (status === 403) {
    if (/not available/i.test(detail)) return new ApprovalDecisionError('unavailable', message, { httpStatus: status });
    if (/operator who started/i.test(detail)) {
      return new ApprovalDecisionError('other_operator', message, { httpStatus: status });
    }
    return new ApprovalDecisionError('forbidden', message, { httpStatus: status });
  }
  if (status === 404) return new ApprovalDecisionError('not_found', message, { httpStatus: status });
  return new ApprovalDecisionError('error', message, { httpStatus: status });
}

/** English sources for t(): a 409 by the status the server named. */
export const ALREADY_DECIDED_TEXT: Readonly<Record<string, string>> = {
  expired: 'Too late: this request expired. Nothing was changed.',
  denied: 'This request was already denied.',
  approved: 'This request was already approved.',
  claimed: 'This request was already approved.',
  executed: 'This request was already approved.',
  failed: 'This request was already approved.',
  unknown: 'This request was already approved.',
  cancelled: 'This request was cancelled because its run stopped.',
  conflict: 'This request ended because the tool changed. Nothing was changed.',
};

export const ALREADY_DECIDED_FALLBACK = 'This request was already decided.';

/** English sources for t(): every other failure. */
export const DECISION_FAILURE_TEXT: Readonly<Record<Exclude<ApprovalDecisionFailure, 'decided' | 'error'>, string>> = {
  sign_in: 'Sign in as the operator in Settings to decide this request.',
  other_operator: 'Only the operator who started this run can decide it.',
  forbidden: 'This session isn’t allowed to decide this request.',
  unavailable: 'Operator sessions aren’t available on this server.',
  not_found: 'ALP no longer has this request. It may have ended.',
  network: 'Check that the ALP server is running, then try again.',
};

export interface DecisionFeedback {
  /** What went wrong, translated. */
  message: string;
  /** True when trying again can't help, so the buttons go away. */
  final: boolean;
}

/** What to tell the person when a decision fails, and whether to keep the buttons. */
export function decisionFeedback(error: unknown, t: Translate): DecisionFeedback {
  if (!(error instanceof ApprovalDecisionError)) {
    return { message: t(DECISION_FAILURE_TEXT.network), final: false };
  }
  switch (error.reason) {
    case 'decided': {
      const status = error.actionStatus ?? '';
      const source = Object.prototype.hasOwnProperty.call(ALREADY_DECIDED_TEXT, status)
        ? ALREADY_DECIDED_TEXT[status]
        : ALREADY_DECIDED_FALLBACK;
      return { message: t(source), final: true };
    }
    case 'error':
      return { message: errorText(error, t, t('Couldn’t send your decision. Try again.')), final: false };
    case 'sign_in':
    case 'network':
      return { message: t(DECISION_FAILURE_TEXT[error.reason]), final: false };
    default:
      return { message: t(DECISION_FAILURE_TEXT[error.reason]), final: true };
  }
}

import { useLocale, useTranslation } from '@/lib/i18n';
import { Fragment, useCallback, useEffect, useId, useRef, useState, type RefObject } from 'react';
import { AlertTriangle, Check, CheckCircle2, Clock, Loader2, MinusCircle, ShieldAlert, X, XCircle } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { decideApproval } from '@/lib/api';
import {
  APPROVAL_INTERRUPTED_TEXT,
  APPROVAL_STATUS_TEXT,
  APPROVAL_STATUS_TONE,
  decisionFeedback,
  effectBadge,
  formatCountdown,
  previewEntries,
  type ApprovalTone,
} from '@/lib/approvals';
import type { Translate } from '@/lib/locale';
import { cn } from '@/lib/utils';
import type { ToolApproval } from '@/types';
import { ApprovalPlanView } from './ApprovalPlanView';

/** The card's own progress on a decision; the server's status is in the approval. */
export type ApprovalFeedback =
  | { kind: 'idle' }
  | { kind: 'sending'; approve: boolean }
  | { kind: 'sent'; approve: boolean }
  | { kind: 'failed'; message: string; final: boolean };

export interface ApprovalCardDisplay {
  /** Approve and Deny are offered. */
  canDecide: boolean;
  /** The state in words, translated; empty while the request just waits. */
  statusText: string;
  tone: ApprovalTone | 'pending';
  /** Milliseconds left to decide, or null when nothing counts down. */
  remainingMs: number | null;
}

/**
 * What the card shows. A request still pending when its run's stream closed
 * can't be decided any more: closing the stream cancelled it on the server.
 * A decision the server accepted outranks both the stream closing and the
 * countdown, because the server claimed it before either.
 */
export function approvalCardDisplay(
  approval: ToolApproval,
  { live, now, feedback }: { live: boolean; now: number; feedback: ApprovalFeedback },
  t: Translate,
): ApprovalCardDisplay {
  const final = (status: Exclude<ToolApproval['status'], 'pending'>): ApprovalCardDisplay => ({
    canDecide: false,
    statusText: t(APPROVAL_STATUS_TEXT[status]),
    tone: APPROVAL_STATUS_TONE[status],
    remainingMs: null,
  });
  if (approval.status !== 'pending') return final(approval.status);
  if (feedback.kind === 'failed' && feedback.final) {
    return { canDecide: false, statusText: feedback.message, tone: 'neutral', remainingMs: null };
  }
  if (feedback.kind === 'sent') {
    // The stream closed before it reported the outcome: a denial stands, an
    // approval may or may not have run.
    if (!live) return final(feedback.approve ? 'unknown' : 'denied');
    return {
      canDecide: false,
      statusText: feedback.approve
        ? t('You approved it. Waiting for ALP to run it…')
        : t('You denied it. Waiting for ALP to confirm…'),
      tone: 'pending',
      remainingMs: null,
    };
  }
  if (!live) return { canDecide: false, statusText: t(APPROVAL_INTERRUPTED_TEXT), tone: 'neutral', remainingMs: null };
  const remainingMs = approval.deadline > 0 ? approval.deadline - now : null;
  if (remainingMs !== null && remainingMs <= 0) return final('expired');
  return { canDecide: true, statusText: '', tone: 'pending', remainingMs };
}

/** Send the decision and say how it went. `decide` is the API call. */
export async function submitApprovalDecision(
  approvalId: string,
  approve: boolean,
  t: Translate,
  decide: (id: string, approve: boolean) => Promise<unknown> = decideApproval,
): Promise<ApprovalFeedback> {
  try {
    await decide(approvalId, approve);
    return { kind: 'sent', approve };
  } catch (error) {
    const { message, final } = decisionFeedback(error, t);
    return { kind: 'failed', message, final };
  }
}

const BADGE_TONE: Record<ApprovalTone, string> = {
  positive: 'bg-positive/12 text-positive',
  neutral: 'bg-fill-2 text-fg-2',
  caution: 'bg-caution/12 text-caution',
  danger: 'bg-danger/12 text-danger',
};

const STATUS_STYLE: Record<ApprovalCardDisplay['tone'], { icon: typeof Check; className: string }> = {
  pending: { icon: Loader2, className: 'text-fg-2' },
  positive: { icon: CheckCircle2, className: 'text-positive' },
  neutral: { icon: MinusCircle, className: 'text-fg-2' },
  caution: { icon: AlertTriangle, className: 'text-caution' },
  danger: { icon: XCircle, className: 'text-danger' },
};

/** The current time, ticking every second while `enabled`. */
function useNow(enabled: boolean): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!enabled) return;
    setNow(Date.now());
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, [enabled]);
  return now;
}

/**
 * Text for a polite live region. A card that appears waiting is announced;
 * one from history is not, so opening a chat doesn't read old decisions out.
 * After that, every change is announced once.
 */
function useAnnouncement(text: string, announceInitial: boolean): string {
  const [said, setSaid] = useState('');
  const initial = useRef(text);
  const changed = useRef(false);
  useEffect(() => {
    if (!changed.current && text === initial.current && !announceInitial) return;
    changed.current = true;
    setSaid(text);
  }, [text, announceInitial]);
  return said;
}

/**
 * The approval request of a guarded tool call, inside the answer that made
 * it: the tool, what kind of change it makes, why it needs approval, its
 * redacted arguments and the time left, with Approve and Deny.
 */
export function ApprovalCard({ approval, live }: { approval: ToolApproval; live: boolean }) {
  const t = useTranslation();
  const [feedback, setFeedback] = useState<ApprovalFeedback>({ kind: 'idle' });
  const waiting = approval.status === 'pending' && live;
  const now = useNow(waiting && approval.deadline > 0);
  const cardRef = useRef<HTMLDivElement>(null);
  const statusRef = useRef<HTMLParagraphElement>(null);

  const decide = useCallback(async (approve: boolean) => {
    setFeedback({ kind: 'sending', approve });
    const next = await submitApprovalDecision(approval.id, approve, t);
    setFeedback(next);
    // The buttons go away; keep keyboard focus in the card, on the outcome.
    if (next.kind === 'sent' || (next.kind === 'failed' && next.final)) {
      requestAnimationFrame(() => {
        if (cardRef.current?.contains(document.activeElement) || document.activeElement === document.body) {
          statusRef.current?.focus();
        }
      });
    }
  }, [approval.id, t]);

  const display = approvalCardDisplay(approval, { live, now, feedback }, t);
  const announcement = useAnnouncement(
    display.canDecide ? t('ALP needs your approval to run {1}.', { 1: approval.tool }) : display.statusText,
    waiting,
  );

  return (
    <ApprovalCardView
      approval={approval}
      display={display}
      feedback={feedback}
      announcement={announcement}
      onDecide={decide}
      cardRef={cardRef}
      statusRef={statusRef}
    />
  );
}

export function ApprovalCardView({
  approval,
  display,
  feedback,
  announcement,
  onDecide,
  cardRef,
  statusRef,
}: {
  approval: ToolApproval;
  display: ApprovalCardDisplay;
  feedback: ApprovalFeedback;
  announcement: string;
  onDecide: (approve: boolean) => void;
  cardRef?: RefObject<HTMLDivElement | null>;
  statusRef?: RefObject<HTMLParagraphElement | null>;
}) {
  const t = useTranslation();
  const locale = useLocale();
  const titleId = useId();
  const reasonId = useId();
  const badge = effectBadge(approval.effect);
  const entries = previewEntries(approval.preview);
  const sending = feedback.kind === 'sending';
  const pending = approval.status === 'pending';
  const status = STATUS_STYLE[display.tone];
  const StatusIcon = status.icon;
  const showDescription = !!approval.description
    && approval.description !== approval.reason
    && approval.description !== `Run ${approval.tool}`;

  return (
    <div
      ref={cardRef}
      role="group"
      aria-labelledby={titleId}
      aria-describedby={approval.reason ? reasonId : undefined}
      className={cn(
        'rounded-lg border px-3 py-2.5 text-sm',
        pending && display.canDecide ? 'border-caution/50 bg-caution/5' : 'border-line-subtle bg-fill-1',
      )}
    >
      <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
        <ShieldAlert size={15} aria-hidden="true" className={cn('shrink-0', display.canDecide ? 'text-caution' : 'text-fg-3')} />
        <span id={titleId} className="min-w-0 font-medium text-fg">
          {t('{1} needs your approval', { 1: approval.tool })}
        </span>
        <span className={cn('shrink-0 rounded px-1.5 py-0.5 text-footnote font-medium', BADGE_TONE[badge.tone])}>
          {t(badge.label)}
        </span>
        {approval.service && (
          <span className="min-w-0 truncate font-mono text-footnote text-fg-3">{approval.service}</span>
        )}
      </div>

      {approval.reason && (
        <p id={reasonId} dir="auto" className="mt-1.5 text-callout text-fg-2">{approval.reason}</p>
      )}
      {showDescription && <p dir="auto" className="mt-1 text-callout text-fg-2">{approval.description}</p>}

      {approval.plan && <ApprovalPlanView plan={approval.plan} />}

      {entries.length > 0 && (
        <dl className="mt-2 grid grid-cols-[minmax(0,max-content)_minmax(0,1fr)] gap-x-3 gap-y-1 rounded-md bg-code p-2 text-footnote">
          {entries.map(({ key, value }) => (
            <Fragment key={key}>
              <dt className="font-mono text-fg-3 [overflow-wrap:anywhere]">{key}</dt>
              <dd dir="auto" className="max-h-40 overflow-auto font-mono whitespace-pre-wrap text-fg-2 [overflow-wrap:anywhere]">
                {value}
              </dd>
            </Fragment>
          ))}
        </dl>
      )}

      {approval.advisory && (
        <p className="mt-1.5 text-footnote text-fg-3">
          {t('The service calls this “{1}”. ALP doesn’t rely on that.', { 1: approval.advisory })}
        </p>
      )}

      {display.canDecide ? (
        <div className="mt-2.5 flex flex-wrap items-center gap-2">
          <Button
            variant="outline"
            size="sm"
            onClick={() => onDecide(false)}
            disabled={sending}
            focusableWhenDisabled
            aria-label={t('Deny {1}', { 1: approval.tool })}
          >
            {sending && !feedback.approve
              ? <Loader2 aria-hidden="true" className="animate-spin" />
              : <X aria-hidden="true" />}
            {t('Deny')}
          </Button>
          <Button
            size="sm"
            onClick={() => onDecide(true)}
            disabled={sending}
            focusableWhenDisabled
            aria-label={t('Approve {1}', { 1: approval.tool })}
          >
            {sending && feedback.approve
              ? <Loader2 aria-hidden="true" className="animate-spin" />
              : <Check aria-hidden="true" />}
            {t('Approve')}
          </Button>
          {display.remainingMs !== null && (
            <span role="timer" className="ms-auto inline-flex items-center gap-1 text-footnote text-fg-3 tabular-nums">
              <Clock size={11} aria-hidden="true" />
              {t('Expires in {1}', { 1: formatCountdown(display.remainingMs, locale) })}
            </span>
          )}
        </div>
      ) : (
        display.statusText && (
          <p
            ref={statusRef}
            tabIndex={-1}
            className={cn('mt-2 flex items-start gap-1.5 text-callout', status.className)}
          >
            <StatusIcon
              size={14}
              aria-hidden="true"
              className={cn('mt-0.5 shrink-0', display.tone === 'pending' && 'animate-spin')}
            />
            <span>{display.statusText}</span>
          </p>
        )
      )}

      {feedback.kind === 'failed' && !feedback.final && (
        <p role="alert" className="mt-1.5 text-callout text-danger">{feedback.message}</p>
      )}
      <p role="status" className="sr-only">{announcement}</p>
    </div>
  );
}

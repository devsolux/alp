import { useLocale, useTranslation } from '@/lib/i18n';
import { localeTag, relativeTime } from '@/lib/locale';
import { Fragment, useCallback, useEffect, useId, useRef, useState } from 'react';
import { Bell, Check, ChevronDown, Clock, ShieldCheck, X } from 'lucide-react';
import { toast } from 'sonner';
import { decideApproval, fetchPendingApprovals } from '../lib/api';
import type { PendingApproval } from '../lib/api';
import { decisionFeedback, effectBadge, parseApprovalPlan, parseServerTime, previewEntries, type ApprovalTone } from '../lib/approvals';
import { useOperatorSession } from '../lib/operator-session';
import { cn } from '../lib/utils';
import type { ApprovalPlan } from '@/types';
import { ApprovalPlanView } from './Chat/ApprovalPlanView';

// Risk is spelled out in the label; colour only reinforces it.
const TIER_STYLES: Record<string, { label: string; className: string }> = {
  trivial: { label: 'Trivial risk', className: 'bg-fill-2 text-fg-2' },
  low:     { label: 'Low risk',     className: 'bg-fill-2 text-fg-2' },
  medium:  { label: 'Medium risk',  className: 'bg-caution/12 text-caution' },
  high:    { label: 'High risk',    className: 'bg-danger/12 text-danger' },
};

const EFFECT_STYLES: Record<ApprovalTone, string> = {
  positive: 'bg-positive/12 text-positive',
  neutral: 'bg-fill-2 text-fg-2',
  caution: 'bg-caution/12 text-caution',
  danger: 'bg-danger/12 text-danger',
};

const asRecord = (value: unknown): Record<string, unknown> | null =>
  value && typeof value === 'object' && !Array.isArray(value) ? (value as Record<string, unknown>) : null;

/**
 * What the bell shows for an action. An interactive one is a guarded tool
 * call of a live chat or agent run: its preview holds the tool, the reason,
 * the redacted arguments and, for a change to an agent, the prepared plan.
 */
export function approvalBellEntry(action: PendingApproval): {
  title: string;
  live: boolean;
  text: string;
  details: Array<{ key: string; value: string }> | null;
  plan: ApprovalPlan | null;
} {
  if (action.kind === 'interactive') {
    const preview = asRecord(action.preview) ?? {};
    const tool = typeof preview.tool === 'string' && preview.tool ? preview.tool : action.target || action.action_type;
    const reason = typeof preview.reason === 'string' ? preview.reason : '';
    const args = previewEntries(asRecord(preview.arguments) ?? {});
    return {
      title: tool,
      live: true,
      text: reason || action.description,
      details: args.length > 0 ? args : null,
      plan: parseApprovalPlan(preview.plan),
    };
  }
  const payload = action.payload ?? {};
  return {
    title: action.action_type,
    live: false,
    text: action.description,
    details: Object.keys(payload).length > 0 ? [{ key: '', value: JSON.stringify(payload, null, 2) }] : null,
    plan: null,
  };
}

export function ApprovalBell() {
  const t = useTranslation();
  const [approvals, setApprovals] = useState<PendingApproval[]>([]);
  const [open, setOpen] = useState(false);
  const [expanded, setExpanded] = useState<Record<string, boolean>>({});
  const [processing, setProcessing] = useState<Record<string, boolean>>({});
  const containerRef = useRef<HTMLDivElement>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const panelId = useId();
  // Chat runs' requests are listed only for the operator session; reload when it changes.
  const operatorToken = useOperatorSession((s) => s.session?.token ?? null);

  const load = useCallback(async () => {
    try {
      setApprovals(await fetchPendingApprovals());
    } catch {
      // backend may not be running yet
    }
  }, []);

  useEffect(() => {
    load();
    const id = setInterval(load, 10000);
    return () => clearInterval(id);
  }, [load, operatorToken]);

  useEffect(() => {
    if (!open) return;
    const handler = (e: MouseEvent) => {
      if (containerRef.current && !containerRef.current.contains(e.target as Node)) {
        setOpen(false);
      }
    };
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        setOpen(false);
        triggerRef.current?.focus();
      }
    };
    document.addEventListener('mousedown', handler);
    document.addEventListener('keydown', onKeyDown);
    return () => {
      document.removeEventListener('mousedown', handler);
      document.removeEventListener('keydown', onKeyDown);
    };
  }, [open]);

  const decide = async (id: string, approve: boolean) => {
    setProcessing(p => ({ ...p, [id]: true }));
    try {
      await decideApproval(id, approve);
      setApprovals(prev => prev.filter(a => a.id !== id));
    } catch (err) {
      const feedback = decisionFeedback(err, t);
      toast.error(t(approve ? 'Couldn’t approve the action.' : 'Couldn’t deny the action.'), {
        description: feedback.message,
      });
      // Already decided, gone or someone else's: it no longer waits for you.
      if (feedback.final) setApprovals(prev => prev.filter(a => a.id !== id));
    } finally {
      setProcessing(p => ({ ...p, [id]: false }));
    }
  };

  const count = approvals.length;

  return (
    <div ref={containerRef} className="absolute top-3 end-4 z-15">
      <button
        ref={triggerRef}
        type="button"
        onClick={() => setOpen(o => !o)}
        aria-label={count > 0 ? t('Agent approvals, {1} waiting', { 1: count }) : t('Agent approvals')}
        aria-expanded={open}
        aria-controls={open ? panelId : undefined}
        aria-haspopup="dialog"
        title={t('Agent approvals')}
        className={cn(
          'relative inline-flex size-8 items-center justify-center rounded-md transition-colors',
          open ? 'bg-fill-2 text-fg' : count > 0 ? 'text-fg hover:bg-fill-1' : 'text-fg-2 hover:bg-fill-1 hover:text-fg',
        )}
      >
        <Bell size={17} aria-hidden="true" />
        {count > 0 && <CountBadge count={count} />}
      </button>

      {open && (
        <div
          id={panelId}
          role="dialog"
          aria-label={t('Agent approvals')}
          className="absolute top-full end-0 mt-1.5 flex max-h-[min(500px,75vh)] w-[min(360px,calc(100vw-2rem))] flex-col overflow-hidden rounded-xl bg-elevated shadow-overlay ring-1 ring-line"
        >
          <div className="flex shrink-0 items-center justify-between border-b border-line px-4 py-3">
            <h2 className="text-sm font-semibold text-fg">{t('Agent Approvals')}</h2>
            {count > 0 && (
              <span className="text-footnote font-medium text-fg-2">{t('Waiting: {1}', { 1: count })}</span>
            )}
          </div>

          <div className="flex-1 overflow-y-auto">
            {count === 0 ? (
              <div className="flex flex-col items-center justify-center gap-2 px-6 py-10 text-center">
                <ShieldCheck size={26} className="text-fg-3" aria-hidden="true" />
                <p className="text-sm font-medium text-fg">{t('Nothing to approve')}</p>
                <p className="text-xs text-fg-2">{t('When an agent wants to do something that needs your OK, it waits here.')}</p>
              </div>
            ) : (
              <ul>
                {approvals.map((action) => (
                  <ApprovalBellItem
                    key={action.id}
                    action={action}
                    detailsId={`${panelId}-${action.id}`}
                    expanded={!!expanded[action.id]}
                    busy={!!processing[action.id]}
                    onToggle={() => setExpanded(e => ({ ...e, [action.id]: !e[action.id] }))}
                    onDecide={(approve) => decide(action.id, approve)}
                  />
                ))}
              </ul>
            )}
          </div>
        </div>
      )}
    </div>
  );
}

function CountBadge({ count }: { count: number }) {
  const locale = useLocale();
  return (
    <span
      aria-hidden="true"
      className="absolute -top-0.5 -end-0.5 flex h-4 min-w-4 items-center justify-center rounded-full bg-danger px-1 text-footnote leading-none font-semibold text-canvas tabular-nums"
    >
      {count > 99 ? '99+' : count.toLocaleString(localeTag(locale))}
    </span>
  );
}

/** One waiting action with its details and Approve and Deny. */
export function ApprovalBellItem({
  action,
  detailsId,
  expanded,
  busy,
  onToggle,
  onDecide,
}: {
  action: PendingApproval;
  detailsId: string;
  expanded: boolean;
  busy: boolean;
  onToggle: () => void;
  onDecide: (approve: boolean) => void;
}) {
  const t = useTranslation();
  const locale = useLocale();
  const entry = approvalBellEntry(action);
  const tier = TIER_STYLES[action.tier] ?? TIER_STYLES.medium;
  const effect = effectBadge(action.effect);

  return (
    <li className="border-b border-line-subtle px-4 py-3 last:border-b-0">
      <div className="mb-1.5 flex items-center justify-between gap-2">
        <span className="truncate font-mono text-footnote font-semibold text-fg">{entry.title}</span>
        <div className="flex shrink-0 items-center gap-2">
          {entry.live ? (
            <span className={cn('rounded px-1.5 py-0.5 text-footnote font-medium', EFFECT_STYLES[effect.tone])}>
              {t(effect.label)}
            </span>
          ) : (
            <span className={cn('rounded px-1.5 py-0.5 text-footnote font-medium', tier.className)}>
              {t(tier.label)}
            </span>
          )}
          <span className="flex items-center gap-1 text-footnote text-fg-3">
            <Clock size={11} aria-hidden="true" />
            {relativeTime(parseServerTime(action.created_at), locale)}
          </span>
        </div>
      </div>

      {entry.live && (
        <span className="mb-1.5 inline-block rounded bg-agent-soft px-1.5 py-0.5 text-footnote font-medium text-agent">
          {t('From a live chat run')}
        </span>
      )}

      <p dir="auto" className="mb-2.5 text-callout leading-snug text-fg">{entry.text}</p>

      {entry.plan && (
        <div className="-mt-1 mb-2.5">
          <ApprovalPlanView plan={entry.plan} />
        </div>
      )}

      {entry.details && (
        <button
          type="button"
          aria-expanded={expanded}
          aria-controls={detailsId}
          className="mb-2 flex items-center gap-1 rounded text-footnote font-medium text-fg-2 hover:text-fg"
          onClick={onToggle}
        >
          <ChevronDown size={12} aria-hidden="true" className={cn('transition-transform', expanded && 'rotate-180')} />
          {expanded ? t('Hide Details') : t('Show Details')}
        </button>
      )}

      {expanded && entry.details && (
        entry.live ? (
          <dl
            id={detailsId}
            className="mb-2.5 grid grid-cols-[minmax(0,max-content)_minmax(0,1fr)] gap-x-3 gap-y-1 rounded-lg bg-fill-1 p-2.5 font-mono text-footnote leading-normal"
          >
            {entry.details.map(({ key, value }) => (
              <Fragment key={key}>
                <dt className="text-fg-3 [overflow-wrap:anywhere]">{key}</dt>
                <dd dir="auto" className="whitespace-pre-wrap text-fg-2 [overflow-wrap:anywhere]">{value}</dd>
              </Fragment>
            ))}
          </dl>
        ) : (
          <pre
            id={detailsId}
            className="mb-2.5 overflow-x-auto rounded-lg bg-fill-1 p-2.5 font-mono text-footnote leading-normal break-all whitespace-pre-wrap text-fg-2"
          >
            {entry.details[0].value}
          </pre>
        )
      )}

      <div className="flex gap-2">
        <button
          type="button"
          onClick={() => onDecide(false)}
          disabled={busy}
          aria-label={t('Deny {1}', { 1: entry.title })}
          className="flex h-8 flex-1 items-center justify-center gap-1.5 rounded-full border border-line text-xs font-semibold text-fg transition-colors hover:bg-fill-1 disabled:opacity-50"
        >
          <X size={13} aria-hidden="true" />
          {t('Deny')}
        </button>
        <button
          type="button"
          onClick={() => onDecide(true)}
          disabled={busy}
          aria-label={t('Approve {1}', { 1: entry.title })}
          className="flex h-8 flex-1 items-center justify-center gap-1.5 rounded-full bg-tint text-xs font-semibold text-on-tint transition-colors hover:bg-tint-hover disabled:opacity-50"
        >
          <Check size={13} aria-hidden="true" />
          {t('Approve')}
        </button>
      </div>
    </li>
  );
}

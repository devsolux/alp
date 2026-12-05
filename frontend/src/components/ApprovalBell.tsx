import { useLocale, useTranslation } from '@/lib/i18n';
import { relativeTime } from '@/lib/locale';
import { useCallback, useEffect, useId, useRef, useState } from 'react';
import { Bell, Check, ChevronDown, Clock, ShieldCheck, X } from 'lucide-react';
import { toast } from 'sonner';
import { approveAction, denyAction, fetchPendingApprovals } from '../lib/api';
import type { PendingApproval } from '../lib/api';
import { cn } from '../lib/utils';

// Risk is spelled out in the label; colour only reinforces it.
const TIER_STYLES: Record<string, { label: string; className: string }> = {
  trivial: { label: 'Trivial risk', className: 'bg-fill-2 text-fg-2' },
  low:     { label: 'Low risk',     className: 'bg-fill-2 text-fg-2' },
  medium:  { label: 'Medium risk',  className: 'bg-caution/12 text-caution' },
  high:    { label: 'High risk',    className: 'bg-danger/12 text-danger' },
};

export function ApprovalBell() {
  const t = useTranslation();
  const locale = useLocale();
  const [approvals, setApprovals] = useState<PendingApproval[]>([]);
  const [open, setOpen] = useState(false);
  const [expanded, setExpanded] = useState<Record<string, boolean>>({});
  const [processing, setProcessing] = useState<Record<string, boolean>>({});
  const containerRef = useRef<HTMLDivElement>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const panelId = useId();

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
  }, [load]);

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
      await (approve ? approveAction(id) : denyAction(id));
      setApprovals(prev => prev.filter(a => a.id !== id));
    } catch (err) {
      toast.error(t(approve ? 'Couldn’t approve the action.' : 'Couldn’t deny the action.'), {
        description: err instanceof Error && err.message ? err.message : t('Check that the ALP server is running, then try again.'),
      });
    } finally {
      setProcessing(p => ({ ...p, [id]: false }));
    }
  };

  const count = approvals.length;

  return (
    <div ref={containerRef} className="fixed top-2 end-12 z-40">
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
        {count > 0 && (
          <span
            aria-hidden="true"
            className="absolute -top-0.5 -end-0.5 flex h-4 min-w-4 items-center justify-center rounded-full bg-danger px-1 text-footnote leading-none font-semibold text-canvas tabular-nums"
          >
            {count > 99 ? '99+' : count.toLocaleString(locale)}
          </span>
        )}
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
                {approvals.map((action) => {
                  const tier = TIER_STYLES[action.tier] ?? TIER_STYLES.medium;
                  const isExpanded = !!expanded[action.id];
                  const isLoading = !!processing[action.id];
                  const hasPayload = Object.keys(action.payload ?? {}).length > 0;
                  const detailsId = `${panelId}-${action.id}`;

                  return (
                    <li key={action.id} className="border-b border-line-subtle px-4 py-3 last:border-b-0">
                      <div className="mb-1.5 flex items-center justify-between gap-2">
                        <span className="truncate font-mono text-footnote font-semibold text-fg">
                          {action.action_type}
                        </span>
                        <div className="flex shrink-0 items-center gap-2">
                          <span className={cn('rounded px-1.5 py-0.5 text-footnote font-medium', tier.className)}>
                            {t(tier.label)}
                          </span>
                          <span className="flex items-center gap-1 text-footnote text-fg-3">
                            <Clock size={11} aria-hidden="true" />
                            {relativeTime(Date.parse(action.created_at), locale)}
                          </span>
                        </div>
                      </div>

                      <p className="mb-2.5 text-callout leading-snug text-fg">{action.description}</p>

                      {hasPayload && (
                        <button
                          type="button"
                          aria-expanded={isExpanded}
                          aria-controls={detailsId}
                          className="mb-2 flex items-center gap-1 rounded text-footnote font-medium text-fg-2 hover:text-fg"
                          onClick={() => setExpanded(e => ({ ...e, [action.id]: !e[action.id] }))}
                        >
                          <ChevronDown size={12} aria-hidden="true" className={cn('transition-transform', isExpanded && 'rotate-180')} />
                          {isExpanded ? t('Hide Details') : t('Show Details')}
                        </button>
                      )}

                      {isExpanded && (
                        <pre
                          id={detailsId}
                          className="mb-2.5 overflow-x-auto rounded-lg bg-fill-1 p-2.5 font-mono text-footnote leading-normal break-all whitespace-pre-wrap text-fg-2"
                        >
                          {JSON.stringify(action.payload, null, 2)}
                        </pre>
                      )}

                      <div className="flex gap-2">
                        <button
                          type="button"
                          onClick={() => decide(action.id, false)}
                          disabled={isLoading}
                          aria-label={t('Deny {1}', { 1: action.action_type })}
                          className="flex h-8 flex-1 items-center justify-center gap-1.5 rounded-md border border-line text-xs font-semibold text-fg transition-colors hover:bg-fill-1 disabled:opacity-50"
                        >
                          <X size={13} aria-hidden="true" />
                          {t('Deny')}
                        </button>
                        <button
                          type="button"
                          onClick={() => decide(action.id, true)}
                          disabled={isLoading}
                          aria-label={t('Approve {1}', { 1: action.action_type })}
                          className="flex h-8 flex-1 items-center justify-center gap-1.5 rounded-md bg-tint text-xs font-semibold text-on-tint transition-colors hover:bg-tint-hover disabled:opacity-50"
                        >
                          <Check size={13} aria-hidden="true" />
                          {t('Approve')}
                        </button>
                      </div>
                    </li>
                  );
                })}
              </ul>
            )}
          </div>
        </div>
      )}
    </div>
  );
}

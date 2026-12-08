import { useCallback, useId, useRef, useState, type ReactNode, type RefObject } from 'react';
import { AlertTriangle, Info, Loader2 } from 'lucide-react';
import { useTranslation } from '@/lib/i18n';
import { ApiError, type AgentPlan } from '@/lib/api';
import { agentPlanText, isRevisionConflict, type GrantNames } from '@/lib/agent-plan';
import { operatorRefusal } from '@/lib/operator-access';
import type { Translate } from '@/lib/locale';
import { Button } from '@/components/ui/button';
import { Dialog, DialogContent, DialogDescription, DialogTitle } from '@/components/ui/dialog';
import { OperatorRefusalNotice } from '@/components/operator/OperatorNotice';

/** What every server plan says: whether it changes anything, and the revision it was made for. */
export interface ReviewablePlan {
  empty: boolean;
  expected_revision: number | null;
}

/** Where a review stands: the server's plan is loading, shown, being applied, or failed. */
export type PlanReviewState<P extends ReviewablePlan = AgentPlan> =
  | { step: 'closed' }
  | { step: 'loading' }
  | { step: 'review'; plan: P }
  | { step: 'applying'; plan: P }
  | { step: 'conflict' }
  | {
    step: 'error';
    message: string;
    plan: P | null;
    /** The server refused for want of the operator: sign in (`signed-out`), or it offers no sessions. */
    operator?: 'signed-out' | 'unavailable' | null;
  };

/** A change to preview with `dry_run`, then apply with the plan's revision. */
export interface PlannedChange<P extends ReviewablePlan = AgentPlan> {
  /** Translated dialog title, such as “Review the change”. */
  title: string;
  /** Translated text under the title. */
  description?: string;
  /** Translated label of the apply button: names the action. */
  applyLabel: string;
  destructive?: boolean;
  /** The revision of what the person saw when they made the change. */
  revision: number | null;
  /** The plan, prepared against `revision` (null: the current one). */
  preview: (revision: number | null) => Promise<P>;
  /** Applies the plan the person reviewed, with `plan.expected_revision`. */
  apply: (plan: P) => Promise<unknown>;
  /** Names for grant IDs in the plan. */
  names?: GrantNames;
  /** Translated text for a change made elsewhere meanwhile; the agent wording when left out. */
  conflictMessage?: string;
  /** What to say when the preview or apply failed; `planErrorMessage` when left out. */
  errorMessage?: (error: unknown) => string;
  /** Shows the plan. An agent's plan is shown without it; every other plan needs one. */
  renderPlan?: (plan: P) => ReactNode;
}

const isAgentPlan = (plan: ReviewablePlan): plan is AgentPlan => 'grants' in plan && 'diff' in plan;

/** What to say when a preview or apply failed, other than a revision conflict. */
export function planErrorMessage(error: unknown, t: Translate): string {
  if (!(error instanceof ApiError)) {
    return error instanceof Error && error.message ? error.message : t('Something went wrong. Try again.');
  }
  switch (error.code) {
    case 'unreachable':
      return t('Couldn’t reach the ALP server. Check that it’s running, then try again.');
    case 'operator_required':
      return t('Sign in as the operator to do this.');
    case 'operator_unavailable':
      return t('This server doesn’t offer operator sessions, so this can’t be changed from here.');
    case 'agent_not_found':
      return t('This agent no longer exists.');
    case 'agent_archived':
      return t('This agent is archived, so it can’t be changed.');
    case 'connector_not_connected':
      return t('Connect the connector on the Connectors page first, then grant it.');
    default:
      return error.message || t('Something went wrong. Try again.');
  }
}

/**
 * Runs a planned change: preview, review, apply. A revision conflict
 * reloads the caller's data (`onConflict`) and offers to review the change
 * again against the agent as it is now.
 */
export function usePlanReview<P extends ReviewablePlan = AgentPlan>({
  onApplied,
  onConflict,
}: {
  onApplied: (plan: P) => void | Promise<void>;
  onConflict?: () => void | Promise<void>;
}) {
  const t = useTranslation();
  const [change, setChange] = useState<PlannedChange<P> | null>(null);
  const [state, setState] = useState<PlanReviewState<P>>({ step: 'closed' });
  const request = useRef(0);
  const describe = useCallback(
    (next: PlannedChange<P>, error: unknown) => (next.errorMessage ? next.errorMessage(error) : planErrorMessage(error, t)),
    [t],
  );

  const conflict = useCallback(async () => {
    setState({ step: 'conflict' });
    await onConflict?.();
  }, [onConflict]);

  const preview = useCallback(async (next: PlannedChange<P>, revision: number | null) => {
    const id = ++request.current;
    setState({ step: 'loading' });
    try {
      const plan = await next.preview(revision);
      if (id === request.current) setState({ step: 'review', plan });
    } catch (error) {
      if (id !== request.current) return;
      if (isRevisionConflict(error)) await conflict();
      else setState({ step: 'error', message: describe(next, error), plan: null, operator: operatorRefusal(error) });
    }
  }, [conflict, describe]);

  const start = useCallback((next: PlannedChange<P>) => {
    setChange(next);
    void preview(next, next.revision);
  }, [preview]);

  const apply = useCallback(async () => {
    if (!change || (state.step !== 'review' && state.step !== 'error') || !('plan' in state) || !state.plan) return;
    const plan = state.plan;
    const id = ++request.current;
    setState({ step: 'applying', plan });
    try {
      await change.apply(plan);
      if (id !== request.current) return;
      setState({ step: 'closed' });
      await onApplied(plan);
    } catch (error) {
      if (id !== request.current) return;
      if (isRevisionConflict(error)) await conflict();
      else setState({ step: 'error', message: describe(change, error), plan, operator: operatorRefusal(error) });
    }
  }, [change, conflict, describe, onApplied, state]);

  const close = useCallback(() => {
    ++request.current;
    setState({ step: 'closed' });
  }, []);

  const dialog = (
    <PlanReviewDialog<P>
      state={state}
      change={change}
      onApply={() => void apply()}
      onReviewAgain={() => change && void preview(change, null)}
      onClose={close}
    />
  );
  return { start, dialog, state, close };
}

/** The plan as lists: changes, the server's warnings and slot hints. */
export function PlanSummary({ plan, names }: { plan: AgentPlan; names?: GrantNames }) {
  const t = useTranslation();
  const text = agentPlanText(plan, t, names);
  const changesId = useId();
  if (text.empty && !text.warnings.length) {
    return <p className="text-sm text-fg-2">{t('Nothing changes.')}</p>;
  }
  return (
    <div className="space-y-3">
      {text.changes.length > 0 && (
        <div>
          <h3 id={changesId} className="mb-1 text-xs font-semibold text-fg-2">{t('What will change')}</h3>
          <ul aria-labelledby={changesId} className="list-disc space-y-1 ps-5 text-sm text-fg">
            {text.changes.map((line, index) => (
              <li key={index} dir="auto" className="[overflow-wrap:anywhere]">{line}</li>
            ))}
          </ul>
        </div>
      )}
      {text.warnings.length > 0 && (
        <ul aria-label={t('Warnings')} className="space-y-1 rounded-lg border border-caution/25 bg-caution/10 px-3 py-2 text-sm text-caution">
          {text.warnings.map((warning, index) => (
            <li key={index} className="flex items-start gap-2">
              <AlertTriangle size={14} aria-hidden="true" className="mt-0.5 shrink-0" />
              <span dir="auto" className="[overflow-wrap:anywhere]">{warning}</span>
            </li>
          ))}
        </ul>
      )}
      {text.hints.length > 0 && (
        <ul aria-label={t('Skill MCP slots')} className="space-y-1 rounded-lg border border-line bg-fill-1 px-3 py-2 text-sm text-fg-2">
          {text.hints.map((hint, index) => (
            <li key={index} className="flex items-start gap-2">
              <Info size={14} aria-hidden="true" className="mt-0.5 shrink-0" />
              <span dir="auto" className="[overflow-wrap:anywhere]">{hint}</span>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

/** The review's content and buttons, without the dialog around it. */
export function PlanReviewBody<P extends ReviewablePlan = AgentPlan>({
  state,
  change,
  onApply,
  onReviewAgain,
  onClose,
  cancelRef,
}: {
  state: PlanReviewState<P>;
  change: PlannedChange<P> | null;
  onApply: () => void;
  onReviewAgain: () => void;
  onClose: () => void;
  cancelRef?: RefObject<HTMLButtonElement | null>;
}) {
  const t = useTranslation();
  const plan = state.step === 'review' || state.step === 'applying' || state.step === 'error' ? ('plan' in state ? state.plan : null) : null;
  const applying = state.step === 'applying';
  let body: ReactNode = null;
  if (state.step === 'loading') {
    body = (
      <p role="status" className="flex items-center gap-2 text-sm text-fg-2">
        <Loader2 size={14} aria-hidden="true" className="animate-spin text-tint" />
        {t('Checking the change…')}
      </p>
    );
  } else if (state.step === 'conflict') {
    body = (
      <p role="alert" className="text-sm text-fg">
        {change?.conflictMessage
          ?? t('This agent was changed elsewhere, for example in chat or another window. ALP loaded the latest version. Review the change again before you apply it.')}
      </p>
    );
  }
  // Applying again can't help on a server that offers no operator sessions.
  const canApply = !!plan && (state.step === 'review' || (state.step === 'error' && state.operator !== 'unavailable')) && !plan.empty;
  const renderPlan = change?.renderPlan;
  return (
    <>
      {body}
      {plan && (renderPlan
        ? renderPlan(plan)
        : isAgentPlan(plan) && <PlanSummary plan={plan} names={change?.names} />)}
      {state.step === 'error' && (state.operator ? (
        <OperatorRefusalNotice refusal={state.operator} message={state.message} onNavigate={onClose} />
      ) : (
        <p role="alert" className="text-sm text-danger">{state.message}</p>
      ))}
      <div className="flex flex-col-reverse gap-2 sm:flex-row sm:justify-end">
        <Button ref={cancelRef} variant="outline" size="lg" className="px-4" onClick={onClose} disabled={applying}>
          {plan?.empty ? t('Close') : t('Cancel')}
        </Button>
        {state.step === 'conflict' ? (
          <Button size="lg" className="px-4" onClick={onReviewAgain}>{t('Review Again')}</Button>
        ) : (
          (plan === null || !plan.empty) && (
            <Button
              size="lg"
              variant={change?.destructive ? 'destructive' : 'default'}
              className="px-4"
              onClick={onApply}
              disabled={!canApply}
              focusableWhenDisabled
            >
              {applying && <Loader2 aria-hidden="true" className="animate-spin" />}
              {change?.applyLabel ?? t('Apply')}
            </Button>
          )
        )}
      </div>
    </>
  );
}

/** The review in a dialog. Escape and the close button cancel; nothing applies until Apply. */
export function PlanReviewDialog<P extends ReviewablePlan = AgentPlan>({
  state,
  change,
  onApply,
  onReviewAgain,
  onClose,
}: {
  state: PlanReviewState<P>;
  change: PlannedChange<P> | null;
  onApply: () => void;
  onReviewAgain: () => void;
  onClose: () => void;
}) {
  const cancelRef = useRef<HTMLButtonElement>(null);
  const open = state.step !== 'closed' && change !== null;
  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        if (!next && state.step !== 'applying') onClose();
      }}
    >
      <DialogContent
        className="max-h-[85vh] overflow-y-auto sm:max-w-lg"
        initialFocus={change?.destructive ? cancelRef : undefined}
      >
        <div className="pe-8">
          <DialogTitle>{change?.title}</DialogTitle>
          {change?.description && <DialogDescription className="mt-1">{change.description}</DialogDescription>}
        </div>
        <PlanReviewBody<P>
          state={state}
          change={change}
          onApply={onApply}
          onReviewAgain={onReviewAgain}
          onClose={onClose}
          cancelRef={cancelRef}
        />
      </DialogContent>
    </Dialog>
  );
}

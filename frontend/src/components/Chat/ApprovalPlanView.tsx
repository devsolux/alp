import { useId } from 'react';
import { AlertTriangle } from 'lucide-react';
import { useTranslation } from '@/lib/i18n';
import type { ApprovalPlan } from '@/types';

/**
 * The change an approval would make: the summary, each change and the
 * warnings, as the server prepared them. Shown on the chat card and in the
 * Approval Bell, so the operator approves exactly what they read. The text
 * is the server's and is shown as plain text, never as markup.
 */
export function ApprovalPlanView({ plan }: { plan: ApprovalPlan }) {
  const t = useTranslation();
  const headingId = useId();
  return (
    <section
      aria-labelledby={headingId}
      className="mt-2 rounded-md border border-line-subtle bg-fill-1 px-2.5 py-2 text-footnote"
    >
      <h3 id={headingId} className="font-medium text-fg-2">{t('What will change')}</h3>
      {plan.summary && <p dir="auto" className="mt-0.5 font-medium text-fg [overflow-wrap:anywhere]">{plan.summary}</p>}
      {plan.changes.length > 0 && (
        <ul aria-label={t('Changes')} className="mt-1 list-disc space-y-0.5 ps-4 text-fg-2">
          {plan.changes.map((change, index) => (
            <li key={index} dir="auto" className="font-mono [overflow-wrap:anywhere]">{change}</li>
          ))}
        </ul>
      )}
      {plan.warnings.length > 0 && (
        <ul aria-label={t('Warnings')} className="mt-1.5 space-y-0.5 text-caution">
          {plan.warnings.map((warning, index) => (
            <li key={index} className="flex items-start gap-1.5">
              <AlertTriangle size={12} aria-hidden="true" className="mt-0.5 shrink-0" />
              <span dir="auto" className="[overflow-wrap:anywhere]">{warning}</span>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

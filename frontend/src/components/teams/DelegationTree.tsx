import { useLocale, useTranslation } from '@/lib/i18n';
import { formatTokens } from '@/lib/format';
import { excerpt, type DelegationNode } from '@/lib/team-run';
import type { ToolApproval } from '@/types';
import { ApprovalCard } from '@/components/Chat/ApprovalCard';
import { CopyableId, DelegationStatusPill } from './TeamParts';

const RESULT_PREVIEW_CHARS = 280;

/** Approval requests by delegation ID (`placeApprovals`), and whether they can still be decided. */
interface TreeApprovals {
  byDelegation: ReadonlyMap<string, readonly ToolApproval[]>;
  live: boolean;
}

const NO_APPROVALS: TreeApprovals = { byDelegation: new Map(), live: false };

function DelegationItem({ node, approvals }: { node: DelegationNode; approvals: TreeApprovals }) {
  const t = useTranslation();
  const locale = useLocale();
  const long = node.result.length > RESULT_PREVIEW_CHARS;
  const asked = approvals.byDelegation.get(node.id) ?? [];
  return (
    <li>
      <div className="rounded-lg border border-line bg-fill-1 p-2.5 text-sm">
        <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
          <span className="min-w-0 font-medium text-fg"><bdi>{node.agentName}</bdi></span>
          <DelegationStatusPill status={node.status} />
          {node.tokens !== null && (
            <span className="text-footnote text-fg-3 tabular-nums">{formatTokens(node.tokens, locale, t)}</span>
          )}
        </div>
        {node.task && (
          <p dir="auto" className="mt-1 text-callout text-fg-2 [overflow-wrap:anywhere]">
            <span className="sr-only">{t('Task:')} </span>
            {excerpt(node.task, 200)}
          </p>
        )}
        {node.reason && (
          <p dir="auto" className="mt-1 text-callout text-caution [overflow-wrap:anywhere]">{node.reason}</p>
        )}
        {asked.length > 0 && (
          <div className="mt-2 space-y-2">
            {asked.map((approval) => <ApprovalCard key={approval.id} approval={approval} live={approvals.live} />)}
          </div>
        )}
        {node.result && (long ? (
          <details className="mt-1.5 text-callout text-fg">
            <summary className="cursor-pointer text-fg-2">
              <span dir="auto">{excerpt(node.result, RESULT_PREVIEW_CHARS)}</span>
              <span className="ms-1 text-tint">{t('Show full result')}</span>
            </summary>
            <p dir="auto" className="mt-1 whitespace-pre-wrap [overflow-wrap:anywhere]">{node.result}</p>
          </details>
        ) : (
          <p dir="auto" className="mt-1.5 whitespace-pre-wrap text-callout text-fg [overflow-wrap:anywhere]">{node.result}</p>
        ))}
        {node.traceId && (
          <p className="mt-1.5 flex min-w-0 flex-wrap items-center gap-1.5 text-footnote text-fg-3">
            {t('Trace ID')}
            <CopyableId value={node.traceId} label={t('the trace ID of {1}’s task', { 1: node.agentName })} />
          </p>
        )}
      </div>
      {node.children.length > 0 && (
        <ul className="mt-2 space-y-2 border-s-2 border-line ps-3">
          {node.children.map((child) => <DelegationItem key={child.id} node={child} approvals={approvals} />)}
        </ul>
      )}
    </li>
  );
}

/**
 * The tasks a run handed out, nested under the task that handed them out:
 * who did it, how it ended and why, the tokens it used and its result. A
 * streamed run also shows each member's approval requests in its task.
 */
export function DelegationTree({
  nodes,
  label,
  emptyText,
  approvals = NO_APPROVALS,
}: {
  nodes: readonly DelegationNode[];
  label: string;
  emptyText: string;
  approvals?: TreeApprovals;
}) {
  if (nodes.length === 0) return <p className="text-sm text-fg-3">{emptyText}</p>;
  return (
    <ul aria-label={label} className="space-y-2">
      {nodes.map((node) => <DelegationItem key={node.id} node={node} approvals={approvals} />)}
    </ul>
  );
}

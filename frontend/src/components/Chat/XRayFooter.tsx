import { useId, useState, type ReactNode } from 'react';
import { ChevronDown } from 'lucide-react';
import type { TokenUsage, MessageTelemetry } from '../../types';
import { cn } from '../../lib/utils';

interface Props {
  usage?: TokenUsage;
  telemetry?: MessageTelemetry;
  isResearch?: boolean;
  /** Message actions (copy, read aloud) shown at the start of the row. */
  actions?: ReactNode;
}

function formatMs(ms: number): string {
  return ms < 1000 ? `${Math.round(ms)}ms` : `${(ms / 1000).toFixed(1)}s`;
}

export function XRayFooter({ usage, telemetry, isResearch = false, actions }: Props) {
  const [expanded, setExpanded] = useState(false);
  const detailsId = useId();

  // Build collapsed summary parts. For Deep Research responses we hide the
  // chat-side engine/model (which doesn't reflect the planner that actually
  // produced the answer) and label the response with the mode instead.
  const parts: string[] = [];
  if (isResearch) {
    parts.push('Deep Research');
  } else {
    if (telemetry?.engine) parts.push(telemetry.engine);
    if (telemetry?.model_id) parts.push(telemetry.model_id);
  }
  if (telemetry?.complexity_tier) parts.push(telemetry.complexity_tier);
  if (telemetry?.total_ms) parts.push(formatMs(telemetry.total_ms));
  if (usage && (usage.prompt_tokens || usage.completion_tokens)) {
    parts.push(`${usage.prompt_tokens + usage.completion_tokens} tokens`);
  }

  const hasTrace = parts.length > 0 || !!usage?.total_tokens;
  if (!hasTrace && !actions) return null;

  // Fallback: just show total tokens if no telemetry
  const summary = parts.length > 0 ? parts.join(' · ') : usage?.total_tokens ? `${usage.total_tokens} tokens` : '';

  // Build expanded rows
  const rows: Array<{ label: string; value: string; color?: string }> = [];
  if (isResearch) {
    rows.push({ label: 'Mode', value: 'Deep Research' });
  } else if (telemetry?.engine) {
    const modelDetail = telemetry.model_id || '';
    rows.push({ label: 'Engine', value: `${telemetry.engine}${modelDetail ? ` (${modelDetail})` : ''}` });
  }
  if (usage) {
    const tokenParts = [`${usage.completion_tokens} generated`, `${usage.prompt_tokens} prompt`];
    // Estimate thinking tokens: if total generated >> visible output, the
    // difference is internal reasoning (e.g. Qwen3.5 thinking mode).
    if (telemetry?.tokens_per_sec && telemetry.total_ms && usage.completion_tokens > 50) {
      const visibleEstimate = Math.ceil(
        (telemetry.total_ms / 1000) * telemetry.tokens_per_sec,
      );
      if (usage.completion_tokens > visibleEstimate * 1.5) {
        const thinking = usage.completion_tokens - visibleEstimate;
        tokenParts.push(`~${thinking} thinking`);
      }
    }
    rows.push({ label: 'Tokens', value: tokenParts.join(' \u00B7 ') });
  }
  if (telemetry?.complexity_tier) {
    rows.push({
      label: 'Complexity',
      value: `${telemetry.complexity_tier} (${telemetry.complexity_score?.toFixed(2)})`,
    });
  }
  if (telemetry?.suggested_max_tokens) {
    rows.push({ label: 'Token budget', value: `${telemetry.suggested_max_tokens}` });
  }
  if (telemetry?.tokens_per_sec) {
    rows.push({ label: 'Speed', value: `${Math.round(telemetry.tokens_per_sec)} tok/s` });
  }
  if (telemetry?.ttft_ms != null || telemetry?.total_ms != null) {
    const latencyParts: string[] = [];
    if (telemetry.ttft_ms != null) latencyParts.push(`TTFT ${formatMs(telemetry.ttft_ms)}`);
    if (telemetry.total_ms != null) latencyParts.push(`Total ${formatMs(telemetry.total_ms)}`);
    rows.push({ label: 'Latency', value: latencyParts.join(' \u00B7 ') });
  }

  return (
    <div className="mt-2">
      <div className="flex min-h-7 items-center gap-1">
        {actions}
        {summary && (
          <button
            type="button"
            onClick={() => rows.length > 0 && setExpanded(!expanded)}
            aria-expanded={rows.length > 0 ? expanded : undefined}
            aria-controls={rows.length > 0 ? detailsId : undefined}
            disabled={rows.length === 0}
            title={rows.length > 0 ? (expanded ? 'Hide details' : 'Show how this answer was made') : undefined}
            className="ml-1 inline-flex min-w-0 items-center gap-1.5 rounded-md px-1.5 py-1 text-left text-footnote text-fg-3 transition-colors enabled:hover:bg-fill-1 enabled:hover:text-fg-2 disabled:cursor-default"
          >
            <span className="truncate">{summary}</span>
            {rows.length > 0 && (
              <ChevronDown
                size={12}
                aria-hidden="true"
                className={cn('shrink-0 transition-transform', expanded && 'rotate-180')}
              />
            )}
          </button>
        )}
      </div>

      {expanded && rows.length > 0 && (
        <dl
          id={detailsId}
          className="mt-1 grid grid-cols-[auto_1fr] gap-x-4 gap-y-0.5 rounded-lg border border-line-subtle bg-fill-1 px-3 py-2 font-mono text-footnote"
        >
          {rows.map((row) => (
            <div key={row.label} className="contents">
              <dt className="text-fg-3">{row.label}</dt>
              <dd className="text-fg-2" style={row.color ? { color: row.color } : undefined}>
                {row.value}
              </dd>
            </div>
          ))}
        </dl>
      )}
    </div>
  );
}

import { useLocale, useTranslation } from '@/lib/i18n';
import { joinDetails, localeTag, type Locale } from '@/lib/locale';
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

/** The router's tiers (`alp.learning.routing.complexity`). */
const COMPLEXITY_LABELS: Readonly<Record<string, string>> = {
  trivial: 'Trivial',
  simple: 'Simple',
  moderate: 'Moderate',
  complex: 'Complex',
  very_complex: 'Very complex',
};

/** A duration in the reader's language: milliseconds below a second, then seconds. */
export function formatDuration(ms: number, locale: Locale): string {
  return Math.round(ms) < 1000
    ? new Intl.NumberFormat(localeTag(locale), { style: 'unit', unit: 'millisecond', unitDisplay: 'narrow', maximumFractionDigits: 0 }).format(ms)
    : new Intl.NumberFormat(localeTag(locale), {
        style: 'unit',
        unit: 'second',
        unitDisplay: 'narrow',
        minimumFractionDigits: 1,
        maximumFractionDigits: 1,
      }).format(ms / 1000);
}

export function XRayFooter({ usage, telemetry, isResearch = false, actions }: Props) {
  const t = useTranslation();
  const locale = useLocale();
  const [expanded, setExpanded] = useState(false);
  const detailsId = useId();
  const formatMs = (ms: number) => formatDuration(ms, locale);
  const complexity = telemetry?.complexity_tier
    && (COMPLEXITY_LABELS[telemetry.complexity_tier] ? t(COMPLEXITY_LABELS[telemetry.complexity_tier]) : telemetry.complexity_tier);
  const tokens = (count: number) => t.plural(count, '{1} token', '{1} tokens');

  // Build collapsed summary parts. For Deep Research responses we hide the
  // chat-side engine/model (which doesn't reflect the planner that actually
  // produced the answer) and label the response with the mode instead.
  const parts: string[] = [];
  if (isResearch) {
    parts.push(t('Deep Research'));
  } else {
    if (telemetry?.engine) parts.push(telemetry.engine);
    if (telemetry?.model_id) parts.push(telemetry.model_id);
  }
  if (complexity) parts.push(complexity);
  if (telemetry?.total_ms) parts.push(formatMs(telemetry.total_ms));
  if (usage && (usage.prompt_tokens || usage.completion_tokens)) {
    parts.push(tokens(usage.prompt_tokens + usage.completion_tokens));
  }

  const hasTrace = parts.length > 0 || !!usage?.total_tokens;
  if (!hasTrace && !actions) return null;

  // Fallback: just show total tokens if no telemetry
  const summary = parts.length > 0 ? joinDetails(parts, locale) : usage?.total_tokens ? tokens(usage.total_tokens) : '';

  // Build expanded rows
  const rows: Array<{ label: string; value: string; color?: string }> = [];
  if (isResearch) {
    rows.push({ label: t('Mode'), value: t('Deep Research') });
  } else if (telemetry?.engine) {
    const modelDetail = telemetry.model_id || '';
    rows.push({ label: t('Engine'), value: `${telemetry.engine}${modelDetail ? ` (${modelDetail})` : ''}` });
  }
  if (usage) {
    const tokenParts = [
      t('{1} generated', { 1: usage.completion_tokens }),
      t('{1} prompt', { 1: usage.prompt_tokens }),
    ];
    // Estimate thinking tokens: if total generated >> visible output, the
    // difference is internal reasoning (e.g. Qwen3.5 thinking mode).
    if (telemetry?.tokens_per_sec && telemetry.total_ms && usage.completion_tokens > 50) {
      const visibleEstimate = Math.ceil(
        (telemetry.total_ms / 1000) * telemetry.tokens_per_sec,
      );
      if (usage.completion_tokens > visibleEstimate * 1.5) {
        const thinking = usage.completion_tokens - visibleEstimate;
        tokenParts.push(t('~{1} thinking', { 1: thinking }));
      }
    }
    rows.push({ label: t('Tokens'), value: tokenParts.join(' \u00B7 ') });
  }
  if (telemetry && complexity) {
    rows.push({
      label: t('Complexity'),
      value: telemetry.complexity_score == null
        ? complexity
        : `${complexity} (${new Intl.NumberFormat(localeTag(locale), { minimumFractionDigits: 2, maximumFractionDigits: 2 }).format(telemetry.complexity_score)})`,
    });
  }
  if (telemetry?.suggested_max_tokens) {
    rows.push({ label: t('Token budget'), value: new Intl.NumberFormat(localeTag(locale)).format(telemetry.suggested_max_tokens) });
  }
  if (telemetry?.tokens_per_sec) {
    rows.push({ label: t('Speed'), value: t('{1} tok/s', { 1: Math.round(telemetry.tokens_per_sec) }) });
  }
  if (telemetry?.ttft_ms != null || telemetry?.total_ms != null) {
    const latencyParts: string[] = [];
    if (telemetry.ttft_ms != null) latencyParts.push(t('TTFT {1}', { 1: formatMs(telemetry.ttft_ms) }));
    if (telemetry.total_ms != null) latencyParts.push(t('Total {1}', { 1: formatMs(telemetry.total_ms) }));
    rows.push({ label: t('Latency'), value: latencyParts.join(' \u00B7 ') });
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
            title={rows.length > 0 ? (expanded ? t('Hide details') : t('Show how this answer was made')) : undefined}
            className="ms-1 inline-flex min-w-0 items-center gap-1.5 rounded-md px-1.5 py-1 text-start text-footnote text-fg-3 transition-colors enabled:hover:bg-fill-1 enabled:hover:text-fg-2 disabled:cursor-default"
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
                <bdi>{row.value}</bdi>
              </dd>
            </div>
          ))}
        </dl>
      )}
    </div>
  );
}

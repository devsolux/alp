import { useLocale, useTranslation } from '@/lib/i18n';
import { useId, useState } from 'react';
import { ChevronRight, Loader2, CheckCircle2, XCircle } from 'lucide-react';
import { cn } from '../../lib/utils';
import type { ToolCallInfo } from '../../types';
import { serializeToolCallArguments } from '../../lib/tool-call';
import { formatDuration } from './XRayFooter';

interface Props {
  toolCall: ToolCallInfo;
}

const statusConfig = {
  running: { icon: Loader2, className: 'text-tint animate-spin', label: 'Running' },
  success: { icon: CheckCircle2, className: 'text-positive', label: 'Succeeded' },
  error: { icon: XCircle, className: 'text-danger', label: 'Failed' },
};

function previewArgs(raw: string): string {
  if (!raw) return '';
  try {
    const parsed = JSON.parse(raw);
    if (parsed && typeof parsed === 'object') {
      const entries = Object.entries(parsed);
      if (entries.length === 0) return '';
      const [k, v] = entries[0];
      const valStr =
        typeof v === 'string' ? v : JSON.stringify(v);
      const trimmed = valStr.length > 40 ? `${valStr.slice(0, 40)}…` : valStr;
      return entries.length === 1 ? `${k}: ${trimmed}` : `${k}: ${trimmed}, …`;
    }
  } catch {
    /* fall through */
  }
  return raw.length > 60 ? `${raw.slice(0, 60)}…` : raw;
}

export function ToolCallCard({ toolCall }: Props) {
  const t = useTranslation();
  const locale = useLocale();
  const [expanded, setExpanded] = useState(false);
  const detailsId = useId();
  const config = statusConfig[toolCall.status];
  const StatusIcon = config.icon;
  // Persisted conversations may contain the pre-fix object payload despite
  // the TypeScript contract, so normalize again at the final render boundary.
  const argumentsText = serializeToolCallArguments(toolCall.arguments);
  const preview = previewArgs(argumentsText);

  return (
    <div className="overflow-hidden rounded-lg border border-line-subtle bg-fill-1 text-xs">
      <button
        type="button"
        onClick={() => setExpanded(!expanded)}
        aria-expanded={expanded}
        aria-controls={detailsId}
        className="flex w-full items-center gap-2 px-2.5 py-1.5 text-start transition-colors hover:bg-fill-2"
      >
        <ChevronRight
          size={12}
          aria-hidden="true"
          className={cn('shrink-0 text-fg-3 transition-transform', expanded ? 'rotate-90' : 'rtl:-scale-x-100')}
        />
        <StatusIcon size={13} aria-hidden="true" className={cn('shrink-0', config.className)} />
        <span className="sr-only">{`${t(config.label)}: `}</span>
        <span className="shrink-0 font-mono font-medium text-fg">{toolCall.tool}</span>
        {preview && !expanded && (
          <span className="truncate font-mono text-footnote text-fg-3">
            <span className="sr-only">, </span>
            {preview}
          </span>
        )}
        <div className="flex-1" />
        {toolCall.latency != null && (
          <span className="shrink-0 text-footnote text-fg-3 tabular-nums">
            <span className="sr-only">, </span>
            {formatDuration(toolCall.latency, locale)}
          </span>
        )}
      </button>
      {expanded && (
        <div id={detailsId} className="border-t border-line-subtle px-2.5 pt-0.5 pb-2">
          {argumentsText && (
            <div className="mt-1.5">
              <div className="mb-1 text-footnote font-medium text-fg-3">{t('Arguments')}</div>
              <pre className="max-h-[120px] overflow-auto rounded-md bg-code p-2 font-mono text-footnote whitespace-pre-wrap break-all text-fg-2">
                {formatJson(argumentsText)}
              </pre>
            </div>
          )}
          {toolCall.result && (
            <div className="mt-1.5">
              <div className="mb-1 text-footnote font-medium text-fg-3">{t('Result')}</div>
              <pre className="max-h-[180px] overflow-auto rounded-md bg-code p-2 font-mono text-footnote whitespace-pre-wrap break-words text-fg-2">
                {toolCall.result}
              </pre>
            </div>
          )}
        </div>
      )}
    </div>
  );
}

function formatJson(raw: string): string {
  try {
    return JSON.stringify(JSON.parse(raw), null, 2);
  } catch {
    return raw;
  }
}

import { useLocale, useTranslation } from '@/lib/i18n';
import { joinDetails, localeTag, type Locale, type Translate } from '@/lib/locale';
import { useEffect, useId, useRef, useState } from 'react';
import { ChevronDown, ChevronUp } from 'lucide-react';
import type { ResearchSearchTrace, TimeRange } from '../../types';
import { cn } from '@/lib/utils';

interface Props {
  traces: ResearchSearchTrace[];
  isLive: boolean;
  hasContent: boolean;
}

function fmtDate(iso: string, locale: Locale): string | null {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return null;
  return d.toLocaleDateString(localeTag(locale), { month: 'short', day: 'numeric' });
}

function formatTimeRange(tr: TimeRange | string | undefined, locale: Locale, t: Translate): string | null {
  if (!tr) return null;
  if (typeof tr === 'string') return tr.trim() || null;
  const start = tr.start ? fmtDate(tr.start, locale) : null;
  const end = tr.end ? fmtDate(tr.end, locale) : null;
  if (start && end) return start === end ? start : `${start} – ${end}`;
  if (start) return t('after {1}', { 1: start });
  if (end) return t('before {1}', { 1: end });
  return null;
}

function formatHits(hits: number, t: Translate): string {
  return t.plural(hits, '{1} result', '{1} results');
}

function summarizeTraces(traces: ResearchSearchTrace[], t: Translate): string {
  const n = traces.length;
  const hits = traces.reduce((s, t) => s + (t.numHits ?? 0), 0);
  const searchLabel = t.plural(n, '{1} search', '{1} searches');
  if (hits === 0) return searchLabel;
  return `${searchLabel} · ${formatHits(hits, t)}`;
}

function StatusLine({ text }: { text: string }) {
  return (
    <div role="status" className="animate-pulse text-xs leading-relaxed text-fg-3 motion-reduce:animate-none">
      {text}
    </div>
  );
}

/** The step marker that sits on the vertical rail. */
function StepDot({ active }: { active: boolean }) {
  return (
    <div
      aria-hidden="true"
      className={cn(
        'absolute start-0 top-[7px] size-1.5 -translate-x-[3px] rounded-full transition-colors rtl:translate-x-[3px]',
        active ? 'bg-tint ring-3 ring-tint-soft' : 'bg-fg-3/60',
      )}
    />
  );
}

function TimelineStep({
  index,
  trace,
  isLive,
}: {
  index: number;
  trace: ResearchSearchTrace;
  isLive: boolean;
}) {
  const t = useTranslation();
  const locale = useLocale();
  const pending = trace.status === 'pending';
  const active = pending && isLive;
  const meta: string[] = [];
  if (trace.person) meta.push(t('Person: {1}', { 1: trace.person }));
  const formattedTime = formatTimeRange(trace.timeRange, locale, t);
  if (formattedTime) meta.push(t('Time: {1}', { 1: formattedTime }));

  return (
    <li className="relative ps-4">
      <StepDot active={active} />

      <div className={cn('mb-0.5 text-footnote font-medium', active ? 'text-tint' : 'text-fg-3')}>
        {t('Search {1}', { 1: index })}
        {active && <span className="sr-only"> {t('(searching)')}</span>}
      </div>

      <div dir="auto" className="text-sm font-medium text-fg">{t('“{1}”', { 1: trace.query })}</div>

      {meta.length > 0 && <div className="mt-0.5 text-footnote text-fg-3">{meta.join(' · ')}</div>}

      {active ? (
        <div aria-hidden="true" className="relative mt-2 h-px overflow-hidden bg-line">
          <div className="research-shimmer absolute inset-y-0 w-1/4 bg-tint" />
        </div>
      ) : trace.numHits != null ? (
        <div className="mt-1 text-footnote text-fg-3">
          {formatHits(trace.numHits, t)}
        </div>
      ) : null}

      {trace.topTitles && trace.topTitles.length > 0 && (
        <div className="mt-0.5 truncate text-footnote text-fg-3">{joinDetails(trace.topTitles.slice(0, 2), locale)}</div>
      )}
    </li>
  );
}

export function ResearchTimeline({ traces, isLive, hasContent }: Props) {
  const t = useTranslation();
  const showAnalyzing = isLive && traces.length === 0 && !hasContent;
  const allComplete =
    traces.length > 0 && traces.every((t) => t.status === 'complete');
  const showSynthesizing = isLive && allComplete && !hasContent;

  // Auto-collapse the timeline the moment synthesis text begins streaming.
  // Subsequent user toggles win — we only fire the auto-collapse once per
  // false→true transition of hasContent.
  const [expanded, setExpanded] = useState(true);
  const listId = useId();
  const prevHasContent = useRef(false);
  useEffect(() => {
    if (hasContent && !prevHasContent.current) {
      setExpanded(false);
    }
    prevHasContent.current = hasContent;
  }, [hasContent]);

  if (!showAnalyzing && traces.length === 0) return null;

  // No collapse affordance before any traces have arrived — just the
  // analyzing status sitting alone.
  if (traces.length === 0) {
    return (
      <div className="mb-4">
        <div className="relative ps-4">
          <StepDot active />
          <StatusLine text={t('Analyzing query…')} />
        </div>
      </div>
    );
  }

  const summary = summarizeTraces(traces, t);
  const Chevron = expanded ? ChevronUp : ChevronDown;

  return (
    <div className="mb-4">
      <button
        type="button"
        onClick={() => setExpanded((e) => !e)}
        aria-expanded={expanded}
        aria-controls={listId}
        className="mb-2 flex items-center gap-2 rounded text-footnote text-fg-3 transition-colors hover:text-fg-2"
      >
        <span>{summary}</span>
        <Chevron size={12} aria-hidden="true" />
      </button>

      {expanded && (
        <div className="relative" id={listId}>
          <div aria-hidden="true" className="absolute inset-y-1 start-0 w-px bg-line" />
          <ol className="flex flex-col gap-3" aria-label={t('Searches')}>
            {traces.map((t, i) => (
              <TimelineStep
                key={t.id}
                index={i + 1}
                trace={t}
                isLive={isLive}
              />
            ))}

            {showSynthesizing && (
              <li className="relative ps-4">
                <StepDot active />
                <StatusLine text={t('Synthesizing findings…')} />
              </li>
            )}
          </ol>
        </div>
      )}
    </div>
  );
}

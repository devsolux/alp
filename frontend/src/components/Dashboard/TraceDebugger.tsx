import { useLocale, useTranslation } from '@/lib/i18n';
import { localeTag, type Locale } from '@/lib/locale';
import { useState, useEffect, useId } from 'react';
import { GitBranch, Clock, ChevronRight, ChevronDown } from 'lucide-react';
import { fetchTraces, type TraceStep, type TraceSummary } from '@/lib/api';
import { errorText } from '@/lib/error-text';
import { TracesSetting } from '@/components/TracesSetting';

/** The English source; the panel translates it when it renders. */
export const TRACES_LOAD_ERROR = 'Couldn’t load traces. Check that the ALP server is running, then reopen this page.';

/** A duration in whole milliseconds, in the interface language: "1,234 ms", "1.234 ms", "1 234 мс". */
export function formatDurationMs(ms: number, locale: Locale): string {
  return new Intl.NumberFormat(localeTag(locale), { style: 'unit', unit: 'millisecond', unitDisplay: 'short', maximumFractionDigits: 0 })
    .format(ms);
}

/** Loads recent traces. Resolves to the traces, or to an error message to show. */
export async function loadTraces(): Promise<{ traces: TraceSummary[]; error: string | null }> {
  try {
    return { traces: await fetchTraces(50), error: null };
  } catch {
    return { traces: [], error: TRACES_LOAD_ERROR };
  }
}

/** Badge colours per step type. Each pairs a status token with its own tint. */
const STEP_CLASSES: Record<string, { badge: string; dot: string }> = {
  route: { badge: 'bg-fill-2 text-fg', dot: 'bg-chart-1' },
  retrieve: { badge: 'bg-positive/10 text-positive', dot: 'bg-positive' },
  generate: { badge: 'bg-caution/10 text-caution', dot: 'bg-caution' },
  tool_call: { badge: 'bg-agent-soft text-agent', dot: 'bg-agent' },
  respond: { badge: 'bg-agent-soft text-agent', dot: 'bg-agent' },
};

const DEFAULT_STEP_CLASSES = { badge: 'bg-fill-2 text-fg-2', dot: 'bg-fg-3' };

function StepBadge({ type }: { type: string }) {
  const classes = STEP_CLASSES[type] ?? DEFAULT_STEP_CLASSES;
  return (
    <span className={`inline-flex items-center gap-1.5 rounded-full px-2 py-0.5 text-xs font-medium ${classes.badge}`}>
      <span aria-hidden="true" className={`size-1.5 rounded-full ${classes.dot}`} />
      {type}
    </span>
  );
}

export function TraceCard({ trace, isActive, onClick }: { trace: TraceSummary; isActive: boolean; onClick: () => void }) {
  const t = useTranslation();
  const locale = useLocale();
  const totalMs = trace.steps.reduce((sum, s) => sum + (s.duration_ms ?? 0), 0);

  return (
    <button
      type="button"
      onClick={onClick}
      aria-current={isActive ? 'true' : undefined}
      className={`w-full cursor-pointer rounded-lg border p-3 text-start transition-colors motion-reduce:transition-none ${
        isActive ? 'border-line bg-fill-2' : 'border-transparent hover:bg-fill-1'
      }`}
    >
      <div className="mb-1 truncate text-sm text-fg">
        {trace.query || t('Untitled query')}
      </div>
      <div className="flex items-center gap-2 text-xs text-fg-2 tabular-nums">
        <span>{t.plural(trace.steps.length, '{1} step', '{1} steps')}</span>
        <span aria-hidden="true">&middot;</span>
        <span>{formatDurationMs(totalMs, locale)}</span>
        {trace.created_at && (
          <>
            <span aria-hidden="true">&middot;</span>
            <span>{new Date(trace.created_at).toLocaleTimeString(localeTag(locale))}</span>
          </>
        )}
      </div>
    </button>
  );
}

export function StepDetail({ step, index }: { step: TraceStep; index: number }) {
  const t = useTranslation();
  const locale = useLocale();
  const [expanded, setExpanded] = useState(false);
  const detailsId = useId();
  const dataEntries = Object.entries(step.data ?? {}).filter(([_, v]) => v != null);
  const hasDetails = dataEntries.length > 0;

  return (
    <div className="overflow-hidden rounded-lg border border-line">
      <button
        type="button"
        onClick={() => setExpanded(!expanded)}
        aria-expanded={hasDetails ? expanded : undefined}
        aria-controls={hasDetails && expanded ? detailsId : undefined}
        disabled={!hasDetails}
        className="flex w-full cursor-pointer items-center gap-2 bg-fill-1 px-3 py-2 text-sm transition-colors hover:bg-fill-2 disabled:cursor-default disabled:hover:bg-fill-1 motion-reduce:transition-none"
      >
        {hasDetails
          ? (expanded ? <ChevronDown size={14} aria-hidden="true" /> : <ChevronRight size={14} aria-hidden="true" className="rtl:-scale-x-100" />)
          : <span aria-hidden="true" className="w-3.5" />}
        {/* Screen readers hear "Step 2"; the list shows the number alone. */}
        <span className="font-mono text-xs text-fg-2">
          <span className="sr-only">{t('Step {1}', { 1: index + 1 })}</span>
          <span aria-hidden="true">{new Intl.NumberFormat(localeTag(locale)).format(index + 1)}</span>
        </span>
        <StepBadge type={step.step_type} />
        <span className="flex-1" />
        <span className="flex items-center gap-1 font-mono text-xs text-fg-2 tabular-nums">
          <Clock size={10} aria-hidden="true" />
          {formatDurationMs(step.duration_ms ?? 0, locale)}
        </span>
      </button>
      {expanded && hasDetails && (
        <dl id={detailsId} className="border-t border-line px-3 py-2 text-xs">
          {dataEntries.map(([key, value]) => (
            <div key={key} className="flex gap-2 py-1">
              <dt className="min-w-20 shrink-0 font-mono text-fg-2">{key}</dt>
              <dd className="min-w-0 break-words text-fg select-text">
                {typeof value === 'object' ? JSON.stringify(value) : String(value)}
              </dd>
            </div>
          ))}
        </dl>
      )}
    </div>
  );
}

function PanelHeading() {
  const t = useTranslation();
  return (
    <h2 id="trace-debugger-heading" className="panel-label mb-4 flex items-center gap-2">
      <GitBranch size={12} aria-hidden="true" className="text-fg-2" />
      {t('Trace Debugger')}
    </h2>
  );
}

export function TraceDebugger() {
  const t = useTranslation();
  const [traces, setTraces] = useState<TraceSummary[]>([]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    void loadTraces().then((loaded) => {
      if (cancelled) return;
      setTraces(loaded.traces);
      setError(loaded.error);
    });
    return () => { cancelled = true; };
  }, []);

  const selected = traces.find((t) => t.id === selectedId);

  if (error) {
    return (
      <section aria-labelledby="trace-debugger-heading" className="panel p-6">
        <PanelHeading />
        <div role="alert" className="flex h-48 items-center justify-center text-center text-sm text-fg-2">
          {errorText(error, t)}
        </div>
      </section>
    );
  }

  return (
    <section aria-labelledby="trace-debugger-heading" className="panel p-6">
      <PanelHeading />

      {traces.length === 0 ? (
        <div className="flex h-48 items-center justify-center text-center text-sm text-fg-2">
          <p className="max-w-prose">{t('No traces yet.')} <TracesSetting /></p>
        </div>
      ) : (
        <div className="flex h-80 gap-4">
          {/* Trace list */}
          <ul aria-label={t('Recent traces')} className="flex w-1/3 flex-col gap-1 overflow-y-auto border-e border-line pe-2">
            {traces.map((trace) => (
              <li key={trace.id}>
                <TraceCard
                  trace={trace}
                  isActive={trace.id === selectedId}
                  onClick={() => setSelectedId(trace.id)}
                />
              </li>
            ))}
          </ul>

          {/* Trace detail */}
          <div className="flex-1 overflow-y-auto">
            {selected ? (
              <div className="flex flex-col gap-2">
                <h3 className="mb-2 text-sm font-medium text-fg">{selected.query}</h3>
                {selected.steps.map((step, i) => (
                  <StepDetail key={i} step={step} index={i} />
                ))}
              </div>
            ) : (
              <div className="flex h-full items-center justify-center text-sm text-fg-2">{t('Select a trace to see its steps.')}</div>
            )}
          </div>
        </div>
      )}
    </section>
  );
}

import { useLocale, useTranslation } from '@/lib/i18n';
import { useState, useEffect, useCallback, useId, type ReactNode } from 'react';
import { X } from 'lucide-react';
import { formatTokenCount } from '@/lib/format';
import { useAppStore } from '../../lib/store';
import { getBase, authHeaders } from '../../lib/api';
import { localeTag } from '@/lib/locale';

interface EnergyData {
  total_energy_j?: number;
  energy_per_token_j?: number;
  avg_power_w?: number;
  cpu_temp_c?: number | null;
  gpu_temp_c?: number | null;
}

interface TelemetryStats {
  total_requests?: number;
  total_tokens?: number;
}

export function SystemPanel() {
  const t = useTranslation();
  const locale = useLocale();
  const count = new Intl.NumberFormat(localeTag(locale));
  const oneDecimal = new Intl.NumberFormat(localeTag(locale), { minimumFractionDigits: 1, maximumFractionDigits: 1 });
  const usage = useAppStore((s) => s.usage);
  const toggleSystemPanel = useAppStore((s) => s.toggleSystemPanel);
  const liveEnergy = useAppStore((s) => s.liveEnergy);
  const [energy, setEnergy] = useState<EnergyData | null>(null);
  const [telemetry, setTelemetry] = useState<TelemetryStats | null>(null);

  const fetchData = useCallback(async () => {
    try {
      const base = getBase();
      const [energyRes, telRes] = await Promise.allSettled([
        fetch(`${base}/v1/telemetry/energy`, { headers: authHeaders() }).then((r) => (r.ok ? r.json() : null)),
        fetch(`${base}/v1/telemetry/stats`, { headers: authHeaders() }).then((r) => (r.ok ? r.json() : null)),
      ]);
      if (energyRes.status === 'fulfilled' && energyRes.value) {
        setEnergy(energyRes.value as EnergyData);
      }
      if (telRes.status === 'fulfilled' && telRes.value) {
        setTelemetry(telRes.value as TelemetryStats);
      }
    } catch {
      // best-effort
    }
  }, []);

  useEffect(() => {
    fetchData();
    const interval = setInterval(fetchData, 3000);
    return () => clearInterval(interval);
  }, [fetchData]);

  // Re-fetch energy/telemetry when usage updates (after a chat message)
  useEffect(() => {
    if (usage) fetchData();
  }, [usage, fetchData]);

  return (
    <aside
      aria-label={t('System')}
      // Beside the chat where there is room, over it in a narrow window.
      className="z-14 h-full w-[284px] shrink-0 p-2 max-md:absolute max-md:inset-y-0 max-md:end-0 md:ps-0"
    >
      <div className="flex h-full flex-col overflow-y-auto rounded-2xl border border-line bg-chrome shadow-sm max-md:glass-chrome max-md:shadow-overlay">
        {/* The approvals bell sits in the corner to the right. */}
        <div className="flex h-10 shrink-0 items-center justify-between ps-4 pe-11">
          <h2 className="text-sm font-semibold text-fg">{t('System')}</h2>
          <button
            type="button"
            onClick={toggleSystemPanel}
            className="inline-flex size-8 items-center justify-center rounded-lg text-fg-2 transition-colors hover:bg-fill-2 hover:text-fg"
            title={t('Close panel')}
            aria-label={t('Close system panel')}
          >
            <X size={16} aria-hidden="true" />
          </button>
        </div>

        <div className="flex flex-col gap-5 px-3 pt-2 pb-4">
          <StatList title={t('Session')}>
            <Stat label={t('Requests')} value={count.format(usage?.total_calls ?? telemetry?.total_requests ?? 0)} />
            <Stat label={t('Tokens')} value={formatTokenCount(usage?.total_tokens ?? telemetry?.total_tokens ?? 0, locale)} />
            <Stat label={t('Input Tokens')} value={formatTokenCount(usage?.total_prompt_tokens ?? 0, locale)} />
            <Stat label={t('Output Tokens')} value={formatTokenCount(usage?.total_completion_tokens ?? 0, locale)} />
          </StatList>

          <StatList title={t('Device')}>
            {energy?.cpu_temp_c != null && (
              <Stat label={t('CPU Temp')} value={count.format(Math.round(energy.cpu_temp_c))} unit={t('{1} °C')} />
            )}
            {energy?.gpu_temp_c != null && (
              <Stat label={t('GPU Temp')} value={count.format(Math.round(energy.gpu_temp_c))} unit={t('{1} °C')} />
            )}
            <Stat
              label={t('Power')}
              value={oneDecimal.format(liveEnergy?.power_w ?? energy?.avg_power_w ?? 0)}
              unit={t('{1} W')}
            />
            <Stat
              label={t('Energy')}
              value={oneDecimal.format((liveEnergy?.energy_j ?? energy?.total_energy_j ?? 0) / 1000)}
              unit={t('{1} kJ')}
            />
          </StatList>
        </div>
      </div>
    </aside>
  );
}

/** A titled group of figures, as an inset list. */
function StatList({ title, children }: { title: string; children: ReactNode }) {
  const headingId = useId();
  return (
    <section aria-labelledby={headingId}>
      <h3 id={headingId} className="mb-1.5 px-1 text-footnote font-semibold text-fg-2">{title}</h3>
      <dl className="rounded-xl border border-line-subtle bg-elevated px-3">{children}</dl>
    </section>
  );
}

function Stat({
  label,
  value,
  unit = '{1}',
}: {
  label: string;
  value: string;
  /** Translated pattern with `{1}` where the number goes, such as "{1} W". */
  unit?: string;
}) {
  // The language decides which side of the number the unit sits on.
  const [before = '', after = ''] = unit.split('{1}').map((part) => part.trim());
  return (
    <div className="flex items-baseline justify-between gap-3 border-b border-line-subtle py-2 text-callout last:border-b-0">
      <dt className="text-fg-2">{label}</dt>
      <dd className="font-medium tabular-nums text-fg">
        {before && <span className="me-1 font-normal text-fg-2">{before}</span>}
        {value}
        {after && <span className="ms-1 font-normal text-fg-2">{after}</span>}
      </dd>
    </div>
  );
}

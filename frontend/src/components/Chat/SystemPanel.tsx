import { useLocale, useTranslation } from '@/lib/i18n';
import { useState, useEffect, useCallback } from 'react';
import {
  Zap,
  Activity,
  Thermometer,
  Hash,
  X,
} from 'lucide-react';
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
      className="flex h-full w-[280px] min-w-[280px] flex-col overflow-y-auto border-s border-line bg-canvas"
    >
      {/* Header */}
      <div className="flex h-12 shrink-0 items-center justify-between border-b border-line-subtle px-4">
        <h2 className="text-sm font-semibold text-fg">{t('System')}</h2>
        <button
          type="button"
          onClick={toggleSystemPanel}
          className="inline-flex size-7 items-center justify-center rounded-md text-fg-3 transition-colors hover:bg-fill-1 hover:text-fg"
          title={t('Close panel')}
          aria-label={t('Close system panel')}
        >
          <X size={15} aria-hidden="true" />
        </button>
      </div>

      <div className="flex flex-col gap-4 p-4">
        {/* Session Stats */}
        <section>
          <h3 className="mb-2 text-footnote font-semibold text-fg-2">{t('Session')}</h3>
          <div className="grid grid-cols-2 gap-2">
            <MiniStat icon={Hash} label={t('Requests')} value={count.format(usage?.total_calls ?? telemetry?.total_requests ?? 0)} />
            <MiniStat icon={Hash} label={t('Tokens')} value={formatTokenCount(usage?.total_tokens ?? telemetry?.total_tokens ?? 0, locale)} />
            <MiniStat icon={Hash} label={t('Input Tokens')} value={formatTokenCount(usage?.total_prompt_tokens ?? 0, locale)} />
            <MiniStat icon={Hash} label={t('Output Tokens')} value={formatTokenCount(usage?.total_completion_tokens ?? 0, locale)} />
          </div>
        </section>

        {/* Device */}
        <section>
          <h3 className="mb-2 text-footnote font-semibold text-fg-2">{t('Device')}</h3>
          <div className="grid grid-cols-2 gap-2">
            {energy?.cpu_temp_c != null && (
              <MiniStat icon={Thermometer} label={t('CPU Temp')} value={count.format(Math.round(energy.cpu_temp_c))} unit={t('{1} °C')} />
            )}
            {energy?.gpu_temp_c != null && (
              <MiniStat icon={Thermometer} label={t('GPU Temp')} value={count.format(Math.round(energy.gpu_temp_c))} unit={t('{1} °C')} />
            )}
            <MiniStat
              icon={Zap}
              label={t('Power')}
              value={oneDecimal.format(liveEnergy?.power_w ?? energy?.avg_power_w ?? 0)}
              unit={t('{1} W')}
            />
            <MiniStat
              icon={Activity}
              label={t('Energy')}
              value={oneDecimal.format((liveEnergy?.energy_j ?? energy?.total_energy_j ?? 0) / 1000)}
              unit={t('{1} kJ')}
            />
          </div>
        </section>
      </div>
    </aside>
  );
}

function MiniStat({
  icon: Icon,
  label,
  value,
  unit = '{1}',
}: {
  icon: typeof Zap;
  label: string;
  value: string;
  /** Translated pattern with `{1}` where the number goes, such as "{1} W". */
  unit?: string;
}) {
  // The language decides which side of the number the unit sits on.
  const [before = '', after = ''] = unit.split('{1}').map((part) => part.trim());
  return (
    <div className="rounded-lg border border-line bg-fill-1 px-2.5 py-2">
      <div className="flex items-center gap-1 mb-0.5">
        <Icon size={12} className="text-fg-3" aria-hidden="true" />
        <span className="text-footnote text-fg-3">
          {label}
        </span>
      </div>
      <div className="text-sm font-semibold tabular-nums text-fg">
        {before && <span className="me-0.5 text-footnote font-normal text-fg-3">{before}</span>}
        {value}
        {after && <span className="ms-0.5 text-footnote font-normal text-fg-3">{after}</span>}
      </div>
    </div>
  );
}

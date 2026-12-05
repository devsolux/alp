import { useLocale, useTranslation } from '@/lib/i18n';
import type { Locale, Translate } from '@/lib/locale';
import { useState, useEffect, useCallback, useMemo } from 'react';
import {
  LineChart,
  Line,
  XAxis,
  YAxis,
  CartesianGrid,
  Tooltip,
  ResponsiveContainer,
} from 'recharts';
import { Zap, Activity, Thermometer, Hash, Gauge } from 'lucide-react';
import { fetchEnergy, fetchTelemetry } from '../../lib/api';
import { useAppStore } from '../../lib/store';

export interface EnergySample {
  timestamp: string;
  power_w: number;
  energy_j: number;
}

interface EnergyData {
  total_energy_j?: number;
  energy_per_token_j?: number;
  avg_power_w?: number;
  samples?: EnergySample[];
}

interface TelemetryStats {
  total_requests?: number;
  total_tokens?: number;
}

export interface ChartPoint {
  time: string;
  power: number;
}

/** A number with exactly `digits` decimals, in the interface language. */
function decimals(locale: Locale, digits: number): Intl.NumberFormat {
  return new Intl.NumberFormat(locale, { minimumFractionDigits: digits, maximumFractionDigits: digits });
}

/**
 * The chart's points, with each reading's time in the interface language. The panel keeps the
 * raw samples and calls this while it renders, so a language change reformats the times
 * without waiting for the next poll.
 */
export function powerChartPoints(samples: readonly EnergySample[], locale: Locale): ChartPoint[] {
  return samples.map((s) => ({
    time: new Date(s.timestamp).toLocaleTimeString(locale),
    power: Math.round(s.power_w * 10) / 10,
  }));
}

/**
 * A sentence that says what the power chart shows, for screen readers and
 * for anyone who cannot read the line.
 */
export function powerChartSummary(points: readonly ChartPoint[], t: Translate, locale: Locale): string {
  if (points.length === 0) return t('No power readings yet.');
  const values = points.map((p) => p.power);
  const average = values.reduce((sum, v) => sum + v, 0) / values.length;
  const watts = decimals(locale, 1);
  // The sentence has several values, so pick the plural form here rather than with t.plural.
  const oneReading = new Intl.PluralRules(locale).select(points.length) === 'one';
  return t(
    oneReading
      ? '{1} reading from {2} to {3}. Average {4} watts, peak {5} watts, latest {6} watts.'
      : '{1} readings from {2} to {3}. Average {4} watts, peak {5} watts, latest {6} watts.',
    {
      1: points.length,
      2: points[0].time,
      3: points[points.length - 1].time,
      4: watts.format(average),
      5: watts.format(Math.max(...values)),
      6: watts.format(values[values.length - 1]),
    },
  );
}

function StatCard({
  icon: Icon,
  label,
  value,
  unit,
}: {
  icon: typeof Zap;
  label: string;
  value: string;
  unit?: string;
}) {
  return (
    <div className="panel p-4">
      <dt className="mb-2 flex items-center gap-2">
        <Icon size={12} aria-hidden="true" className="text-fg-2" />
        <span className="panel-label">{label}</span>
      </dt>
      <dd className="truncate text-2xl font-semibold text-fg tabular-nums">
        {value}
        {unit && <span className="ms-1 text-xs font-medium text-fg-2">{unit}</span>}
      </dd>
    </div>
  );
}

function PanelHeading() {
  const t = useTranslation();
  return (
    <h2 id="energy-heading" className="panel-label mb-4 flex items-center gap-2">
      <Zap size={12} aria-hidden="true" className="text-fg-2" />
      {t('Energy Monitoring')}
    </h2>
  );
}

/** The power-draw line chart and its text summary, formatted for the interface language. */
export function PowerChart({ samples }: { samples: readonly EnergySample[] }) {
  const t = useTranslation();
  const locale = useLocale();
  const points = useMemo(() => powerChartPoints(samples, locale), [samples, locale]);
  if (points.length <= 1) return null;
  const summary = powerChartSummary(points, t, locale);
  const watts = decimals(locale, 1);

  return (
    <figure aria-labelledby="energy-chart-title" aria-describedby="energy-chart-summary">
      <figcaption id="energy-chart-title" className="mb-2 text-xs font-medium text-fg-2">
        {t('Power draw over time (watts)')}
      </figcaption>
      <p id="energy-chart-summary" className="sr-only">{summary}</p>
      <div className="h-48">
        <ResponsiveContainer width="100%" height="100%">
          <LineChart
            data={points}
            title={t('Power draw over time, in watts')}
            desc={summary}
          >
            <CartesianGrid strokeDasharray="3 3" stroke="var(--color-border)" />
            <XAxis dataKey="time" tick={{ fontSize: 11, fill: 'var(--color-text-secondary)' }} />
            <YAxis
              tick={{ fontSize: 11, fill: 'var(--color-text-secondary)' }}
              tickFormatter={(value: unknown) => (typeof value === 'number' ? t('{1} W', { 1: value }) : String(value))}
            />
            <Tooltip
              formatter={(value) => [
                typeof value === 'number' ? t('{1} W', { 1: watts.format(value) }) : String(value),
                t('Power'),
              ]}
              contentStyle={{
                background: 'var(--color-surface)',
                border: '1px solid var(--color-border)',
                borderRadius: 'var(--radius-md)',
                fontSize: 12,
                color: 'var(--color-text)',
              }}
            />
            <Line
              type="monotone"
              dataKey="power"
              name={t('Power')}
              stroke="var(--chart-1)"
              strokeWidth={2}
              dot={false}
              isAnimationActive={false}
            />
          </LineChart>
        </ResponsiveContainer>
      </div>
    </figure>
  );
}

/**
 * True when every request failed before a response arrived. `fetch` rejects with a TypeError
 * only on a network failure; an HTTP error status means the server answered.
 */
export function serverUnreachable(results: readonly PromiseSettledResult<unknown>[]): boolean {
  return results.length > 0 && results.every((result) => result.status === 'rejected' && result.reason instanceof TypeError);
}

export function EnergyDashboard() {
  const t = useTranslation();
  const locale = useLocale();
  const savings = useAppStore((s) => s.savings);
  const [energy, setEnergy] = useState<EnergyData | null>(null);
  const [telemetry, setTelemetry] = useState<TelemetryStats | null>(null);
  const [samples, setSamples] = useState<EnergySample[]>([]);
  // Set only when no request reached the server, so a server without energy data shows
  // "No energy readings yet" instead.
  const [unreachable, setUnreachable] = useState(false);

  // Stores raw data only. Anything shown in the interface language is formatted while
  // rendering, so this callback stays stable and the poll is never restarted.
  const fetchData = useCallback(async () => {
    const results = await Promise.allSettled([fetchEnergy(), fetchTelemetry()]);
    const [energyRes, telRes] = results;
    if (energyRes.status === 'fulfilled' && energyRes.value) {
      const data = energyRes.value as EnergyData;
      setEnergy(data);
      if (data.samples) setSamples(data.samples);
    }
    if (telRes.status === 'fulfilled' && telRes.value) {
      setTelemetry(telRes.value as TelemetryStats);
    }
    setUnreachable(serverUnreachable(results));
  }, []);

  useEffect(() => {
    fetchData();
    const interval = setInterval(fetchData, 5000);
    return () => clearInterval(interval);
  }, [fetchData]);

  if (unreachable || !energy) {
    return (
      <section aria-labelledby="energy-heading" className="panel p-6">
        <PanelHeading />
        <div className="flex h-48 items-center justify-center text-center text-sm text-fg-2">
          {unreachable
            ? t('Can’t reach the ALP server. Check that it’s running, or change its address in Settings.')
            : t('No energy readings yet. They appear while a model is running.')}
        </div>
      </section>
    );
  }

  const averagePower = energy.avg_power_w ?? 0;
  const thermalStatus = averagePower < 50 ? t('Cool') : averagePower < 150 ? t('Warm') : t('Hot');
  const oneDecimal = decimals(locale, 1);

  return (
    <section aria-labelledby="energy-heading" className="panel p-6">
      <PanelHeading />

      <dl className="mb-4 grid grid-cols-2 gap-3">
        <StatCard
          icon={Zap}
          label={t('Total Energy')}
          value={oneDecimal.format((energy.total_energy_j ?? 0) / 1000)}
          unit={t('kJ')}
        />
        <StatCard
          icon={Activity}
          label={t('Energy per Token')}
          value={decimals(locale, 3).format(energy.energy_per_token_j ?? 0)}
          unit={t('J')}
        />
        <StatCard
          icon={Thermometer}
          label={t('Average Power')}
          value={oneDecimal.format(averagePower)}
          unit={t('W')}
        />
        <StatCard
          icon={Hash}
          label={t('Total Requests')}
          value={new Intl.NumberFormat(locale).format(savings?.total_calls ?? telemetry?.total_requests ?? 0)}
        />
        <StatCard
          icon={Gauge}
          label={t('Thermal')}
          value={thermalStatus}
        />
        <StatCard
          icon={Hash}
          label={t('Tokens Processed')}
          value={formatCompact(savings?.total_tokens ?? telemetry?.total_tokens ?? 0, locale)}
        />
      </dl>

      <PowerChart samples={samples} />
    </section>
  );
}

/** A count in the interface language's short form: 12.3K, 12,3 тыс., 12,3 k. */
export function formatCompact(n: number, locale: Locale): string {
  return new Intl.NumberFormat(locale, { notation: 'compact', maximumFractionDigits: 1 }).format(n);
}

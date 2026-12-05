import { useState, useEffect, useCallback } from 'react';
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

interface EnergySample {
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

/**
 * A sentence that says what the power chart shows, for screen readers and
 * for anyone who cannot read the line.
 */
export function powerChartSummary(points: ChartPoint[]): string {
  if (points.length === 0) return 'No power readings yet.';
  const values = points.map((p) => p.power);
  const average = values.reduce((sum, v) => sum + v, 0) / values.length;
  const peak = Math.max(...values);
  const latest = values[values.length - 1];
  const fmt = (w: number) => `${w.toFixed(1)} watts`;
  return `${points.length} readings from ${points[0].time} to ${points[points.length - 1].time}. `
    + `Average ${fmt(average)}, peak ${fmt(peak)}, latest ${fmt(latest)}.`;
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
        {unit && <span className="ml-1 text-xs font-medium text-fg-2">{unit}</span>}
      </dd>
    </div>
  );
}

function PanelHeading() {
  return (
    <h2 id="energy-heading" className="panel-label mb-4 flex items-center gap-2">
      <Zap size={12} aria-hidden="true" className="text-fg-2" />
      Energy Monitoring
    </h2>
  );
}

export function EnergyDashboard() {
  const savings = useAppStore((s) => s.savings);
  const [energy, setEnergy] = useState<EnergyData | null>(null);
  const [telemetry, setTelemetry] = useState<TelemetryStats | null>(null);
  const [chartData, setChartData] = useState<ChartPoint[]>([]);
  const [error, setError] = useState<string | null>(null);

  const fetchData = useCallback(async () => {
    try {
      const [energyRes, telRes] = await Promise.allSettled([
        fetchEnergy().catch(() => null),
        fetchTelemetry().catch(() => null),
      ]);

      if (energyRes.status === 'fulfilled' && energyRes.value) {
        const data = energyRes.value as EnergyData;
        setEnergy(data);
        if (data.samples) {
          setChartData(
            data.samples.map((s) => ({
              time: new Date(s.timestamp).toLocaleTimeString(),
              power: Math.round(s.power_w * 10) / 10,
            })),
          );
        }
        setError(null);
      }
      if (telRes.status === 'fulfilled' && telRes.value) {
        setTelemetry(telRes.value as TelemetryStats);
      }
    } catch {
      setError("Can't reach the ALP server. Check that it's running.");
    }
  }, []);

  useEffect(() => {
    fetchData();
    const interval = setInterval(fetchData, 5000);
    return () => clearInterval(interval);
  }, [fetchData]);

  const thermalStatus = (energy?.avg_power_w ?? 0) < 50
    ? 'Cool'
    : (energy?.avg_power_w ?? 0) < 150
    ? 'Warm'
    : 'Hot';

  if (error || !energy) {
    return (
      <section aria-labelledby="energy-heading" className="panel p-6">
        <PanelHeading />
        <div className="flex h-48 items-center justify-center text-center text-sm text-fg-2">
          {error || 'No energy readings yet. They appear while a model is running.'}
        </div>
      </section>
    );
  }

  return (
    <section aria-labelledby="energy-heading" className="panel p-6">
      <PanelHeading />

      <dl className="mb-4 grid grid-cols-2 gap-3">
        <StatCard
          icon={Zap}
          label="Total Energy"
          value={((energy.total_energy_j ?? 0) / 1000).toFixed(1)}
          unit="kJ"
        />
        <StatCard
          icon={Activity}
          label="Energy per Token"
          value={(energy.energy_per_token_j ?? 0).toFixed(3)}
          unit="J"
        />
        <StatCard
          icon={Thermometer}
          label="Average Power"
          value={(energy.avg_power_w ?? 0).toFixed(1)}
          unit="W"
        />
        <StatCard
          icon={Hash}
          label="Total Requests"
          value={String(savings?.total_calls ?? telemetry?.total_requests ?? 0)}
        />
        <StatCard
          icon={Gauge}
          label="Thermal"
          value={thermalStatus}
        />
        <StatCard
          icon={Hash}
          label="Tokens Processed"
          value={formatNumber(savings?.total_tokens ?? telemetry?.total_tokens ?? 0)}
        />
      </dl>

      {/* Chart */}
      {chartData.length > 1 && (
        <figure aria-labelledby="energy-chart-title" aria-describedby="energy-chart-summary">
          <figcaption id="energy-chart-title" className="mb-2 text-xs font-medium text-fg-2">
            Power draw over time (watts)
          </figcaption>
          <p id="energy-chart-summary" className="sr-only">{powerChartSummary(chartData)}</p>
          <div className="h-48">
            <ResponsiveContainer width="100%" height="100%">
              <LineChart
                data={chartData}
                title="Power draw over time, in watts"
                desc={powerChartSummary(chartData)}
              >
                <CartesianGrid strokeDasharray="3 3" stroke="var(--color-border)" />
                <XAxis dataKey="time" tick={{ fontSize: 11, fill: 'var(--color-text-secondary)' }} />
                <YAxis tick={{ fontSize: 11, fill: 'var(--color-text-secondary)' }} unit=" W" />
                <Tooltip
                  formatter={(value) => [`${value} W`, 'Power']}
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
                  name="Power"
                  stroke="var(--chart-1)"
                  strokeWidth={2}
                  dot={false}
                  isAnimationActive={false}
                />
              </LineChart>
            </ResponsiveContainer>
          </div>
        </figure>
      )}
    </section>
  );
}

function formatNumber(n: number): string {
  if (n >= 1_000_000) return (n / 1_000_000).toFixed(1) + 'M';
  if (n >= 1_000) return (n / 1_000).toFixed(1) + 'K';
  return String(n);
}

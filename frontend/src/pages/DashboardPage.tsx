import { EnergyDashboard } from '../components/Dashboard/EnergyDashboard';
import { CostComparison } from '../components/Dashboard/CostComparison';
import { TraceDebugger } from '../components/Dashboard/TraceDebugger';

export function DashboardPage() {
  const now = new Date();
  const stamp = now.toISOString().replace('T', ' ').slice(0, 19) + ' UTC';

  return (
    <div className="flex-1 overflow-y-auto px-6 py-10">
      <div className="mx-auto max-w-5xl">
        <header className="mb-6">
          <div className="flex items-center justify-between gap-3">
            <h1 className="text-lg font-semibold text-fg">System Overview</h1>
            <time dateTime={now.toISOString()} className="text-xs text-fg-2 tabular-nums">
              {stamp}
            </time>
          </div>
          <p className="mt-2 max-w-2xl text-sm text-fg-2">
            Live telemetry for the on-device inference engine — power draw, token throughput, and cost savings versus cloud APIs.
          </p>
        </header>

        <div className="mb-4 grid grid-cols-1 gap-4 lg:grid-cols-2">
          <EnergyDashboard />
          <CostComparison />
        </div>

        <TraceDebugger />
      </div>
    </div>
  );
}

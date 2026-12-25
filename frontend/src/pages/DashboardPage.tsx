import { useLocale, useTranslation } from '@/lib/i18n';
import { localeTag, type Locale } from '@/lib/locale';
import { EnergyDashboard } from '../components/Dashboard/EnergyDashboard';
import { TokenUsage } from '../components/Dashboard/TokenUsage';
import { TraceDebugger } from '../components/Dashboard/TraceDebugger';
import { Page } from '../components/Page';

/** The page's timestamp in UTC, with the date, time and zone name in the interface language. */
export function dashboardTimestamp(date: Date, locale: Locale): string {
  return date.toLocaleString(localeTag(locale), {
    timeZone: 'UTC',
    timeZoneName: 'short',
    year: 'numeric',
    month: 'short',
    day: 'numeric',
    hour: 'numeric',
    minute: '2-digit',
    second: '2-digit',
  });
}

export function DashboardPage() {
  const t = useTranslation();
  const locale = useLocale();
  const now = new Date();

  return (
    <Page
      title={t('Dashboard')}
      actions={
        <time dateTime={now.toISOString()} className="text-xs text-fg-2 tabular-nums">
          {dashboardTimestamp(now, locale)}
        </time>
      }
      description={t('Live figures from the engine on this device: power draw, token throughput and token counts.')}
    >
      <div className="mb-4 grid grid-cols-1 gap-4 lg:grid-cols-2">
        <EnergyDashboard />
        <TokenUsage />
      </div>

      <TraceDebugger />
    </Page>
  );
}

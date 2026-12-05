import { useLocale, useTranslation } from '@/lib/i18n';
import type { Locale } from '@/lib/locale';
import { DollarSign, TrendingDown, Cloud, HardDrive } from 'lucide-react';
import { useAppStore } from '../../lib/store';

const CLOUD_PRICING = [
  { name: 'GPT-5.6 Sol', input: 5.00, output: 30.00 },
  { name: 'Claude Fable 5', input: 10.00, output: 50.00 },
  { name: 'Gemini 3.1 Pro', input: 2.00, output: 12.00 },
];

/** US dollars in the interface language, with up to four decimals for fractions of a cent. */
export function formatUsd(amount: number, locale: Locale): string {
  return new Intl.NumberFormat(locale, { style: 'currency', currency: 'USD', maximumFractionDigits: 4 }).format(amount);
}

function PanelHeading() {
  const t = useTranslation();
  return (
    <h2 id="cost-comparison-heading" className="panel-label mb-4 flex items-center gap-2">
      <DollarSign size={12} aria-hidden="true" className="text-fg-2" />
      {t('Cost Comparison')}
    </h2>
  );
}

export function CostComparison() {
  const t = useTranslation();
  const locale = useLocale();
  const savings = useAppStore((s) => s.savings);

  if (!savings || savings.total_tokens === 0) {
    return (
      <section aria-labelledby="cost-comparison-heading" className="panel p-6">
        <PanelHeading />
        <div className="flex h-48 items-center justify-center text-center text-sm text-fg-2">
          {t('No requests yet. Costs appear after your first chat.')}
        </div>
      </section>
    );
  }

  const promptK = savings.total_prompt_tokens / 1000;
  const completionK = savings.total_completion_tokens / 1000;

  return (
    <section aria-labelledby="cost-comparison-heading" className="panel p-6">
      <PanelHeading />

      {/* Local stats */}
      <div className="mb-3 flex items-center gap-3 rounded-lg border border-line bg-fill-1 p-3">
        <HardDrive size={18} aria-hidden="true" className="text-fg-2" />
        <div className="flex-1">
          <div className="text-sm font-medium text-fg">{t('Local (your hardware)')}</div>
          <div className="text-xs text-fg-2 tabular-nums">
            {t('{1} requests · {2} tokens', { 1: savings.total_calls, 2: savings.total_tokens })}
          </div>
        </div>
        <div className="text-end">
          <div className="text-lg font-semibold text-positive tabular-nums">
            {formatUsd(savings.local_cost, locale)}
          </div>
          <div className="text-xs text-fg-2">{t('electricity only')}</div>
        </div>
      </div>

      {/* Cloud comparisons */}
      <ul aria-label={t('The same requests on cloud models')} className="flex flex-col gap-2">
        {CLOUD_PRICING.map((provider) => {
          const cost = (promptK * provider.input / 1000) + (completionK * provider.output / 1000);
          const saved = cost - savings.local_cost;
          return (
            <li key={provider.name} className="flex items-center gap-3 rounded-lg bg-fill-1 p-3">
              <Cloud size={16} aria-hidden="true" className="text-fg-3" />
              <div className="flex-1 text-sm text-fg-2">{provider.name}</div>
              <div className="text-end">
                <div className="text-sm text-fg tabular-nums">{formatUsd(cost, locale)}</div>
                {saved > 0 && (
                  <div className="flex items-center justify-end gap-0.5 text-xs text-positive tabular-nums">
                    <TrendingDown size={10} aria-hidden="true" />
                    {t('{1} saved', { 1: formatUsd(saved, locale) })}
                  </div>
                )}
              </div>
            </li>
          );
        })}
      </ul>

      <div className="mt-3 border-t border-line pt-3">
        <p className="text-xs leading-relaxed text-fg-2">
          {t('Costs are in US dollars. Savings estimates assume local models (e.g. Qwen, Nemotron, Kimi) produce roughly the same number of tokens per request, on average, as closed-source cloud models.')}
        </p>
      </div>
    </section>
  );
}

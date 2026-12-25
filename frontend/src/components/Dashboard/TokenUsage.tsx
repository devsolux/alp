import { useLocale, useTranslation } from '@/lib/i18n';
import { localeTag, type Locale } from '@/lib/locale';
import { Cloud, Hash } from 'lucide-react';
import { formatTokenCount } from '@/lib/format';
import { useAppStore } from '@/lib/store';

/** Energy in kilojoules with three significant digits, in the interface language. */
export function formatKilojoules(joules: number, locale: Locale): string {
  return new Intl.NumberFormat(localeTag(locale), { maximumSignificantDigits: 3 }).format(Math.max(joules, 0) / 1000);
}

function PanelHeading() {
  const t = useTranslation();
  return (
    <h2 id="token-usage-heading" className="panel-label mb-4 flex items-center gap-2">
      <Hash size={12} aria-hidden="true" className="text-fg-2" />
      {t('Tokens')}
    </h2>
  );
}

function Stat({ label, value, title }: { label: string; value: string; title?: string }) {
  return (
    <div className="rounded-lg border border-line bg-fill-1 p-3">
      <dt className="text-xs text-fg-2">{label}</dt>
      <dd className="mt-0.5 text-lg font-semibold text-fg tabular-nums" title={title}>
        {value}
      </dd>
    </div>
  );
}

/** The session's local token usage, and the energy the same tokens would take on cloud models. */
export function TokenUsage() {
  const t = useTranslation();
  const locale = useLocale();
  const usage = useAppStore((s) => s.usage);

  if (!usage || usage.total_tokens === 0) {
    return (
      <section aria-labelledby="token-usage-heading" className="panel p-6">
        <PanelHeading />
        <div className="flex h-48 items-center justify-center text-center text-sm text-fg-2">
          {t('No requests yet. Token counts appear after your first chat.')}
        </div>
      </section>
    );
  }

  const exact = new Intl.NumberFormat(localeTag(locale));
  const tokens = (count: number) => ({
    value: formatTokenCount(count, locale),
    title: t('{1} tokens', { 1: count }),
  });

  return (
    <section aria-labelledby="token-usage-heading" className="panel p-6">
      <PanelHeading />

      <dl className="mb-4 grid grid-cols-2 gap-3">
        <Stat label={t('Requests')} value={exact.format(usage.total_calls)} />
        <Stat label={t('Tokens Processed')} {...tokens(usage.total_tokens)} />
        <Stat label={t('Input Tokens')} {...tokens(usage.total_prompt_tokens)} />
        <Stat label={t('Output Tokens')} {...tokens(usage.total_completion_tokens)} />
      </dl>

      {usage.per_provider.length > 0 && (
        <>
          <h3 className="mb-2 text-footnote font-semibold text-fg-2">{t('The same requests on cloud models')}</h3>
          <ul className="flex flex-col gap-2">
            {usage.per_provider.map((provider) => (
              <li key={provider.provider} className="flex items-center gap-3 rounded-lg bg-fill-1 p-3">
                <Cloud size={16} aria-hidden="true" className="text-fg-3" />
                <div className="flex-1 text-sm text-fg-2">{provider.label}</div>
                <div className="text-sm text-fg tabular-nums">
                  {t('{1} kJ', { 1: formatKilojoules(provider.energy_joules, locale) })}
                </div>
              </li>
            ))}
          </ul>
          <p className="mt-3 border-t border-line pt-3 text-xs leading-relaxed text-fg-2">
            {t('Estimated energy for the same tokens on each cloud model.')}
          </p>
        </>
      )}
    </section>
  );
}

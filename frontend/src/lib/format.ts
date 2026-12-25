import { localeTag, type Locale, type Translate } from '@/lib/locale';

/** A count in the interface language's short form: 950, 1.2K, 12,3 B, 4,5 Mio. */
export function formatCompact(n: number, locale: Locale): string {
  return new Intl.NumberFormat(localeTag(locale), { notation: 'compact', maximumFractionDigits: 1 }).format(n);
}

/** A token count as people read it. Counts below 1,000 stay exact. */
export function formatTokenCount(count: number | null | undefined, locale: Locale): string {
  const value = Number.isFinite(count) && (count ?? 0) > 0 ? Math.round(count as number) : 0;
  return value < 1000 ? new Intl.NumberFormat(localeTag(locale)).format(value) : formatCompact(value, locale);
}

/** "1.2K tokens", translated, for labels and summaries. */
export function formatTokens(count: number | null | undefined, locale: Locale, t: Translate): string {
  return t('{1} tokens', { 1: formatTokenCount(count, locale) });
}

/** An approximate download size, such as "~2.7 GB", in the reader's number format. */
export function formatDownloadSize(sizeGb: number, locale: Locale, t: Translate): string {
  const size = new Intl.NumberFormat(localeTag(locale), {
    style: 'unit',
    unit: 'gigabyte',
    unitDisplay: 'short',
    maximumFractionDigits: 1,
  }).format(sizeGb);
  return t('~{1}', { 1: size });
}

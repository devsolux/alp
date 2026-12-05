import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { dashboardTimestamp, DashboardPage } from './DashboardPage';

/** Intl uses narrow no-break spaces in some times; compare them as plain spaces. */
const plain = (text: string) => text.replace(/\s/g, ' ');

const moment = new Date(Date.UTC(2026, 11, 5, 14, 3, 9));

afterEach(() => {
  vi.useRealTimers();
});

describe('dashboard timestamp', () => {
  // Regression: the stamp was an ISO string with " UTC" appended, the same in every language.
  it('writes the date, time and zone in the interface language, always in UTC', () => {
    expect(plain(dashboardTimestamp(moment, 'en'))).toBe('Dec 5, 2026, 2:03:09 PM UTC');
    expect(plain(dashboardTimestamp(moment, 'de'))).toBe('5. Dez. 2026, 14:03:09 UTC');
    expect(plain(dashboardTimestamp(moment, 'tr'))).toBe('5 Ara 2026 14:03:09 UTC');
  });

  it('keeps a machine-readable time beside the localized one', () => {
    vi.useFakeTimers();
    vi.setSystemTime(moment);
    const html = plain(renderToStaticMarkup(<DashboardPage />));

    expect(html).toContain('<time dateTime="2026-12-05T14:03:09.000Z"');
    expect(html).toContain('>Dec 5, 2026, 2:03:09 PM UTC</time>');
  });
});

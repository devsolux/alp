import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it, vi } from 'vitest';
import { translator, type Locale } from '@/lib/locale';

vi.mock('@/lib/store', () => ({ useAppStore: vi.fn() }));

import { LanguageProvider } from '@/lib/i18n';
import { useAppStore } from '@/lib/store';
import { formatCompact, PowerChart, powerChartPoints, powerChartSummary, serverUnreachable, type EnergySample } from './EnergyDashboard';

describe('server reachability', () => {
  // Regression: each request swallowed its own error, so a stopped server showed
  // "No energy readings yet" instead of saying the server can't be reached.
  it('reports an unreachable server only when no request got a response', () => {
    const network = { status: 'rejected', reason: new TypeError('Failed to fetch') } as const;
    const http = { status: 'rejected', reason: new Error('Failed: 404') } as const;
    const ok = { status: 'fulfilled', value: {} } as const;
    expect(serverUnreachable([network, network])).toBe(true);
    expect(serverUnreachable([network, http])).toBe(false);
    expect(serverUnreachable([network, ok])).toBe(false);
    expect(serverUnreachable([])).toBe(false);
  });
});

const en = translator('en');

/** Intl separates numbers from units with no-break spaces; compare them as plain spaces. */
const plain = (text: string) => text.replace(/\s/g, ' ');

function renderInLanguage(language: Locale, samples: EnergySample[]): string {
  vi.mocked(useAppStore).mockImplementation(
    ((select: (state: unknown) => unknown) => select({ settings: { language } })) as typeof useAppStore,
  );
  return renderToStaticMarkup(<LanguageProvider><PowerChart samples={samples} /></LanguageProvider>);
}

describe('power chart summary', () => {
  it('describes the range, average, peak and latest reading in watts', () => {
    expect(
      powerChartSummary([
        { time: '10:00:00', power: 10 },
        { time: '10:00:05', power: 30 },
        { time: '10:00:10', power: 20 },
      ], en, 'en'),
    ).toBe('3 readings from 10:00:00 to 10:00:10. Average 20.0 watts, peak 30.0 watts, latest 20.0 watts.');
  });

  it('uses the singular for one reading', () => {
    expect(powerChartSummary([{ time: '10:00:00', power: 1234.5 }], en, 'en'))
      .toBe('1 reading from 10:00:00 to 10:00:00. Average 1,234.5 watts, peak 1,234.5 watts, latest 1,234.5 watts.');
  });

  it('says so when there are no readings', () => {
    expect(powerChartSummary([], en, 'en')).toBe('No power readings yet.');
    expect(powerChartSummary([], translator('de'), 'de')).toBe('Noch keine Leistungsmesswerte.');
  });

  it('writes reading times and watts in the interface language', () => {
    const points = powerChartPoints([{ timestamp: '2026-12-05T14:03:09Z', power_w: 12.345, energy_j: 0 }], 'de');
    const time = new Date('2026-12-05T14:03:09Z').toLocaleTimeString('de');
    expect(points).toEqual([{ time, power: 12.3 }]);
    expect(powerChartSummary([...points, ...points], translator('de'), 'de')).toContain('12,3');
  });
});

describe('power chart', () => {
  const samples: EnergySample[] = [
    { timestamp: '2026-12-05T14:03:09Z', power_w: 20, energy_j: 0 },
    { timestamp: '2026-12-05T14:03:14Z', power_w: 30.5, energy_j: 0 },
  ];

  // Regression: the panel formatted reading times once, in the poll callback, so they stayed
  // in the first language after a language change. They are now formatted while rendering.
  it('formats the same samples in whichever language is active when it renders', () => {
    const summary = (html: string) => html.match(/<p id="energy-chart-summary"[^>]*>([^<]*)<\/p>/)?.[1] ?? '';
    const english = summary(renderInLanguage('en', samples));
    const german = summary(renderInLanguage('de', samples));

    expect(english).toContain(new Date(samples[0].timestamp).toLocaleTimeString('en'));
    expect(english).toContain('25.3');
    expect(german).toContain(new Date(samples[0].timestamp).toLocaleTimeString('de'));
    expect(german).toContain('25,3');
  });

  it('draws nothing for fewer than two readings', () => {
    expect(renderInLanguage('en', samples.slice(0, 1))).toBe('');
  });
});

describe('token count', () => {
  it('uses the language’s short number form instead of a hand-made K or M', () => {
    expect(formatCompact(950, 'en')).toBe('950');
    expect(formatCompact(12_345, 'en')).toBe('12.3K');
    expect(formatCompact(2_500_000, 'en')).toBe('2.5M');
    expect(plain(formatCompact(12_345, 'ru'))).toBe('12,3 тыс.');
  });
});

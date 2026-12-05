import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it, vi } from 'vitest';
import type { SavingsData } from '@/types';
import type { Locale } from '@/lib/locale';

const active = vi.hoisted(() => ({ locale: 'en' as Locale }));
vi.mock('@/lib/i18n', async () => {
  const { translator } = await import('@/lib/locale');
  return {
    useLocale: () => active.locale,
    useTranslation: () => translator(active.locale),
  };
});

const savings: SavingsData = {
  total_calls: 7,
  total_prompt_tokens: 12_000,
  total_completion_tokens: 3_400,
  total_tokens: 15_400,
  local_cost: 0.0123,
  per_provider: [],
};

vi.mock('../../lib/store', () => ({
  useAppStore: (selector: (state: unknown) => unknown) =>
    selector({ savings, liveEnergy: null, toggleSystemPanel: () => {} }),
}));
vi.mock('../../lib/api', () => ({
  getBase: () => '',
  authHeaders: () => ({}),
}));

import { SystemPanel } from './SystemPanel';

describe('SystemPanel', () => {
  it('shows the local savings from the ALP server', () => {
    const html = renderToStaticMarkup(<SystemPanel />);

    expect(html).toContain('Cost Comparison');
    expect(html).toContain('$0.0123');
    expect(html).toContain('3.4K');
  });

  it('formats counts, power and costs for the reader’s language', () => {
    active.locale = 'de';
    try {
      const html = renderToStaticMarkup(<SystemPanel />);

      expect(html).toContain('0,0123');
      expect(html).not.toContain('$0.0123');
      // Power keeps one decimal, with the unit styled apart from the number.
      expect(html).toMatch(/>0,0<span[^>]*>W<\/span>/);
    } finally {
      active.locale = 'en';
    }
  });

  it('labels the icon-only close button for assistive technology', () => {
    const html = renderToStaticMarkup(<SystemPanel />);

    expect(html).toContain('aria-label="Close system panel"');
  });

  it('offers no savings sharing or external leaderboard', () => {
    const html = renderToStaticMarkup(<SystemPanel />);

    expect(html).not.toMatch(/leaderboard/i);
    expect(html).not.toMatch(/share/i);
    expect(html).not.toContain('<a ');
  });
});

import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it, vi } from 'vitest';
import type { UsageData } from '@/types';
import type { Locale } from '@/lib/locale';

const active = vi.hoisted(() => ({ locale: 'en' as Locale }));
vi.mock('@/lib/i18n', async () => {
  const { translator } = await import('@/lib/locale');
  return {
    useLocale: () => active.locale,
    useTranslation: () => translator(active.locale),
  };
});

const usage: UsageData = {
  total_calls: 7,
  total_prompt_tokens: 12_000,
  total_completion_tokens: 3_400,
  total_tokens: 15_400,
  session_start_ts: 0,
  session_duration_hours: 0,
  per_provider: [],
};

vi.mock('../../lib/store', () => ({
  useAppStore: (selector: (state: unknown) => unknown) =>
    selector({ usage, liveEnergy: null, toggleSystemPanel: () => {} }),
}));
vi.mock('../../lib/api', () => ({
  getBase: () => '',
  authHeaders: () => ({}),
}));

import { SystemPanel } from './SystemPanel';

describe('SystemPanel', () => {
  it('shows the session’s token counts from the ALP server', () => {
    const html = renderToStaticMarkup(<SystemPanel />);

    expect(html).toContain('15.4K');
    expect(html).toContain('12K');
    expect(html).toContain('3.4K');
  });

  it('shows no prices', () => {
    const html = renderToStaticMarkup(<SystemPanel />);

    expect(html).not.toContain('Cost');
    expect(html).not.toMatch(/[$€]/);
  });

  it('formats counts and power for the reader’s language', () => {
    active.locale = 'de';
    try {
      const html = renderToStaticMarkup(<SystemPanel />);

      expect(html).toContain('15.400');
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
});

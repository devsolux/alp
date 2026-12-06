import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it, vi } from 'vitest';
import type { Locale } from '@/lib/locale';
import type { UsageData } from '@/types';

vi.mock('@/lib/store', () => ({ useAppStore: vi.fn() }));

import { LanguageProvider } from '@/lib/i18n';
import { useAppStore } from '@/lib/store';
import { formatKilojoules, TokenUsage } from './TokenUsage';

/** Intl separates numbers from units with no-break spaces; compare them as plain spaces. */
const plain = (text: string) => text.replace(/\s/g, ' ');

const usage: UsageData = {
  total_calls: 3,
  total_prompt_tokens: 12_345,
  total_completion_tokens: 340,
  total_tokens: 12_685,
  session_start_ts: 0,
  session_duration_hours: 0,
  per_provider: [
    { provider: 'gpt-6.2-sol', label: 'GPT-6.2 Sol', energy_wh: 0.5, energy_joules: 1_800, flops: 1e12 },
  ],
};

function renderInLanguage(language: Locale, data: UsageData | null = usage): string {
  vi.mocked(useAppStore).mockImplementation(
    ((select: (state: unknown) => unknown) => select({ settings: { language }, usage: data })) as typeof useAppStore,
  );
  return plain(renderToStaticMarkup(<LanguageProvider><TokenUsage /></LanguageProvider>));
}

describe('token usage', () => {
  it('shows token counts in short form, with the exact count as a tooltip', () => {
    const english = renderInLanguage('en');
    expect(english).toContain('12.7K');
    expect(english).toContain('12.3K');
    expect(english).toContain('>340<');
    expect(english).toContain('title="12,685 tokens"');
  });

  it('shows the energy the same tokens take on a cloud model', () => {
    expect(renderInLanguage('en')).toContain('GPT-6.2 Sol');
    expect(renderInLanguage('en')).toContain('1.8 kJ');
    expect(renderInLanguage('de')).toContain('1,8 kJ');
  });

  it('shows no prices in any language', () => {
    for (const language of ['en', 'de', 'fr'] as const) {
      const html = renderInLanguage(language);
      expect(html).not.toMatch(/[$€]/);
      expect(html).not.toMatch(/USD|\$US/);
    }
  });

  it('asks for a first chat before there are tokens to count', () => {
    expect(renderInLanguage('en', null)).toContain('Token counts appear after your first chat.');
  });

  it('formats kilojoules with three significant digits', () => {
    expect(formatKilojoules(123_456, 'en')).toBe('123');
    expect(formatKilojoules(52.3, 'en')).toBe('0.0523');
    expect(formatKilojoules(-1, 'en')).toBe('0');
  });
});

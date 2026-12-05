import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it, vi } from 'vitest';
import type { Locale } from '@/lib/locale';
import type { SavingsData } from '@/types';

vi.mock('@/lib/store', () => ({ useAppStore: vi.fn() }));

import { LanguageProvider } from '@/lib/i18n';
import { useAppStore } from '@/lib/store';
import { CostComparison, formatUsd } from './CostComparison';

/** Intl separates amounts from currency signs with no-break spaces; compare them as plain spaces. */
const plain = (text: string) => text.replace(/\s/g, ' ');

const savings: SavingsData = {
  total_calls: 3,
  total_prompt_tokens: 1_000_000,
  total_completion_tokens: 1_000_000,
  total_tokens: 2_000_000,
  local_cost: 0.0123,
  per_provider: [],
};

function renderInLanguage(language: Locale): string {
  vi.mocked(useAppStore).mockImplementation(
    ((select: (state: unknown) => unknown) => select({ settings: { language }, savings })) as typeof useAppStore,
  );
  return plain(renderToStaticMarkup(<LanguageProvider><CostComparison /></LanguageProvider>));
}

describe('cost comparison', () => {
  it('formats US dollars for the interface language, down to fractions of a cent', () => {
    expect(formatUsd(0.0123, 'en')).toBe('$0.0123');
    expect(formatUsd(35, 'en')).toBe('$35.00');
    expect(plain(formatUsd(0.0123, 'de'))).toBe('0,0123 $');
    expect(plain(formatUsd(1234.5, 'fr'))).toBe('1 234,50 $US');
  });

  // Regression: amounts were "$" + toFixed(4), so every language got an English decimal point.
  it('shows local and cloud costs and the saving in the interface language', () => {
    const english = renderInLanguage('en');
    expect(english).toContain('$0.0123');
    expect(english).toContain('$35.00');
    expect(english).toContain('$34.9877 saved');

    const german = renderInLanguage('de');
    expect(german).toContain('0,0123 $');
    expect(german).toContain('35,00 $');
    expect(german).toContain('34,9877 $ gespart');
  });
});

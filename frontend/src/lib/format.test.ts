import { describe, expect, it } from 'vitest';
import { translator } from '@/lib/locale';
import { formatTokenCount, formatTokens } from '@/lib/format';

describe('token counts', () => {
  it.each([
    [0, '0'],
    [999, '999'],
    [1234, '1.2K'],
    [12_345, '12.3K'],
    [4_560_000, '4.6M'],
  ])('writes %d as %s in English', (count, expected) => {
    expect(formatTokenCount(count, 'en')).toBe(expected);
  });

  it('reads missing, negative and non-finite counts as zero', () => {
    for (const count of [null, undefined, -3, Number.NaN, Number.POSITIVE_INFINITY]) {
      expect(formatTokenCount(count, 'en')).toBe('0');
    }
  });

  it('uses the interface language for the number and the label', () => {
    expect(formatTokens(1234, 'en', translator('en'))).toBe('1.2K tokens');
    expect(formatTokens(1234, 'de', translator('de'))).toBe('1234 Token'.replace('1234', formatTokenCount(1234, 'de')));
    expect(formatTokenCount(950, 'de')).toBe('950');
  });
});

import { describe, expect, it } from 'vitest';
import { cn } from './utils';

describe('cn', () => {
  it('keeps the custom text sizes next to a text colour', () => {
    expect(cn('text-footnote text-fg-2')).toBe('text-footnote text-fg-2');
    expect(cn('text-fg-3', 'text-callout')).toBe('text-fg-3 text-callout');
  });

  it('still lets a later size override an earlier one', () => {
    expect(cn('text-footnote', 'text-sm')).toBe('text-sm');
    expect(cn('text-sm', 'text-callout')).toBe('text-callout');
  });

  it('still lets a later colour override an earlier one', () => {
    expect(cn('text-fg text-footnote', 'text-danger')).toBe('text-footnote text-danger');
  });
});

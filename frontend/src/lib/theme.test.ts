import { describe, expect, it } from 'vitest';
import { applyTextSize, applyTheme, resolveTheme } from './theme';

/** Just enough of an HTMLElement for the appearance helpers. */
function fakeRoot() {
  const classes = new Set<string>();
  return {
    classList: {
      toggle: (name: string, force: boolean) => (force ? classes.add(name) : classes.delete(name)),
      contains: (name: string) => classes.has(name),
    },
    style: {} as Record<string, string>,
    dataset: {} as Record<string, string | undefined>,
  };
}

describe('resolveTheme', () => {
  it('keeps an explicit choice whatever the system prefers', () => {
    expect(resolveTheme('light', true)).toBe('light');
    expect(resolveTheme('dark', false)).toBe('dark');
  });

  it('follows the system for "system"', () => {
    expect(resolveTheme('system', true)).toBe('dark');
    expect(resolveTheme('system', false)).toBe('light');
  });
});

describe('applyTheme', () => {
  it('always writes exactly one resolved class, so dark: utilities and tokens agree', () => {
    const root = fakeRoot();
    applyTheme('dark', root as unknown as HTMLElement);
    expect(root.classList.contains('dark')).toBe(true);
    expect(root.classList.contains('light')).toBe(false);
    expect(root.style.colorScheme).toBe('dark');

    applyTheme('light', root as unknown as HTMLElement);
    expect(root.classList.contains('dark')).toBe(false);
    expect(root.classList.contains('light')).toBe(true);
    expect(root.style.colorScheme).toBe('light');
  });
});

describe('applyTextSize', () => {
  it('sets the text-size attribute that scales the root font size', () => {
    const root = fakeRoot();
    applyTextSize('large', root as unknown as HTMLElement);
    expect(root.dataset.textSize).toBe('large');
    applyTextSize('small', root as unknown as HTMLElement);
    expect(root.dataset.textSize).toBe('small');
  });

  it('removes the attribute for the default size', () => {
    const root = fakeRoot();
    applyTextSize('large', root as unknown as HTMLElement);
    applyTextSize('default', root as unknown as HTMLElement);
    expect(root.dataset.textSize).toBeUndefined();
  });
});

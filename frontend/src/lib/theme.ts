/**
 * Appearance: light or dark, and the text size.
 *
 * The resolved appearance is always written to <html> as a `light` or `dark`
 * class, including when the setting is "system". That keeps one source of
 * truth for the CSS tokens in index.css and for Tailwind's `dark:` variant,
 * which only matches the class.
 */

export type ThemeMode = 'light' | 'dark' | 'system';
export type TextSize = 'small' | 'default' | 'large';

const DARK_QUERY = '(prefers-color-scheme: dark)';

export function systemPrefersDark(): boolean {
  return typeof window !== 'undefined' && typeof window.matchMedia === 'function'
    ? window.matchMedia(DARK_QUERY).matches
    : false;
}

export function resolveTheme(mode: ThemeMode, prefersDark: boolean = systemPrefersDark()): 'light' | 'dark' {
  if (mode === 'light' || mode === 'dark') return mode;
  return prefersDark ? 'dark' : 'light';
}

export function applyTheme(mode: ThemeMode, root: HTMLElement = document.documentElement): void {
  const resolved = resolveTheme(mode);
  root.classList.toggle('dark', resolved === 'dark');
  root.classList.toggle('light', resolved === 'light');
  root.style.colorScheme = resolved;
}

export function applyTextSize(size: TextSize, root: HTMLElement = document.documentElement): void {
  if (size === 'default') {
    delete root.dataset.textSize;
  } else {
    root.dataset.textSize = size;
  }
}

/**
 * Follow the system appearance while the setting is "system". Returns a
 * function that stops listening.
 */
export function watchSystemTheme(onChange: () => void): () => void {
  if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return () => {};
  const query = window.matchMedia(DARK_QUERY);
  query.addEventListener('change', onChange);
  return () => query.removeEventListener('change', onChange);
}

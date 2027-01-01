/**
 * Keyboard conventions for the platform the UI runs on. macOS shows ⌘ and
 * ⌥ glyphs; Windows and Linux spell the modifier out ("Ctrl").
 */

function platformString(): string {
  if (typeof navigator === 'undefined') return '';
  const uaData = (navigator as Navigator & { userAgentData?: { platform?: string } }).userAgentData;
  return uaData?.platform || navigator.platform || navigator.userAgent || '';
}

export function isMacPlatform(platform: string = platformString()): boolean {
  return /mac|iphone|ipad|ipod/i.test(platform);
}

/** The label for the primary shortcut modifier: "⌘" on macOS, "Ctrl" elsewhere. */
export function modKeyLabel(platform?: string): string {
  return isMacPlatform(platform) ? '⌘' : 'Ctrl';
}

/**
 * A shortcut written for display, such as `shortcutLabel('K')` → "⌘K" on
 * macOS and "Ctrl+K" elsewhere. `shift` adds ⇧ / "Shift+".
 */
export function shortcutLabel(key: string, opts: { shift?: boolean; platform?: string } = {}): string {
  if (isMacPlatform(opts.platform)) {
    return `${opts.shift ? '⇧' : ''}⌘${key}`;
  }
  return `Ctrl+${opts.shift ? 'Shift+' : ''}${key}`;
}

/** True when the event carries the platform's primary modifier (⌘ or Ctrl). */
export function hasModKey(e: { metaKey: boolean; ctrlKey: boolean }, platform?: string): boolean {
  return isMacPlatform(platform) ? e.metaKey : e.ctrlKey;
}

const PUNCTUATION_CODES: Readonly<Record<string, string>> = { Comma: ',', Period: '.' };

/**
 * Retain letter, comma and period shortcuts on layouts whose keys produce non-Latin letters,
 * such as Russian (б and ю sit on the comma and period keys) or Arabic.
 */
export function shortcutKey(event: Pick<KeyboardEvent, 'key' | 'code'>): string {
  if (/^\p{L}$/u.test(event.key) && !/^[a-z]$/i.test(event.key)) {
    if (/^Key[A-Z]$/.test(event.code)) return event.code.slice(3).toLowerCase();
    if (Object.prototype.hasOwnProperty.call(PUNCTUATION_CODES, event.code)) {
      return PUNCTUATION_CODES[event.code];
    }
  }
  return event.key.toLowerCase();
}

/**
 * Whether a key press belongs to an input method that is composing (Japanese, Chinese, Korean…).
 * Safari ends the composition before the Enter that confirms it, and marks that key with 229 only.
 */
export function isComposing(event: Pick<KeyboardEvent, 'isComposing' | 'keyCode'>): boolean {
  return event.isComposing || event.keyCode === 229;
}

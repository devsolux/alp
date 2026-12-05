import { describe, expect, it } from 'vitest';
import { hasModKey, isMacPlatform, modKeyLabel, shortcutLabel } from './platform';

describe('platform shortcuts', () => {
  it('recognises Apple platforms', () => {
    expect(isMacPlatform('MacIntel')).toBe(true);
    expect(isMacPlatform('macOS')).toBe(true);
    expect(isMacPlatform('Win32')).toBe(false);
    expect(isMacPlatform('Linux x86_64')).toBe(false);
  });

  it('writes shortcuts the way each platform does', () => {
    expect(modKeyLabel('MacIntel')).toBe('⌘');
    expect(modKeyLabel('Win32')).toBe('Ctrl');
    expect(shortcutLabel('K', { platform: 'MacIntel' })).toBe('⌘K');
    expect(shortcutLabel('O', { shift: true, platform: 'MacIntel' })).toBe('⇧⌘O');
    expect(shortcutLabel('K', { platform: 'Win32' })).toBe('Ctrl+K');
    expect(shortcutLabel('O', { shift: true, platform: 'Linux' })).toBe('Ctrl+Shift+O');
  });

  it('uses Command on macOS and Control elsewhere', () => {
    // Control-K on macOS is a text-editing shortcut and must reach the field.
    expect(hasModKey({ metaKey: false, ctrlKey: true }, 'MacIntel')).toBe(false);
    expect(hasModKey({ metaKey: true, ctrlKey: false }, 'MacIntel')).toBe(true);
    expect(hasModKey({ metaKey: false, ctrlKey: true }, 'Win32')).toBe(true);
    expect(hasModKey({ metaKey: true, ctrlKey: false }, 'Win32')).toBe(false);
  });
});

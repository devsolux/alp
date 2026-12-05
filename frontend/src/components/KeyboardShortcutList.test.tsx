import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';
import { KeyboardShortcutList, keyboardShortcuts, spokenShortcut } from './KeyboardShortcutList';

describe('keyboard shortcut list', () => {
  it('lists exactly the shortcuts App.tsx handles, in order', () => {
    expect(keyboardShortcuts(false)).toEqual([
      { action: 'Choose a model', keys: [{ key: 'K' }] },
      { action: 'Show or hide the system panel', keys: [{ key: 'I' }] },
      { action: 'Open Settings', keys: [{ key: ',' }] },
      { action: 'New chat', keys: [{ key: 'O', shift: true }] },
      { action: 'Stop generating', keys: [{ key: '.' }] },
    ]);
  });

  it('adds ⌘N for a new chat only in the desktop app', () => {
    const newChat = keyboardShortcuts(true).find((s) => s.action === 'New chat');
    expect(newChat?.keys).toEqual([{ key: 'O', shift: true }, { key: 'N' }]);
  });

  it('renders ⌘ glyphs on macOS and spells out Ctrl elsewhere', () => {
    const mac = renderToStaticMarkup(<KeyboardShortcutList desktop platform="MacIntel" />);
    const windows = renderToStaticMarkup(<KeyboardShortcutList desktop={false} platform="Win32" />);

    for (const label of ['⌘K', '⌘I', '⌘,', '⇧⌘O', '⌘N', '⌘.']) {
      expect(mac).toContain(`>${label}</kbd>`);
    }
    for (const label of ['Ctrl+K', 'Ctrl+I', 'Ctrl+,', 'Ctrl+Shift+O', 'Ctrl+.']) {
      expect(windows).toContain(`>${label}</kbd>`);
    }
    expect(windows).not.toContain('Ctrl+N');
    expect(windows).not.toContain('⌘');
  });

  it('gives screen readers words instead of glyphs', () => {
    expect(spokenShortcut('O', { shift: true, platform: 'MacIntel' })).toBe('Shift Command O');
    expect(spokenShortcut(',', { platform: 'MacIntel' })).toBe('Command Comma');
    expect(spokenShortcut('.', { platform: 'Linux x86_64' })).toBe('Control Period');
    expect(spokenShortcut('O', { shift: true, platform: 'Win32' })).toBe('Control Shift O');

    const html = renderToStaticMarkup(<KeyboardShortcutList desktop platform="MacIntel" />);
    expect(html.match(/<kbd [^>]*aria-hidden="true"/g)).toHaveLength(6);
    expect(html).toContain('<span class="sr-only">Command K</span>');
    expect(html).toContain('<span class="sr-only">or Command N</span>');
  });
});

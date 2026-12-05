import { useTranslation } from '@/lib/i18n';
import { translator, type Translate } from '@/lib/locale';
import { Fragment } from 'react';
import { Kbd } from '@/components/ui/kbd';
import { isTauri } from '@/lib/api';
import { isMacPlatform, shortcutLabel } from '@/lib/platform';

export interface ShortcutKey {
  key: string;
  shift?: boolean;
}

export interface KeyboardShortcut {
  action: string;
  keys: ShortcutKey[];
}

/**
 * The app-wide shortcuts that App.tsx handles. ⌘N opens a new chat only in
 * the desktop app: in a browser it belongs to the browser.
 */
export function keyboardShortcuts(desktop: boolean): KeyboardShortcut[] {
  return [
    { action: 'Choose a model', keys: [{ key: 'K' }] },
    { action: 'Show or hide the system panel', keys: [{ key: 'I' }] },
    { action: 'Open Settings', keys: [{ key: ',' }] },
    {
      action: 'New chat',
      keys: desktop ? [{ key: 'O', shift: true }, { key: 'N' }] : [{ key: 'O', shift: true }],
    },
    { action: 'Stop generating', keys: [{ key: '.' }] },
  ];
}

const SPOKEN_KEYS: Record<string, string> = { ',': 'Comma', '.': 'Period' };

/** The shortcut as words, for screen readers: "Shift Command O" or "Control Shift O". */
export function spokenShortcut(
  key: string,
  opts: { shift?: boolean; platform?: string } = {},
  t: Translate = translator('en'),
): string {
  const name = t(SPOKEN_KEYS[key] ?? key);
  const shift = opts.shift ? t('Shift') : '';
  const parts = isMacPlatform(opts.platform)
    ? [shift, t('Command'), name]
    : [t('Control'), shift, name];
  return parts.filter(Boolean).join(' ');
}

export function KeyboardShortcutList({
  desktop = isTauri(),
  platform,
}: {
  desktop?: boolean;
  platform?: string;
}) {
  const t = useTranslation();
  return (
    <dl className="divide-y divide-line-subtle">
      {keyboardShortcuts(desktop).map((shortcut) => (
        <div key={shortcut.action} className="flex items-center justify-between gap-4 py-2.5">
          <dt className="text-sm text-fg">{t(shortcut.action)}</dt>
          <dd className="flex shrink-0 items-center gap-1.5 text-xs text-fg-2">
            {shortcut.keys.map((k, i) => (
              <Fragment key={`${k.shift ? 'shift-' : ''}${k.key}`}>
                {i > 0 && <span aria-hidden="true">{t('or')}</span>}
                <Kbd aria-hidden="true">{shortcutLabel(k.key, { shift: k.shift, platform })}</Kbd>
                <span className="sr-only">
                  {i > 0 ? `${t('or')} ` : ''}
                  {spokenShortcut(k.key, { shift: k.shift, platform }, t)}
                </span>
              </Fragment>
            ))}
          </dd>
        </div>
      ))}
    </dl>
  );
}

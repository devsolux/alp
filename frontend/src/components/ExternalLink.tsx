import type { ComponentProps } from 'react';
import { toast } from 'sonner';
import { isTauri, openExternalUrl } from '@/lib/api';
import { errorText } from '@/lib/error-text';
import { resolveLocale, translator } from '@/lib/locale';
import { useAppStore } from '@/lib/store';

/** Opens a page outside ALP, and says so when that is refused or fails. */
export function openOutsideApp(href: string): void {
  openExternalUrl(href).catch((err: unknown) => {
    // A click handler has no hook context, so read the interface language from the store.
    const t = translator(resolveLocale(useAppStore.getState().settings.language));
    toast.error(errorText(err instanceof Error ? err : '', t, t('Couldn’t open the link in your browser. Copy the address and open it yourself.')));
  });
}

/**
 * A link to a page outside ALP. A browser opens a new tab. The desktop app hands the page
 * to the system browser: in ALP's own window it would have no address bar and no way back,
 * so a prompt-injected answer could put a look-alike page there.
 *
 * On the desktop the target is a named window, which the webview never creates. With `_blank`
 * tauri-plugin-shell would open the page too, even one that `openExternalUrl` refused. With
 * no target, a middle click would load the page in ALP's window.
 */
export function ExternalLink({ href, children, ...props }: ComponentProps<'a'> & { href: string }) {
  const desktop = isTauri();
  return (
    <a
      {...props}
      href={href}
      target={desktop ? 'system-browser' : '_blank'}
      rel="noopener noreferrer"
      onClick={desktop
        ? (event) => {
          event.preventDefault();
          openOutsideApp(href);
        }
        : undefined}
    >
      {children}
    </a>
  );
}

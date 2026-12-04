import type { MouseEvent } from 'react';
import { ArrowUpRight, FolderGit2, ScrollText, type LucideIcon } from 'lucide-react';
import { toast } from 'sonner';
import { isTauri, openExternalUrl } from '@/lib/api';

export const REPOSITORY_URL = 'https://github.com/devsolux/alp';
export const CHANGELOG_URL = `${REPOSITORY_URL}/blob/main/CHANGELOG.md`;

const LINKS: ReadonlyArray<{ label: string; href: string; icon: LucideIcon }> = [
  { label: 'Repository', href: REPOSITORY_URL, icon: FolderGit2 },
  { label: 'Changelog', href: CHANGELOG_URL, icon: ScrollText },
];

/**
 * In the desktop app a plain click would load the page inside ALP's window,
 * with no address bar and no way back, so hand it to the system browser. In
 * the browser, `target="_blank"` and `rel` already open a safe new tab.
 */
export function openAboutLink(event: Pick<MouseEvent<HTMLAnchorElement>, 'preventDefault' | 'currentTarget'>) {
  if (!isTauri()) return;
  event.preventDefault();
  openExternalUrl(event.currentTarget.href).catch((err: unknown) => {
    toast.error(err instanceof Error && err.message ? err.message : 'Could not open the link.');
  });
}

export function AboutCard({ version = __APP_VERSION__ }: { version?: string }) {
  return (
    <section
      aria-labelledby="about-alp-title"
      className="flex flex-col items-center rounded-xl border border-(--color-border) bg-(--color-surface) px-6 py-10 text-center"
    >
      <img
        src={`${import.meta.env.BASE_URL}pwa-192x192.png`}
        alt=""
        width={80}
        height={80}
        draggable={false}
        className="size-20 rounded-[22%] shadow-[0_8px_28px_var(--color-accent-glow)]"
      />
      <h3 id="about-alp-title" className="mt-5 text-2xl font-semibold tracking-tight text-(--color-text)">
        ALP
      </h3>
      <p className="mt-1 text-xs tabular-nums text-(--color-text-secondary)">Version {version}</p>
      <p className="mt-4 max-w-sm text-sm leading-relaxed text-pretty text-(--color-text-secondary)">
        Local-first AI agents. ALP runs agents on your own hardware and calls a cloud model only when
        you configure one.
      </p>
      <ul className="mt-6 flex flex-wrap justify-center gap-2">
        {LINKS.map(({ label, href, icon: Icon }) => (
          <li key={href}>
            <a
              href={href}
              target="_blank"
              rel="noopener noreferrer"
              onClick={openAboutLink}
              className="inline-flex items-center gap-1.5 rounded-full border border-(--color-border) bg-(--color-bg-secondary) px-4 py-2 text-sm font-medium text-(--color-text) transition-colors hover:bg-(--color-bg-tertiary) focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-(--color-accent) motion-reduce:transition-none"
            >
              <Icon aria-hidden="true" className="size-4 text-(--color-accent)" />
              {label}
              <ArrowUpRight aria-hidden="true" className="size-3.5 text-(--color-text-tertiary)" />
              <span className="sr-only"> (opens in your browser)</span>
            </a>
          </li>
        ))}
      </ul>
    </section>
  );
}

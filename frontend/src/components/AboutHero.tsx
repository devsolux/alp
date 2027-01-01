import { useTranslation } from '@/lib/i18n';
import type { ReactNode } from 'react';
import { ArrowUpRight, FolderGit2, ScrollText, type LucideIcon } from 'lucide-react';
import { AppIcon } from '@/components/AppIcon';
import { ExternalLink } from '@/components/ExternalLink';
import { isTauri } from '@/lib/api';
import { useAppStore } from '@/lib/store';

export const REPOSITORY_URL = 'https://github.com/devsolux/alp';
export const CHANGELOG_URL = `${REPOSITORY_URL}/blob/main/CHANGELOG.md`;

const LINKS: ReadonlyArray<{ label: string; href: string; icon: LucideIcon }> = [
  { label: 'Repository', href: REPOSITORY_URL, icon: FolderGit2 },
  { label: 'Changelog', href: CHANGELOG_URL, icon: ScrollText },
];

const PILL_CLASS =
  'inline-flex cursor-pointer items-center gap-1.5 rounded-full border border-line bg-elevated px-4 py-2 text-sm font-medium text-fg transition-colors hover:bg-fill-1 motion-reduce:transition-none';

/**
 * The top of Get Started: the app icon, name, version and what ALP is, with
 * links to the repository and the changelog. The desktop app has the notes of
 * its own version inside, so there a button opens About instead of the
 * changelog. `children` sits below it, for the page's status and next step.
 */
export function AboutHero({ version = __APP_VERSION__, children }: { version?: string; children?: ReactNode }) {
  const t = useTranslation();
  const setAboutOpen = useAppStore((s) => s.setAboutOpen);
  const desktop = isTauri();
  return (
    <header className="mb-10 flex flex-col items-center text-center">
      <AppIcon size={88} className="shadow-overlay" />
      <h2 className="mt-6 text-4xl font-semibold tracking-tight text-fg">ALP</h2>
      <p className="mt-2 rounded-full bg-fill-2 px-2.5 py-1 font-mono text-xs tabular-nums text-fg-2">
        {t('Version {1}', { 1: version })}
      </p>
      <p className="mt-5 max-w-md text-base leading-relaxed text-pretty text-fg-2">
        {t('Local-first AI agents. ALP runs agents on your own hardware and calls a cloud model only when you configure one.')}
      </p>
      <ul aria-label={t('Links')} className="mt-6 flex flex-wrap justify-center gap-2">
        {LINKS.filter(({ href }) => !(desktop && href === CHANGELOG_URL)).map(({ label, href, icon: Icon }) => (
          <li key={href}>
            <ExternalLink href={href} className={PILL_CLASS}>
              <Icon aria-hidden="true" className="size-4 text-tint" />
              {t(label)}
              <ArrowUpRight aria-hidden="true" className="size-3.5 text-fg-3 rtl:-scale-x-100" />
              <span className="sr-only"> {t('(opens in your browser)')}</span>
            </ExternalLink>
          </li>
        ))}
        {desktop && (
          <li>
            <button type="button" aria-haspopup="dialog" onClick={() => setAboutOpen(true)} className={PILL_CLASS}>
              <ScrollText aria-hidden="true" className="size-4 text-tint" />
              {t('What’s New')}
            </button>
          </li>
        )}
      </ul>
      {children}
    </header>
  );
}

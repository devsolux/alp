import { memo, useEffect, useId, useRef, useState, type RefObject } from 'react';
import ReactMarkdown, { type Components } from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { AppIcon } from '@/components/AppIcon';
import { Dialog, DialogContent, DialogTitle } from '@/components/ui/dialog';
import { fetchAboutInfo, onAboutRequest, type AboutInfo } from '@/lib/api';
import { useLocale, useTranslation } from '@/lib/i18n';
import { joinDetails, localeTag, type Locale } from '@/lib/locale';
import { useAppStore } from '@/lib/store';

/** A calendar day such as `2026-02-03`, the same in every time zone. */
export function releaseDay(date: string, locale: Locale): string {
  return new Intl.DateTimeFormat(localeTag(locale), { dateStyle: 'long', timeZone: 'UTC' }).format(new Date(`${date}T00:00:00Z`));
}

// Links and images show as their text: About never loads or opens anything. The headings
// of the notes go below "What’s New".
const NOTES_COMPONENTS: Components = {
  a: ({ children }) => <span>{children}</span>,
  img: ({ alt }) => <span>{alt}</span>,
  h3: ({ children }) => <h4>{children}</h4>,
};

/** The changelog is in English, whatever the language of the interface. */
const ReleaseNotes = memo(function ReleaseNotes({ markdown }: { markdown: string }) {
  return (
    <div lang="en" dir="ltr" className="prose max-w-none text-sm text-fg [&_pre]:overflow-x-visible [&_pre]:whitespace-pre-wrap">
      <ReactMarkdown remarkPlugins={[remarkGfm]} skipHtml components={NOTES_COMPONENTS}>
        {markdown}
      </ReactMarkdown>
    </div>
  );
});

/**
 * What the dialog shows below its title. The notes panel is always 450 px high, however
 * much it holds, and gives way only when the window is too low for the whole dialog.
 */
export function AboutContent({ info, notesRef }: { info: AboutInfo; notesRef?: RefObject<HTMLDivElement | null> }) {
  const t = useTranslation();
  const locale = useLocale();
  const headingId = useId();
  const details = [t('Version {1}', { 1: info.version })];
  if (info.date) details.push(releaseDay(info.date, locale));

  return (
    <>
      <div className="mt-4 flex shrink-0 items-center gap-4">
        <AppIcon size={64} />
        <div className="min-w-0">
          <p className="text-2xl font-semibold tracking-tight text-fg">{info.name}</p>
          <p className="mt-0.5 text-sm text-fg-2 select-text">{joinDetails(details, locale)}</p>
        </div>
      </div>
      <hr className="my-4 shrink-0 border-line" />
      <h3 id={headingId} className="mb-2 shrink-0 text-sm font-semibold text-fg">{t('What’s New')}</h3>
      <div
        ref={notesRef}
        role="region"
        aria-labelledby={headingId}
        tabIndex={0}
        className="box-border h-[450px] min-h-0 min-w-0 overflow-x-hidden overflow-y-auto overscroll-contain rounded-lg border border-line bg-field p-4 select-text"
      >
        {info.notes
          ? <ReleaseNotes markdown={info.notes} />
          : <p className="text-sm text-fg-2">{t('No release notes available for this version.')}</p>}
      </div>
    </>
  );
}

/**
 * About, for the desktop app. The app menu on macOS, the tray menu on Windows and Linux, and
 * Get Started open it. Choosing it again while it is open changes nothing, so the notes stay
 * where they were scrolled to.
 */
export function AboutDialog() {
  const t = useTranslation();
  const open = useAppStore((s) => s.aboutOpen);
  const setOpen = useAppStore((s) => s.setAboutOpen);
  const [info, setInfo] = useState<AboutInfo | null>(null);
  const notesRef = useRef<HTMLDivElement>(null);

  useEffect(() => onAboutRequest(() => setOpen(true)), [setOpen]);

  useEffect(() => {
    if (!open || info) return;
    fetchAboutInfo().then(setInfo, (error: unknown) => {
      console.error('About could not be opened:', error);
      setOpen(false);
    });
  }, [open, info, setOpen]);

  return (
    <Dialog open={open && info !== null} onOpenChange={setOpen}>
      {info && (
        <DialogContent initialFocus={notesRef} className="flex max-h-[calc(100dvh-2rem)] flex-col gap-0 sm:max-w-lg">
          <DialogTitle className="shrink-0 pe-8">{t('About {1}', { 1: info.name })}</DialogTitle>
          <AboutContent info={info} notesRef={notesRef} />
        </DialogContent>
      )}
    </Dialog>
  );
}

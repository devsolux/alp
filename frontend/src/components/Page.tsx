import type { ReactNode } from 'react';
import { ChevronLeft, type LucideIcon } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { cn } from '@/lib/utils';

/**
 * The bar at the top of every view: its title, then its actions. It keeps the
 * window's top corners free for the approvals bell and, while the sidebar is
 * hidden, for the button that shows it again. Content scrolls beneath it.
 */
export function Toolbar({
  title,
  leading,
  children,
  className,
}: {
  title: ReactNode;
  /** Before the title: the way back from a detail view. */
  leading?: ReactNode;
  children?: ReactNode;
  className?: string;
}) {
  return (
    <header
      className={cn(
        'glass sticky top-0 z-10 flex min-h-14 shrink-0 flex-wrap items-center gap-x-3 gap-y-2 py-2 ps-6 pe-14',
        'group-data-[sidebar=hidden]/app:ps-14',
        className,
      )}
    >
      {leading}
      <h1 className="min-w-0 flex-1 basis-24 truncate text-title font-semibold text-fg">{title}</h1>
      {children}
    </header>
  );
}

/** The way back to the list a detail view came from. `label` names that list. */
export function BackButton({ label, onClick }: { label: string; onClick: () => void }) {
  return (
    <Button variant="ghost" size="icon" onClick={onClick} aria-label={label} title={label} className="-ms-2">
      <ChevronLeft aria-hidden="true" className="size-5 rtl:-scale-x-100" />
    </Button>
  );
}

/** A view with a toolbar and scrolling content. `narrow` suits forms and reading. */
export function Page({
  title,
  leading,
  actions,
  description,
  width = 'wide',
  children,
}: {
  title: ReactNode;
  leading?: ReactNode;
  actions?: ReactNode;
  description?: ReactNode;
  width?: 'wide' | 'narrow';
  children: ReactNode;
}) {
  return (
    // The scroll padding keeps a focused control clear of the toolbar (WCAG 2.4.11).
    <div className="flex-1 scroll-pt-16 overflow-y-auto">
      <Toolbar title={title} leading={leading}>{actions}</Toolbar>
      <div className={cn('mx-auto px-6 pt-1 pb-12', width === 'narrow' ? 'max-w-2xl' : 'max-w-5xl')}>
        {description && <p className="mb-6 max-w-2xl text-sm text-fg-2">{description}</p>}
        {children}
      </div>
    </div>
  );
}

/** What a list shows before it has anything: what belongs here and how to begin. */
export function EmptyState({
  icon: Icon,
  title,
  description,
  children,
}: {
  icon: LucideIcon;
  title: string;
  description: ReactNode;
  /** The action that ends the empty state. */
  children?: ReactNode;
}) {
  return (
    <div className="flex flex-col items-center px-4 py-16 text-center">
      <span aria-hidden="true" className="mb-4 flex size-14 items-center justify-center rounded-2xl bg-fill-1 text-fg-2">
        <Icon size={26} strokeWidth={1.75} />
      </span>
      <h2 className="mb-1.5 text-base font-semibold text-fg">{title}</h2>
      <p className="mb-6 max-w-md text-sm text-fg-2">{description}</p>
      {children}
    </div>
  );
}

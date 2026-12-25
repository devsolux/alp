import { cn } from '@/lib/utils';

/** A decorative arrow in the reading direction: `→`, and `←` in Arabic. */
export function ForwardArrow({ className }: { className?: string }) {
  return <span aria-hidden="true" className={cn('inline-block rtl:-scale-x-100', className)}>→</span>;
}

import { useTranslation } from '@/lib/i18n';
interface Props {
  /** What ALP is doing, already translated (the stream sets it), or empty. */
  phase: string;
}

/** Shown until the first token arrives: three dots and what ALP is doing. */
export function StreamingDots({ phase }: Props) {
  const t = useTranslation();
  return (
    <div className="flex items-center gap-2.5 py-2 text-fg-3">
      <div className="flex gap-1" aria-hidden="true">
        <span className="size-1.5 animate-bounce rounded-full bg-current [animation-delay:0ms]" />
        <span className="size-1.5 animate-bounce rounded-full bg-current [animation-delay:150ms]" />
        <span className="size-1.5 animate-bounce rounded-full bg-current [animation-delay:300ms]" />
      </div>
      <span className="text-callout">{phase || t('Thinking…')}</span>
    </div>
  );
}

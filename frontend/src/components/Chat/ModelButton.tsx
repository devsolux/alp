import { ChevronsUpDown, Cloud } from 'lucide-react';
import { useTranslation } from '@/lib/i18n';
import { hostOfModel } from '@/lib/model-location';
import { shortcutLabel } from '@/lib/platform';
import { useAppStore } from '@/lib/store';
import { cn } from '@/lib/utils';

/**
 * The model that answers the next message and where it runs, beside the text it
 * will read. Opens the model picker.
 */
export function ModelButton() {
  const t = useTranslation();
  const selectedModel = useAppStore((s) => s.selectedModel);
  const serverModel = useAppStore((s) => s.serverInfo?.model);
  const models = useAppStore((s) => s.models);
  const modelLoading = useAppStore((s) => s.modelLoading);
  const setCommandPaletteOpen = useAppStore((s) => s.setCommandPaletteOpen);

  const name = selectedModel || serverModel || '';
  const host = name ? hostOfModel(models, name) : null;
  const status = modelLoading ? t('Loading model…') : host ? t(host.label) : '';

  return (
    <button
      type="button"
      onClick={() => setCommandPaletteOpen(true)}
      aria-label={t('Choose a model. Current: {1}{2}', { 1: name || t('none'), 2: status ? `, ${status}` : '' })}
      title={t('Choose a model ({1})', { 1: shortcutLabel('K') })}
      className="inline-flex h-8 min-w-0 items-center gap-2 rounded-full ps-2.5 pe-2 text-callout text-fg-2 transition-colors hover:bg-fill-1 hover:text-fg"
    >
      {host && host.location !== 'local' ? (
        <Cloud size={14} className="shrink-0 text-tint" aria-hidden="true" />
      ) : (
        <span
          aria-hidden="true"
          className={cn('size-2 shrink-0 rounded-full', name ? 'bg-tint' : 'bg-fg-3', modelLoading && 'animate-pulse')}
        />
      )}
      <span className="truncate font-medium text-fg">{name ? <bdi>{name}</bdi> : t('Choose a model')}</span>
      {status && <span className="shrink-0 max-sm:hidden">{status}</span>}
      <ChevronsUpDown size={13} className="shrink-0 text-fg-3" aria-hidden="true" />
    </button>
  );
}

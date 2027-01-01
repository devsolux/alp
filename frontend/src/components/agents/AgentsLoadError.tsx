import { useTranslation } from '@/lib/i18n';
import { Button } from '@/components/ui/button';

/** Says that the agent list did not load. Agents shown below it are from the last answer. */
export function AgentsLoadError({ onRetry }: { onRetry: () => void }) {
  const t = useTranslation();
  return (
    <div role="alert" className="mb-4 flex flex-col items-start gap-2 rounded-xl border border-line bg-elevated p-4">
      <p className="text-sm font-medium text-fg">{t('Couldn’t load the agents.')}</p>
      <p className="text-callout text-fg-2">{t('Check that the ALP server is running, then try again.')}</p>
      <Button variant="outline" size="sm" onClick={onRetry}>{t('Try Again')}</Button>
    </div>
  );
}

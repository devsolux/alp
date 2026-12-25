import { useLocale, useTranslation } from '@/lib/i18n';
import type { ServerSettingsControl, ServerSettingsLoad } from '@/hooks/useServerSettings';
import { Button } from '@/components/ui/button';
import { SettingRow, Slider, Switch } from './controls';
import { localeTag } from '@/lib/locale';
import { errorText } from '@/lib/error-text';

/**
 * How much memory ALP adds to each message. The server saves each change to
 * config.toml and uses it from the next message on.
 */
export function MemoryContextRows({
  load,
  save,
  onRetry,
}: {
  load: ServerSettingsLoad;
  save: ServerSettingsControl['save'];
  onRetry: () => void;
}) {
  const t = useTranslation();
  const locale = useLocale();
  if (load.kind !== 'ready') {
    return (
      <SettingRow
        label={t('Memory context')}
        description={load.kind === 'error' ? errorText(load.message, t) : t('Checking…')}
      >
        {load.kind === 'error' && (
          <Button variant="outline" size="xs" onClick={onRetry}>{t('Retry')}</Button>
        )}
      </SettingRow>
    );
  }
  const values = load.values;
  const enabled = values['agent.context_from_memory'];
  const percent = new Intl.NumberFormat(localeTag(locale), { style: 'percent' });
  return (
    <>
      <SettingRow
        label={t('Memory context')}
        description={t('Adds relevant memories to each message.')}
        controlId="settings-memory-context"
      >
        <Switch
          id="settings-memory-context"
          describedBy="settings-memory-context-description"
          checked={enabled}
          onCheckedChange={(next) => void save({ 'agent.context_from_memory': next })}
        />
      </SettingRow>
      {enabled && (
        <>
          <SettingRow
            label={t('Results added')}
            description={t('The most memories added to one message.')}
            controlId="settings-memory-top-k"
          >
            <Slider
              id="settings-memory-top-k"
              min={1}
              max={20}
              step={1}
              value={values['tools.storage.context_top_k']}
              onChange={(value) => void save({ 'tools.storage.context_top_k': Number(value) }, { debounce: true })}
            />
          </SettingRow>
          <SettingRow
            label={t('Minimum relevance')}
            description={t('Memories scoring below this are left out.')}
            controlId="settings-memory-min-score"
          >
            <Slider
              id="settings-memory-min-score"
              min={0}
              max={1}
              step={0.05}
              value={values['tools.storage.context_min_score']}
              format={(value) => percent.format(value)}
              onChange={(value) => void save({ 'tools.storage.context_min_score': Number(value) }, { debounce: true })}
            />
          </SettingRow>
          <SettingRow
            label={t('Max context tokens')}
            description={t('The most tokens memories may take up.')}
            controlId="settings-memory-max-tokens"
          >
            <Slider
              id="settings-memory-max-tokens"
              min={256}
              max={8192}
              step={256}
              value={values['tools.storage.context_max_tokens']}
              onChange={(value) => void save({ 'tools.storage.context_max_tokens': Number(value) }, { debounce: true })}
            />
          </SettingRow>
        </>
      )}
    </>
  );
}

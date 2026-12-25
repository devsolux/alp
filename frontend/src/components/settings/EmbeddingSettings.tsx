import { useCallback, useEffect, useRef, useState } from 'react';
import { Download, RefreshCw } from 'lucide-react';
import { useLocale, useTranslation } from '@/lib/i18n';
import {
  cancelReindex,
  fetchEmbeddingStatus,
  pullModel,
  startReindex,
  type EmbeddingStatus,
} from '@/lib/api';
import { cn } from '@/lib/utils';
import { Button } from '@/components/ui/button';
import { SELECT_CLASS, SettingRow, StatusText } from './controls';
import { coverageText, embeddingModelDescription, embeddingModelLabel } from './settings-labels';
import { localeTag } from '@/lib/locale';
import { errorText } from '@/lib/error-text';

export type EmbeddingLoad =
  | { kind: 'loading' }
  | { kind: 'ready'; status: EmbeddingStatus }
  | { kind: 'error'; message: string };

const POLL_MS = 1500;

/**
 * The embedding model and the knowledge it has embedded, as Settings rows.
 * Presentational: {@link EmbeddingSettings} loads the status and acts.
 */
export function EmbeddingRows({
  load,
  busy,
  actionError,
  onSelect,
  onDownload,
  onReindex,
  onCancel,
  onRetry,
}: {
  load: EmbeddingLoad;
  /** What is in progress: saving a new model or downloading one. */
  busy: 'saving' | 'downloading' | null;
  actionError: string;
  onSelect: (model: string) => void;
  onDownload: () => void;
  onReindex: () => void;
  onCancel: () => void;
  onRetry: () => void;
}) {
  const t = useTranslation();
  const locale = useLocale();
  const numbers = new Intl.NumberFormat(localeTag(locale));

  if (load.kind !== 'ready') {
    return (
      <SettingRow
        label={t('Embedding model')}
        description={load.kind === 'error' ? errorText(load.message, t) : t('Checking the embedding model…')}
      >
        {load.kind === 'error' && (
          <Button variant="outline" size="xs" onClick={onRetry}>{t('Retry')}</Button>
        )}
      </SettingRow>
    );
  }

  const { status } = load;
  const selected = status.models.find((model) => model.name === status.model);
  const { reindex, coverage } = status;
  const running = reindex.state === 'running';
  const toEmbed = coverage.stale + coverage.missing;

  const health = !status.ollama_running
    ? { tone: 'danger' as const, text: t('Ollama isn’t running') }
    : status.installed
      ? { tone: 'positive' as const, text: t('Ready') }
      : busy === 'downloading'
        ? { tone: 'neutral' as const, text: t('Downloading…') }
        : { tone: 'neutral' as const, text: t('Not downloaded') };
  const healthDescription = !status.ollama_running
    ? t('Start Ollama at {1} to embed new knowledge. Until then ALP finds it by keyword.', { 1: status.host })
    : status.installed
      ? t('Ollama at {1} embeds new memories and synced knowledge with this model.', { 1: status.host })
      : t('Download the model in Ollama to search by meaning. Until then ALP finds knowledge by keyword.');

  return (
    <>
      <SettingRow
        label={t('Embedding model')}
        description={embeddingModelDescription(t, selected)}
        controlId="settings-embedding-model"
      >
        <select
          id="settings-embedding-model"
          aria-describedby="settings-embedding-model-description"
          value={status.model}
          disabled={busy !== null || running}
          onChange={(event) => onSelect(event.target.value)}
          className={`w-56 ${SELECT_CLASS}`}
        >
          {status.models.map((model) => (
            <option key={model.name} value={model.name}>{embeddingModelLabel(t, model, status.ollama_running)}</option>
          ))}
        </select>
      </SettingRow>
      <SettingRow label={t('Status')} description={healthDescription}>
        <div className="flex items-center gap-2">
          <StatusText tone={health.tone}>{health.text}</StatusText>
          {status.ollama_running && !status.installed && (
            <Button variant="secondary" size="sm" onClick={onDownload} disabled={busy !== null}>
              <Download aria-hidden="true" className={cn(busy === 'downloading' && 'animate-pulse motion-reduce:animate-none')} />
              {t('Download')}
            </Button>
          )}
        </div>
      </SettingRow>
      <SettingRow label={t('Knowledge index')} description={coverageText(t, coverage)}>
        {running ? (
          <div className="flex items-center gap-2">
            <progress
              value={reindex.done}
              max={Math.max(reindex.total, 1)}
              aria-label={t('Re-embedding progress')}
              className="h-1.5 w-24 accent-tint"
            />
            <span className="text-xs whitespace-nowrap text-fg-2 tabular-nums">
              {t('{1} of {2}', { 1: numbers.format(reindex.done), 2: numbers.format(reindex.total) })}
            </span>
            <Button variant="outline" size="sm" onClick={onCancel}>{t('Stop')}</Button>
          </div>
        ) : (
          <Button
            variant="secondary"
            size="sm"
            onClick={onReindex}
            disabled={toEmbed === 0 || !status.installed || busy !== null}
          >
            <RefreshCw aria-hidden="true" />
            {t('Re-embed')}
          </Button>
        )}
      </SettingRow>
      {/* Always mounted so a new message is announced. */}
      <p role="alert" className={cn('text-xs text-danger', (actionError || reindex.state === 'failed') && 'py-3')}>
        {actionError || (reindex.state === 'failed' ? t('Re-embedding stopped: {1}', { 1: reindex.error }) : '')}
      </p>
    </>
  );
}

/**
 * Loads the embedding status, saves a new model through `onModelChange`
 * (the shared server settings, which report their own errors), downloads it
 * and re-embeds the knowledge index, polling while that runs.
 */
export function EmbeddingSettings({
  apiUrl,
  onModelChange,
}: {
  apiUrl: string;
  onModelChange: (model: string) => Promise<unknown>;
}) {
  const t = useTranslation();
  const [load, setLoad] = useState<EmbeddingLoad>({ kind: 'loading' });
  const [busy, setBusy] = useState<'saving' | 'downloading' | null>(null);
  const [actionError, setActionError] = useState('');
  const request = useRef(0);

  const refresh = useCallback(async (quiet = false) => {
    const mine = ++request.current;
    if (!quiet) setLoad({ kind: 'loading' });
    try {
      const status = await fetchEmbeddingStatus();
      if (mine === request.current) setLoad({ kind: 'ready', status });
    } catch (error) {
      if (mine === request.current && !quiet) {
        setLoad({ kind: 'error', message: error instanceof Error ? error.message : String(error) });
      }
    }
  }, []);

  useEffect(() => {
    void refresh();
    return () => { ++request.current; };
  }, [refresh, apiUrl]);

  const running = load.kind === 'ready' && load.status.reindex.state === 'running';
  useEffect(() => {
    if (!running) return;
    const timer = setTimeout(() => { void refresh(true); }, POLL_MS);
    return () => clearTimeout(timer);
  }, [running, load, refresh]);

  const act = async (kind: 'saving' | 'downloading' | null, action: () => Promise<unknown>, failure: string) => {
    setBusy(kind);
    setActionError('');
    try {
      await action();
    } catch (error) {
      setActionError(errorText(error, t, failure));
    } finally {
      setBusy(null);
      await refresh(true);
    }
  };

  const model = load.kind === 'ready' ? load.status.model : '';
  return (
    <EmbeddingRows
      load={load}
      busy={busy}
      actionError={actionError}
      onRetry={() => { void refresh(); }}
      onSelect={(next) => void act('saving', () => onModelChange(next), t('Couldn’t save the embedding model. Try again.'))}
      onDownload={() => void act('downloading', () => pullModel(model), t('Couldn’t download {1}. Check that Ollama is running, then try again.', { 1: model }))}
      onReindex={() => void act(null, startReindex, t('Couldn’t start re-embedding. Try again.'))}
      onCancel={() => void act(null, cancelReindex, t('Couldn’t stop re-embedding. Try again.'))}
    />
  );
}

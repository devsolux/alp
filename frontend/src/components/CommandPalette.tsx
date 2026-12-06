import { useLocale, useTranslation } from '@/lib/i18n';
import { localeDirection, logicalArrowKey, type Locale, type Translate } from '@/lib/locale';
import { useState, useRef, useEffect, useCallback, useId } from 'react';
import { Dialog as DialogPrimitive } from '@base-ui/react/dialog';
import { Search, Cpu, X, Download, Loader2, Trash2, Check, Cloud, Key, Eye, EyeOff } from 'lucide-react';
import { useAppStore } from '../lib/store';
import { isMacPlatform } from '../lib/platform';
import { cn } from '../lib/utils';
import { describeModelHost } from '../lib/model-location';
import { ConfirmDialog } from './ui/confirm-dialog';
import { formatDownloadSize } from '@/lib/format';
import {
  CLOUD_PROVIDER_OPTIONS,
  DEFAULT_OLLAMA_MODEL,
  QWEN_OLLAMA_MODELS,
  cloudModelChoices,
  cloudModelLabel,
  type CloudProviderOption,
} from '@/lib/inference-sources';
import {
  pullModel,
  deleteModel,
  fetchCloudModels,
  fetchModels,
  preloadModel,
  isTauri,
  getCloudKeyStatus,
  saveCloudKey,
  type CloudProviderModels,
} from '../lib/api';

/** Model names stay as they are; `desc` adds the translated note. */
type ModelDescription = (t: Translate) => string;

/** What the catalogue says about each Qwen model the desktop app can download. */
function qwenDescription(id: string, name: string, index: number, count: number): ModelDescription {
  if (id === DEFAULT_OLLAMA_MODEL) return (t) => t('{1} — recommended default', { 1: name });
  if (index === 0) return (t) => t('{1} — fast, lightweight', { 1: name });
  if (index === count - 1) return (t) => t('{1} — largest', { 1: name });
  return () => name;
}

/**
 * Models people can download from the Ollama registry: the Qwen models the
 * desktop app picks from, then a few other families. Sizes are the registry's
 * download sizes.
 */
export const CATALOGUE_MODELS: Array<{ id: string; sizeGb: number; desc: ModelDescription }> = [
  ...QWEN_OLLAMA_MODELS.map((model, index, all) => ({
    id: model.id,
    sizeGb: model.sizeGb,
    desc: qwenDescription(model.id, model.name, index, all.length),
  })),
  { id: 'llama3.3:70b', sizeGb: 43, desc: () => 'Llama 3.3 70B' },
  { id: 'mistral:7b', sizeGb: 4.1, desc: () => 'Mistral 7B' },
  { id: 'gemma3:4b', sizeGb: 3.3, desc: () => 'Gemma 3 4B' },
  { id: 'deepseek-r1:7b', sizeGb: 4.7, desc: () => 'DeepSeek R1 7B' },
  { id: 'phi4:14b', sizeGb: 9.1, desc: () => 'Phi-4 14B' },
];

/** Notes for ALP's own picks; other models show only their id. */
export const CLOUD_MODEL_NOTES: Record<string, ModelDescription> = {
  'claude-sonnet-5-5': (t) => t('{1} — balanced', { 1: 'Claude Sonnet 5.5' }),
  'claude-opus-5-5': (t) => t('{1} — most capable', { 1: 'Claude Opus 5.5' }),
  'claude-haiku-5-5': (t) => t('{1} — fastest', { 1: 'Claude Haiku 5.5' }),
  'gpt-6.2-sol': (t) => t('{1} — balanced', { 1: 'GPT-6.2 Sol' }),
  'gpt-6.2-astra': (t) => t('{1} — most capable', { 1: 'GPT-6.2 Astra' }),
  'gpt-6-luna': (t) => t('{1} — fastest', { 1: 'GPT-6 Luna' }),
  'gemini-3.8-flash': (t) => t('{1} — fast', { 1: 'Gemini 3.8 Flash' }),
  'gemini-3.5-flash-lite': (t) => t('{1} — lightweight', { 1: 'Gemini 3.5 Flash Lite' }),
  'openrouter/auto': (t) => t('Auto — best model for the task'),
};

/** The second line under a cloud model: its note, or the aggregator that serves it. */
export function cloudModelNote(t: Translate, providerName: string, id: string): string {
  const note = CLOUD_MODEL_NOTES[id];
  if (note) return note(t);
  return cloudModelLabel(id) !== id ? t('{1} via {2}', { 1: cloudModelLabel(id), 2: providerName }) : '';
}

/** How many of a provider's models show before a search narrows the list. */
export const CLOUD_PREVIEW_COUNT = 8;

/**
 * The cloud models to show for one provider: the first few, or with a search
 * every match. ALP's picks come first because the lists keep them first.
 */
export function visibleCloudModels(models: readonly string[], query: string, locale: Locale): string[] {
  const needle = query.trim().toLocaleLowerCase(locale);
  return needle
    ? models.filter((id) => id.toLocaleLowerCase(locale).includes(needle))
    : models.slice(0, CLOUD_PREVIEW_COUNT);
}

type Tab = 'installed' | 'catalogue' | 'cloud';

export function CommandPalette() {
  const t = useTranslation();
  const locale = useLocale();
  const direction = localeDirection(locale);
  const [query, setQuery] = useState('');
  const [selectedIdx, setSelectedIdx] = useState(0);
  const [tab, setTab] = useState<Tab>('installed');
  const [pulling, setPulling] = useState<string | null>(null);
  const [pullError, setPullError] = useState<string | null>(null);
  const [pullSuccess, setPullSuccess] = useState<string | null>(null);
  const [deleting, setDeleting] = useState<string | null>(null);
  const [customModel, setCustomModel] = useState('');
  const [showKeys, setShowKeys] = useState<Record<string, boolean>>({});
  const [apiKeys, setApiKeys] = useState<Record<string, string>>({});
  const [cloudKeyStatus, setCloudKeyStatus] = useState<Record<string, boolean>>({});
  const [cloudKeyError, setCloudKeyError] = useState<string | null>(null);
  const [savingKey, setSavingKey] = useState<string | null>(null);
  const [pendingDelete, setPendingDelete] = useState<string | null>(null);
  /** What the server reports per provider: its key, and the live or built-in list. */
  const [cloudLists, setCloudLists] = useState<Record<string, CloudProviderModels>>({});
  const [customCloudModel, setCustomCloudModel] = useState('');
  const inputRef = useRef<HTMLInputElement>(null);
  const listRef = useRef<HTMLUListElement>(null);
  const baseId = useId();

  const models = useAppStore((s) => s.models);
  const selectedModel = useAppStore((s) => s.selectedModel);
  const setSelectedModel = useAppStore((s) => s.setSelectedModel);
  const setModels = useAppStore((s) => s.setModels);
  const setCommandPaletteOpen = useAppStore((s) => s.setCommandPaletteOpen);

  const installedIds = new Set(models.map((m) => m.id));
  const desktopKeyStorage = isTauri();

  const refreshCloudKeyStatus = useCallback(async () => {
    if (!desktopKeyStorage) {
      setCloudKeyStatus({});
      return;
    }
    try {
      setCloudKeyStatus(await getCloudKeyStatus());
      setCloudKeyError(null);
    } catch (e: any) {
      setCloudKeyError(e?.message || t('Failed to read cloud key status'));
    }
  }, [desktopKeyStorage, t]);

  const filtered = tab === 'installed'
    ? (query
        ? models.filter((m) => m.id.toLowerCase().includes(query.toLowerCase()))
        : models)
    : tab === 'catalogue'
    ? CATALOGUE_MODELS.filter((m) =>
        !installedIds.has(m.id) &&
        (!query || m.id.toLowerCase().includes(query.toLowerCase()) || m.desc(t).toLocaleLowerCase(locale).includes(query.toLocaleLowerCase(locale)))
      )
    : []; // cloud tab doesn't use filtered

  useEffect(() => {
    void refreshCloudKeyStatus();
  }, [refreshCloudKeyStatus]);

  // The providers' own model lists, through the server, which caches them.
  const refreshCloudLists = useCallback(async () => {
    try {
      const providers = await fetchCloudModels();
      setCloudLists(Object.fromEntries(providers.map((provider) => [provider.id, provider])));
    } catch {
      // The built-in lists still work.
    }
  }, []);

  useEffect(() => {
    if (tab === 'cloud') void refreshCloudLists();
  }, [tab, refreshCloudLists]);

  useEffect(() => {
    setSelectedIdx(0);
  }, [query, tab]);

  useEffect(() => {
    if (pullSuccess) {
      const t = setTimeout(() => setPullSuccess(null), 3000);
      return () => clearTimeout(t);
    }
  }, [pullSuccess]);

  const handleSelect = async (modelId: string) => {
    const previousModel = selectedModel;
    setSelectedModel(modelId);
    setCommandPaletteOpen(false);

    if (modelId !== previousModel) {
      const { setModelLoading, addLogEntry } = useAppStore.getState();
      setModelLoading(true);
      addLogEntry({ timestamp: Date.now(), level: 'info', category: 'model', message: t('Switching to {1}...', { 1: modelId }) });
      try {
        const status = await preloadModel(modelId);
        addLogEntry({
          timestamp: Date.now(),
          level: 'info',
          category: 'model',
          message: status === 'loaded' ? t('{1} loaded', { 1: modelId }) : t('Switched to {1}', { 1: modelId }),
        });
      } catch (e: any) {
        addLogEntry({ timestamp: Date.now(), level: 'error', category: 'model', message: t('Failed to load {1}: {2}', { 1: modelId, 2: e.message }) });
      } finally {
        setModelLoading(false);
      }
    }
  };

  const refreshModels = async () => {
    try {
      const m = await fetchModels();
      setModels(m);
    } catch {}
  };

  const handlePull = async (modelId: string) => {
    setPulling(modelId);
    setPullError(null);
    try {
      await pullModel(modelId);
      setPullSuccess(modelId);
      useAppStore.getState().addLogEntry({
        timestamp: Date.now(), level: 'info', category: 'model',
        message: t('Downloaded {1}', { 1: modelId }),
      });
      await refreshModels();
      setSelectedModel(modelId);
    } catch (e: any) {
      setPullError(e.message || t('Couldn’t download {1}. Check your connection and the model name, then try again.', { 1: modelId }));
      useAppStore.getState().addLogEntry({
        timestamp: Date.now(), level: 'error', category: 'model',
        message: t('Download failed for {1}: {2}', { 1: modelId, 2: e.message }),
      });
    } finally {
      setPulling(null);
    }
  };

  const handleDelete = async (modelId: string) => {
    setDeleting(modelId);
    try {
      await deleteModel(modelId);
      useAppStore.getState().addLogEntry({
        timestamp: Date.now(), level: 'info', category: 'model',
        message: t('Deleted {1}', { 1: modelId }),
      });
      await refreshModels();
      if (selectedModel === modelId) {
        const remaining = models.filter((m) => m.id !== modelId);
        if (remaining.length > 0) setSelectedModel(remaining[0].id);
      }
    } catch (e: any) {
      setPullError(e?.message
        ? t('Couldn’t delete {1}. {2}', { 1: modelId, 2: e.message })
        : t('Couldn’t delete {1}. Check that Ollama is running, then try again.', { 1: modelId }));
    } finally {
      setDeleting(null);
    }
  };

  const handleCustomPull = async () => {
    const name = customModel.trim();
    if (!name) return;
    await handlePull(name);
    setCustomModel('');
  };

  const handleSaveKey = async (provider: CloudProviderOption, value: string) => {
    const keyValue = value.trim();
    setSavingKey(provider.keyName);
    setCloudKeyError(null);

    try {
      await saveCloudKey(provider.keyName, keyValue);
      setApiKeys((prev) => ({ ...prev, [provider.keyName]: '' }));
      await refreshCloudKeyStatus();
      useAppStore.getState().addLogEntry({
        timestamp: Date.now(), level: 'info', category: 'model',
        message: keyValue
          ? t('{1} API key saved. Refreshing the model list…', { 1: provider.name })
          : t('{1} API key removed. Refreshing the model list…', { 1: provider.name }),
      });
      await Promise.all([refreshModels(), refreshCloudLists()]);
    } catch (e: any) {
      setCloudKeyError(e?.message || t('Failed to save {1} API key', { 1: provider.name }));
    } finally {
      setSavingKey(null);
    }
  };

  const handleKeyBlur = (provider: CloudProviderOption) => {
    const draft = apiKeys[provider.keyName] || '';
    if (draft.trim()) void handleSaveKey(provider, draft);
  };

  const TABS: Tab[] = ['installed', 'catalogue', 'cloud'];
  const TAB_LABELS: Record<Tab, string> = {
    installed: t('Installed ({1})', { 1: models.length }),
    catalogue: t('Download'),
    cloud: t('Cloud'),
  };
  const close = () => setCommandPaletteOpen(false);
  const returnKey = isMacPlatform() ? 'Return' : 'Enter';

  const handleKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === 'ArrowDown') {
      e.preventDefault();
      setSelectedIdx((i) => Math.min(i + 1, filtered.length - 1));
    } else if (e.key === 'ArrowUp') {
      e.preventDefault();
      setSelectedIdx((i) => Math.max(i - 1, 0));
    } else if (e.key === 'Enter' && tab === 'installed' && filtered.length > 0) {
      e.preventDefault();
      const model = filtered[selectedIdx] as (typeof models)[number];
      handleSelect(model.id);
    }
  };

  // Keep the highlighted row in view while arrowing through a long list.
  useEffect(() => {
    listRef.current
      ?.querySelector<HTMLElement>(`[data-index="${selectedIdx}"]`)
      ?.scrollIntoView({ block: 'nearest' });
  }, [selectedIdx]);

  const handleTabKeyDown = (e: React.KeyboardEvent) => {
    const i = TABS.indexOf(tab);
    let next: Tab | null = null;
    const key = logicalArrowKey(e.key, direction);
    if (key === 'ArrowRight') next = TABS[(i + 1) % TABS.length];
    else if (key === 'ArrowLeft') next = TABS[(i - 1 + TABS.length) % TABS.length];
    else if (e.key === 'Home') next = TABS[0];
    else if (e.key === 'End') next = TABS[TABS.length - 1];
    if (!next) return;
    e.preventDefault();
    setTab(next);
    document.getElementById(`${baseId}-tab-${next}`)?.focus();
  };

  const pill = 'inline-flex h-5 shrink-0 items-center rounded-full px-2 text-footnote font-medium';

  return (
    <DialogPrimitive.Root open onOpenChange={(open) => { if (!open) close(); }}>
      <DialogPrimitive.Portal>
        <DialogPrimitive.Backdrop className="fixed inset-0 z-50 bg-black/30 duration-150 dark:bg-black/55 data-open:animate-in data-open:fade-in-0" />
        <DialogPrimitive.Popup
          initialFocus={inputRef}
          className="fixed top-[12vh] left-1/2 z-50 flex max-h-[76vh] w-[calc(100%-2rem)] max-w-xl -translate-x-1/2 flex-col overflow-hidden rounded-xl bg-elevated text-fg shadow-overlay ring-1 ring-line outline-none duration-150 data-open:animate-in data-open:fade-in-0 data-open:zoom-in-95"
        >
          <DialogPrimitive.Title className="sr-only">{t('Choose a Model')}</DialogPrimitive.Title>

          {/* Search */}
          <div className="flex items-center gap-3 border-b border-line px-4 py-3">
            <Search size={18} className="shrink-0 text-fg-3" aria-hidden="true" />
            <input
              ref={inputRef}
              type="search"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              onKeyDown={handleKeyDown}
              aria-label={tab === 'catalogue' ? t('Search models to download') : tab === 'cloud' ? t('Search cloud models') : t('Search installed models')}
              placeholder={tab === 'catalogue' ? t('Search models to download') : tab === 'cloud' ? t('Search cloud models') : t('Search models')}
              className="min-w-0 flex-1 bg-transparent text-[0.9375rem] text-fg outline-none placeholder:text-fg-3 disabled:cursor-default [&::-webkit-search-cancel-button]:hidden"
            />
            <DialogPrimitive.Close
              aria-label={t('Close')}
              className="inline-flex size-7 shrink-0 items-center justify-center rounded-md text-fg-3 transition-colors hover:bg-fill-1 hover:text-fg"
            >
              <X size={16} aria-hidden="true" />
            </DialogPrimitive.Close>
          </div>

          {/* Tabs */}
          <div role="tablist" aria-label={t('Model sources')} className="flex gap-1 border-b border-line px-3 pt-1.5" onKeyDown={handleTabKeyDown}>
            {TABS.map((tabId) => (
              <button
                key={tabId}
                id={`${baseId}-tab-${tabId}`}
                type="button"
                role="tab"
                aria-selected={tab === tabId}
                aria-controls={`${baseId}-panel`}
                tabIndex={tab === tabId ? 0 : -1}
                onClick={() => setTab(tabId)}
                className={cn(
                  '-mb-px border-b-2 px-3 pt-1 pb-2 text-callout font-medium transition-colors',
                  tab === tabId ? 'border-tint text-fg' : 'border-transparent text-fg-3 hover:text-fg-2',
                )}
              >
                {TAB_LABELS[tabId]}
              </button>
            ))}
          </div>

          {/* Status messages */}
          <div aria-live="polite">
            {pullError && (
              <div role="alert" className="bg-danger/8 px-4 py-2 text-xs text-danger">
                {pullError}
              </div>
            )}
            {pullSuccess && (
              <div className="flex items-center gap-1.5 bg-positive/8 px-4 py-2 text-xs text-positive">
                <Check size={12} aria-hidden="true" /> {t('Downloaded {1}', { 1: pullSuccess })}
              </div>
            )}
            {tab === 'cloud' && cloudKeyError && (
              <div role="alert" className="bg-danger/8 px-4 py-2 text-xs text-danger">
                {cloudKeyError}
              </div>
            )}
          </div>

          {/* Results */}
          <div
            id={`${baseId}-panel`}
            role="tabpanel"
            aria-labelledby={`${baseId}-tab-${tab}`}
            className="min-h-0 flex-1 overflow-y-auto py-1.5"
          >
            {tab === 'installed' ? (
              filtered.length === 0 ? (
                <p className="px-4 py-8 text-center text-sm text-fg-3">
                  {models.length === 0
                    ? t('No models yet. Open Download to get one.')
                    : t('No models match your search.')}
                </p>
              ) : (
                <ul ref={listRef} aria-label={t('Installed models')} className="px-1.5">
                  {(filtered as typeof models).map((model, idx) => {
                    const isActive = model.id === selectedModel;
                    const isSelected = idx === selectedIdx;
                    const isDeleting = deleting === model.id;
                    const host = describeModelHost(model.location);
                    const isCloud = host.location === 'cloud';
                    // Only models on ALP's own local engines can be deleted here;
                    // a self-hosted NIM is local but isn't managed by ALP.
                    const canDelete = model.owned_by === 'alp' && !isCloud;
                    return (
                      <li
                        key={model.id}
                        data-index={idx}
                        className={cn(
                          'group flex items-center gap-1 rounded-lg pe-1.5 transition-colors',
                          isSelected ? 'bg-fill-1' : 'hover:bg-fill-1',
                        )}
                        onMouseMove={() => idx !== selectedIdx && setSelectedIdx(idx)}
                      >
                        <button
                          type="button"
                          onClick={() => handleSelect(model.id)}
                          aria-current={isActive ? 'true' : undefined}
                          className="flex min-w-0 flex-1 items-center gap-3 rounded-lg px-2.5 py-2 text-start"
                        >
                          {isCloud ? (
                            <Cloud size={16} aria-hidden="true" className={isActive ? 'text-tint' : 'text-fg-3'} />
                          ) : (
                            <Cpu size={16} aria-hidden="true" className={isActive ? 'text-tint' : 'text-fg-3'} />
                          )}
                          <span className={cn('min-w-0 flex-1 truncate text-sm', isActive ? 'font-medium text-fg' : 'text-fg')}>
                            {model.id}
                          </span>
                          <span className="shrink-0 text-footnote text-fg-3">{t(host.label)}</span>
                          {isActive && (
                            <span className={cn(pill, 'bg-tint-soft text-tint')}>{t('In Use')}</span>
                          )}
                        </button>
                        {canDelete && (
                          <button
                            type="button"
                            onClick={() => setPendingDelete(model.id)}
                            disabled={isDeleting}
                            aria-label={t('Delete {1}', { 1: model.id })}
                            title={t('Delete model')}
                            className={cn(
                              'inline-flex size-7 shrink-0 items-center justify-center rounded-md text-fg-3 transition-opacity hover:bg-fill-2 hover:text-danger',
                              isDeleting
                                ? 'opacity-100'
                                : 'opacity-0 group-hover:opacity-100 group-focus-within:opacity-100 focus-visible:opacity-100 [@media(hover:none)]:opacity-100',
                            )}
                          >
                            {isDeleting ? <Loader2 size={14} className="animate-spin" aria-hidden="true" /> : <Trash2 size={14} aria-hidden="true" />}
                          </button>
                        )}
                      </li>
                    );
                  })}
                </ul>
              )
            ) : tab === 'catalogue' ? (
              <>
                <ul aria-label={t('Models to download')} className="px-1.5">
                  {(filtered as typeof CATALOGUE_MODELS).map((model) => {
                    const isPulling = pulling === model.id;
                    const justInstalled = pullSuccess === model.id;
                    return (
                      <li key={model.id} className="flex items-center gap-3 rounded-lg px-2.5 py-2">
                        <Download size={16} className="shrink-0 text-fg-3" aria-hidden="true" />
                        <div className="min-w-0 flex-1">
                          <div className="truncate text-sm text-fg">{model.id}</div>
                          <div className="truncate text-footnote text-fg-3">{model.desc(t)} · {formatDownloadSize(model.sizeGb, locale, t)}</div>
                        </div>
                        <button
                          type="button"
                          onClick={() => handlePull(model.id)}
                          disabled={!!pulling || justInstalled}
                          aria-label={justInstalled ? t('{1} installed', { 1: model.id }) : t('Download {1}', { 1: model.id })}
                          className={cn(
                            'inline-flex h-7 shrink-0 items-center gap-1.5 rounded-md px-3 text-xs font-medium transition-colors disabled:cursor-not-allowed',
                            justInstalled
                              ? 'bg-tint-soft text-tint'
                              : 'bg-tint text-on-tint hover:bg-tint-hover disabled:opacity-50',
                          )}
                        >
                          {isPulling ? <><Loader2 size={12} className="animate-spin" aria-hidden="true" /> {t('Downloading…')}</> :
                           justInstalled ? <><Check size={12} aria-hidden="true" /> {t('Installed')}</> :
                           <><Download size={12} aria-hidden="true" /> {t('Download')}</>}
                        </button>
                      </li>
                    );
                  })}
                </ul>
                <div className="mx-4 mt-2 border-t border-line pt-3 pb-1">
                  <label htmlFor={`${baseId}-custom`} className="mb-2 block text-footnote text-fg-2">
                    {t('Or enter any Ollama model name')}
                  </label>
                  <div className="flex gap-2">
                    <input
                      id={`${baseId}-custom`}
                      type="text" value={customModel}
                      onChange={(e) => setCustomModel(e.target.value)}
                      onKeyDown={(e) => { if (e.key === 'Enter') { e.preventDefault(); handleCustomPull(); } }}
                      placeholder={t('e.g. {1}', { 1: 'codellama:7b' })}
                      className="h-8 min-w-0 flex-1 rounded-md border border-line-strong bg-field px-2.5 text-sm text-fg outline-none placeholder:text-fg-3 focus-visible:border-tint focus-visible:ring-2 focus-visible:ring-ring/30"
                    />
                    <button
                      type="button"
                      onClick={handleCustomPull} disabled={!customModel.trim() || !!pulling}
                      className="inline-flex h-8 items-center gap-1.5 rounded-md bg-tint px-3 text-xs font-medium text-on-tint transition-colors hover:bg-tint-hover disabled:cursor-not-allowed disabled:opacity-50"
                    >
                      <Download size={12} aria-hidden="true" />
                      {t('Download')}
                    </button>
                  </div>
                </div>
              </>
            ) : (
              /* ── Cloud Models tab ── */
              <div className="px-4 py-2">
                <p className="mb-3 text-xs text-fg-2">
                  {desktopKeyStorage
                    ? t('Add an API key to use that provider’s models. Keys are kept in secure desktop storage.')
                    : t('Cloud provider keys are set in the server environment. Restart the server after you change them.')}
                </p>

                {CLOUD_PROVIDER_OPTIONS.map((provider) => {
                  const key = apiKeys[provider.keyName] || '';
                  const listed = cloudLists[provider.id];
                  const hasSavedKey = !!cloudKeyStatus[provider.keyName];
                  // The browser can't read the keychain; the server says which keys it has.
                  const hasKey = hasSavedKey || !!listed?.key_configured || !!key.trim();
                  const isVisible = showKeys[provider.keyName];
                  const isSaving = savingKey === provider.keyName;
                  const inputId = `${baseId}-key-${provider.keyName}`;
                  const choices = cloudModelChoices(provider, listed?.source === 'live' ? listed.models : null);
                  const shown = visibleCloudModels(choices.models, query, locale);
                  const hidden = query.trim() ? 0 : choices.models.length - shown.length;

                  return (
                    <section key={provider.id} className="mb-4" aria-labelledby={`${inputId}-label`}>
                      <div className="mb-2 flex items-center gap-2">
                        <Cloud size={14} aria-hidden="true" className={hasKey ? 'text-positive' : 'text-fg-3'} />
                        <h3 id={`${inputId}-label`} className="text-xs font-semibold text-fg">{provider.name}</h3>
                        {hasKey && (
                          <span className={cn(pill, 'bg-positive/10 text-positive')}>{t('Connected')}</span>
                        )}
                      </div>

                      <div className="mb-2 flex gap-1.5">
                        <div className="flex flex-1 items-center rounded-md border border-line-strong bg-field focus-within:border-tint focus-within:ring-2 focus-within:ring-ring/30">
                          <Key size={12} className="ms-2.5 shrink-0 text-fg-3" aria-hidden="true" />
                          <input
                            id={inputId}
                            type={isVisible ? 'text' : 'password'}
                            value={key}
                            onChange={(e) => setApiKeys((prev) => ({ ...prev, [provider.keyName]: e.target.value }))}
                            onBlur={() => handleKeyBlur(provider)}
                            aria-label={t('{1} API key', { 1: provider.name })}
                            placeholder={hasSavedKey ? t('Saved in secure storage') : provider.keyName}
                            disabled={!desktopKeyStorage || isSaving}
                            autoComplete="off"
                            spellCheck={false}
                            className="min-w-0 flex-1 bg-transparent px-2 py-1.5 font-mono text-xs text-fg outline-none placeholder:text-fg-3 disabled:cursor-not-allowed"
                          />
                          <button
                            type="button"
                            onClick={() => setShowKeys((prev) => ({ ...prev, [provider.keyName]: !prev[provider.keyName] }))}
                            aria-label={isVisible ? t('Hide {1} key', { 1: provider.name }) : t('Show {1} key', { 1: provider.name })}
                            aria-pressed={isVisible}
                            className="inline-flex size-7 shrink-0 items-center justify-center rounded-md text-fg-3 hover:text-fg"
                          >
                            {isVisible ? <EyeOff size={13} aria-hidden="true" /> : <Eye size={13} aria-hidden="true" />}
                          </button>
                        </div>
                        {hasSavedKey && (
                          <button
                            type="button"
                            onClick={() => handleSaveKey(provider, '')}
                            disabled={isSaving}
                            className="h-8 shrink-0 rounded-md border border-danger/40 px-2.5 text-xs font-medium text-danger transition-colors hover:bg-danger/8 disabled:opacity-50"
                          >
                            {isSaving ? t('Saving…') : t('Remove Key')}
                          </button>
                        )}
                      </div>

                      {hasKey && (
                        <>
                          <p className="ms-5 mb-1 text-footnote text-fg-3">
                            {choices.source === 'live'
                              ? t('The models {1} offers with this key.', { 1: provider.name })
                              : t('{1} didn’t list its models, so these are ALP’s suggestions.', { 1: provider.name })}
                          </p>
                          {shown.length === 0 ? (
                            <p className="ms-5 px-2.5 py-1.5 text-xs text-fg-3">{t('No models match your search.')}</p>
                          ) : (
                            <ul className="ms-5 flex flex-col gap-0.5" aria-label={t('{1} models', { 1: provider.name })}>
                              {shown.map((id) => {
                                const isActive = id === selectedModel;
                                const note = cloudModelNote(t, provider.name, id);
                                return (
                                  <li key={id}>
                                    <button
                                      type="button"
                                      onClick={() => handleSelect(id)}
                                      aria-current={isActive ? 'true' : undefined}
                                      className={cn(
                                        'flex w-full items-center gap-2 rounded-md px-2.5 py-1.5 text-start transition-colors',
                                        isActive ? 'bg-tint-soft' : 'hover:bg-fill-1',
                                      )}
                                    >
                                      <Cloud size={12} aria-hidden="true" className={isActive ? 'text-tint' : 'text-fg-3'} />
                                      <span className="min-w-0 flex-1">
                                        <span className={cn('block truncate text-xs', isActive ? 'font-medium text-tint' : 'text-fg')}>
                                          {id}
                                        </span>
                                        {note && <span className="block truncate text-footnote text-fg-3">{note}</span>}
                                      </span>
                                      {isActive && (
                                        <span className={cn(pill, 'bg-tint-soft text-tint')}>{t('In Use')}</span>
                                      )}
                                    </button>
                                  </li>
                                );
                              })}
                            </ul>
                          )}
                          {hidden > 0 && (
                            <p className="ms-5 px-2.5 pt-1 text-footnote text-fg-3">
                              {t.plural(hidden, '{1} more model. Search to find it.', '{1} more models. Search to find them.')}
                            </p>
                          )}
                        </>
                      )}
                    </section>
                  );
                })}

                <div className="mt-2 border-t border-line pt-3 pb-1">
                  <label htmlFor={`${baseId}-cloud-custom`} className="mb-2 block text-footnote text-fg-2">
                    {t('Or enter any cloud model ID')}
                  </label>
                  <div className="flex gap-2">
                    <input
                      id={`${baseId}-cloud-custom`}
                      type="text"
                      dir="ltr"
                      value={customCloudModel}
                      onChange={(e) => setCustomCloudModel(e.target.value)}
                      onKeyDown={(e) => {
                        if (e.key === 'Enter' && customCloudModel.trim()) {
                          e.preventDefault();
                          void handleSelect(customCloudModel.trim());
                        }
                      }}
                      placeholder={t('e.g. {1}', { 1: 'openrouter/qwen/qwen3.6-plus' })}
                      autoCapitalize="off"
                      autoComplete="off"
                      spellCheck={false}
                      className="h-8 min-w-0 flex-1 rounded-md border border-line-strong bg-field px-2.5 text-sm text-fg outline-none placeholder:text-fg-3 focus-visible:border-tint focus-visible:ring-2 focus-visible:ring-ring/30"
                    />
                    <button
                      type="button"
                      onClick={() => void handleSelect(customCloudModel.trim())}
                      disabled={!customCloudModel.trim()}
                      className="inline-flex h-8 items-center gap-1.5 rounded-md bg-tint px-3 text-xs font-medium text-on-tint transition-colors hover:bg-tint-hover disabled:cursor-not-allowed disabled:opacity-50"
                    >
                      {t('Use Model')}
                    </button>
                  </div>
                </div>
              </div>
            )}
          </div>

          {/* Footer */}
          <div className="flex items-center gap-4 border-t border-line px-4 py-2 text-footnote text-fg-3">
            {tab === 'installed' ? (
              <>
                <span>{t('↑↓ to move')}</span>
                <span>{t('{1} to choose', { 1: t(returnKey) })}</span>
                <span>{t('Esc to close')}</span>
              </>
            ) : tab === 'catalogue' ? (
              <span>{t('Models download from the Ollama registry and run locally.')}</span>
            ) : (
              <span>{t('Cloud models send your messages to that provider.')}</span>
            )}
          </div>

          <ConfirmDialog
            open={pendingDelete !== null}
            onOpenChange={(open) => { if (!open) setPendingDelete(null); }}
            title={pendingDelete ? t('Delete {1}?', { 1: pendingDelete }) : t('Delete model')}
            description={t('This removes the model files from this device. You can download it again later.')}
            confirmLabel={t('Delete Model')}
            destructive
            onConfirm={async () => {
              if (pendingDelete) await handleDelete(pendingDelete);
            }}
          />
        </DialogPrimitive.Popup>
      </DialogPrimitive.Portal>
    </DialogPrimitive.Root>
  );
}

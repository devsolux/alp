import { useLocale, useTranslation } from '@/lib/i18n';
import { localeDirection, localeTag, logicalArrowKey, type Translate } from '@/lib/locale';
import { useState, useRef, useEffect, useId } from 'react';
import { useNavigate } from 'react-router';
import { Dialog as DialogPrimitive } from '@base-ui/react/dialog';
import { Search, Cpu, X, Download, Loader2, Trash2, Check, Cloud, SlidersHorizontal } from 'lucide-react';
import { useAppStore } from '../lib/store';
import { isComposing, isMacPlatform } from '../lib/platform';
import { cn } from '../lib/utils';
import { describeModelHost } from '../lib/model-location';
import { ConfirmDialog } from './ui/confirm-dialog';
import { formatDownloadSize } from '@/lib/format';
import { withModelsActive } from '@/lib/active-models';
import { DEFAULT_OLLAMA_MODEL, QWEN_OLLAMA_MODELS, cloudModelLabel, cloudProviderOption } from '@/lib/inference-sources';
import { refreshAvailableModels, useActiveModels } from '@/hooks/useActiveModels';
import { pullModel, deleteModel, preloadModel } from '../lib/api';
import { errorText } from '@/lib/error-text';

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

type Tab = 'models' | 'catalogue';
const TABS: Tab[] = ['models', 'catalogue'];

/**
 * The model picker. It offers the models turned on in Settings → Models and
 * downloads Ollama models; which providers and models are available is set
 * in Settings, so keys and catalogs live there and nowhere else.
 */
export function CommandPalette() {
  const t = useTranslation();
  const locale = useLocale();
  const direction = localeDirection(locale);
  const navigate = useNavigate();
  const [query, setQuery] = useState('');
  const [selectedIdx, setSelectedIdx] = useState(0);
  const [tab, setTab] = useState<Tab>('models');
  const [pulling, setPulling] = useState<string | null>(null);
  const [pullError, setPullError] = useState<string | null>(null);
  const [pullSuccess, setPullSuccess] = useState<string | null>(null);
  const [deleting, setDeleting] = useState<string | null>(null);
  const [customModel, setCustomModel] = useState('');
  const [pendingDelete, setPendingDelete] = useState<string | null>(null);
  const inputRef = useRef<HTMLInputElement>(null);
  const listRef = useRef<HTMLUListElement>(null);
  const baseId = useId();

  const available = useAppStore((s) => s.models);
  const activeModels = useActiveModels();
  const selectedModel = useAppStore((s) => s.selectedModel);
  const setSelectedModel = useAppStore((s) => s.setSelectedModel);
  const setCommandPaletteOpen = useAppStore((s) => s.setCommandPaletteOpen);

  const availableIds = new Set(available.map((m) => m.id));
  const needle = query.trim().toLocaleLowerCase(localeTag(locale));
  const shownModels = needle
    ? activeModels.filter((m) => m.id.toLocaleLowerCase(localeTag(locale)).includes(needle))
    : activeModels;
  const shownCatalogue = CATALOGUE_MODELS.filter((m) =>
    !availableIds.has(m.id) &&
    (!needle || m.id.toLocaleLowerCase(localeTag(locale)).includes(needle) || m.desc(t).toLocaleLowerCase(localeTag(locale)).includes(needle)),
  );

  useEffect(() => {
    setSelectedIdx(0);
  }, [query, tab]);

  useEffect(() => {
    if (!pullSuccess) return;
    const timer = setTimeout(() => setPullSuccess(null), 3000);
    return () => clearTimeout(timer);
  }, [pullSuccess]);

  const close = () => setCommandPaletteOpen(false);

  const openModelSettings = () => {
    close();
    navigate('/settings#settings-models');
  };

  const handleSelect = async (modelId: string) => {
    const previousModel = selectedModel;
    setSelectedModel(modelId);
    close();
    if (modelId === previousModel) return;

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
      addLogEntry({ timestamp: Date.now(), level: 'error', category: 'model', message: t('Failed to load {1}: {2}', { 1: modelId, 2: errorText(e, t) }) });
    } finally {
      setModelLoading(false);
    }
  };

  const handlePull = async (modelId: string) => {
    setPulling(modelId);
    setPullError(null);
    try {
      await pullModel(modelId);
      setPullSuccess(modelId);
      const { addLogEntry, updateSettings, settings } = useAppStore.getState();
      addLogEntry({ timestamp: Date.now(), level: 'info', category: 'model', message: t('Downloaded {1}', { 1: modelId }) });
      const models = await refreshAvailableModels().catch(() => useAppStore.getState().models);
      // A model someone just downloaded is one they want to use.
      if (settings.activeModels !== null) {
        updateSettings({ activeModels: withModelsActive(models, settings.activeModels, [modelId], true) });
      }
      setSelectedModel(modelId);
    } catch (e: any) {
      setPullError(errorText(e, t, t('Couldn’t download {1}. Check your connection and the model name, then try again.', { 1: modelId })));
      useAppStore.getState().addLogEntry({
        timestamp: Date.now(), level: 'error', category: 'model',
        message: t('Download failed for {1}: {2}', { 1: modelId, 2: errorText(e, t) }),
      });
    } finally {
      setPulling(null);
    }
  };

  const handleCustomPull = async () => {
    const name = customModel.trim();
    if (!name) return;
    await handlePull(name);
    setCustomModel('');
  };

  const handleDelete = async (modelId: string) => {
    setDeleting(modelId);
    try {
      await deleteModel(modelId);
      useAppStore.getState().addLogEntry({
        timestamp: Date.now(), level: 'info', category: 'model',
        message: t('Deleted {1}', { 1: modelId }),
      });
      // The store moves the chat to another active model.
      await refreshAvailableModels().catch(() => {});
    } catch (e: any) {
      setPullError(e?.message
        ? t('Couldn’t delete {1}. {2}', { 1: modelId, 2: errorText(e, t) })
        : t('Couldn’t delete {1}. Check that Ollama is running, then try again.', { 1: modelId }));
    } finally {
      setDeleting(null);
    }
  };

  const TAB_LABELS: Record<Tab, string> = {
    models: t('Models ({1})', { 1: activeModels.length }),
    catalogue: t('Download'),
  };
  const returnKey = isMacPlatform() ? 'Return' : 'Enter';

  const handleKeyDown = (e: React.KeyboardEvent) => {
    // Arrows and Enter choose a candidate of the input method.
    if (isComposing(e.nativeEvent)) return;
    const count = tab === 'models' ? shownModels.length : 0;
    if (e.key === 'ArrowDown') {
      e.preventDefault();
      setSelectedIdx((i) => Math.min(i + 1, count - 1));
    } else if (e.key === 'ArrowUp') {
      e.preventDefault();
      setSelectedIdx((i) => Math.max(i - 1, 0));
    } else if (e.key === 'Enter' && tab === 'models' && count > 0) {
      e.preventDefault();
      void handleSelect(shownModels[selectedIdx].id);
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

  const emptyModels = available.length === 0
    ? t('No models yet. Open Download to get one, or add a cloud provider in Settings.')
    : activeModels.length === 0
      ? t('No models are turned on. Choose the models to use in Settings.')
      : t('No models match your search.');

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
              aria-label={tab === 'catalogue' ? t('Search models to download') : t('Search models')}
              placeholder={tab === 'catalogue' ? t('Search models to download') : t('Search models')}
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
          </div>

          {/* Results */}
          <div
            id={`${baseId}-panel`}
            role="tabpanel"
            aria-labelledby={`${baseId}-tab-${tab}`}
            className="min-h-0 flex-1 overflow-y-auto py-1.5"
          >
            {tab === 'models' ? (
              shownModels.length === 0 ? (
                <div className="flex flex-col items-center gap-3 px-4 py-8 text-center">
                  <p className="text-sm text-fg-3">{emptyModels}</p>
                  {activeModels.length === 0 && (
                    <button
                      type="button"
                      onClick={openModelSettings}
                      className="inline-flex h-8 items-center gap-1.5 rounded-full bg-tint px-3.5 text-xs font-medium text-on-tint transition-colors hover:bg-tint-hover"
                    >
                      <SlidersHorizontal size={12} aria-hidden="true" />
                      {t('Open Settings')}
                    </button>
                  )}
                </div>
              ) : (
                <ul ref={listRef} aria-label={t('Active models')} className="px-1.5">
                  {shownModels.map((model, idx) => {
                    const inUse = model.id === selectedModel;
                    const isSelected = idx === selectedIdx;
                    const isDeleting = deleting === model.id;
                    const host = describeModelHost(model.location);
                    const isCloud = host.location === 'cloud';
                    const provider = cloudProviderOption(model.provider)?.name;
                    // Only models on ALP's own local engines can be deleted here;
                    // a self-hosted NIM is local but isn't managed by ALP.
                    const canDelete = model.owned_by === 'alp' && !isCloud && model.engine === 'ollama';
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
                          onClick={() => void handleSelect(model.id)}
                          aria-current={inUse ? 'true' : undefined}
                          className="flex min-w-0 flex-1 items-center gap-3 rounded-lg px-2.5 py-2 text-start"
                        >
                          {isCloud ? (
                            <Cloud size={16} aria-hidden="true" className={inUse ? 'text-tint' : 'text-fg-3'} />
                          ) : (
                            <Cpu size={16} aria-hidden="true" className={inUse ? 'text-tint' : 'text-fg-3'} />
                          )}
                          <span dir="ltr" className={cn('min-w-0 flex-1 truncate text-start text-sm', inUse ? 'font-medium text-fg' : 'text-fg')}>
                            {model.provider ? cloudModelLabel(model.id) : model.id}
                          </span>
                          <span className="shrink-0 text-footnote text-fg-3">{provider ?? t(host.label)}</span>
                          {inUse && (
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
            ) : (
              <>
                <ul aria-label={t('Models to download')} className="px-1.5">
                  {shownCatalogue.map((model) => {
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
                          onClick={() => void handlePull(model.id)}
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
                      onKeyDown={(e) => { if (e.key === 'Enter' && !isComposing(e.nativeEvent)) { e.preventDefault(); void handleCustomPull(); } }}
                      placeholder={t('e.g. {1}', { 1: 'codellama:7b' })}
                      className="h-8 min-w-0 flex-1 rounded-md border border-line-strong bg-field px-2.5 text-sm text-fg outline-none placeholder:text-fg-3 focus-visible:border-tint focus-visible:ring-2 focus-visible:ring-ring/30"
                    />
                    <button
                      type="button"
                      onClick={() => void handleCustomPull()} disabled={!customModel.trim() || !!pulling}
                      className="inline-flex h-8 items-center gap-1.5 rounded-full bg-tint px-3.5 text-xs font-medium text-on-tint transition-colors hover:bg-tint-hover disabled:cursor-not-allowed disabled:opacity-50"
                    >
                      <Download size={12} aria-hidden="true" />
                      {t('Download')}
                    </button>
                  </div>
                </div>
              </>
            )}
          </div>

          {/* Footer */}
          <div className="flex items-center gap-4 border-t border-line px-4 py-2 text-footnote text-fg-3">
            {tab === 'models' ? (
              <>
                <span>{t('↑↓ to move')}</span>
                <span>{t('{1} to choose', { 1: t(returnKey) })}</span>
                <span>{t('Esc to close')}</span>
                <button
                  type="button"
                  onClick={openModelSettings}
                  className="ms-auto inline-flex items-center gap-1 rounded text-tint hover:text-tint-hover"
                >
                  <SlidersHorizontal size={12} aria-hidden="true" />
                  {t('Manage Models…')}
                </button>
              </>
            ) : (
              <span>{t('Models download from the Ollama registry and run locally.')}</span>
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

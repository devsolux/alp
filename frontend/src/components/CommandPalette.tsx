import { useState, useRef, useEffect, useCallback, useId } from 'react';
import { Dialog as DialogPrimitive } from '@base-ui/react/dialog';
import { Search, Cpu, X, Download, Loader2, Trash2, Check, Cloud, Key, Eye, EyeOff } from 'lucide-react';
import { useAppStore } from '../lib/store';
import { isMacPlatform } from '../lib/platform';
import { cn } from '../lib/utils';
import { describeModelHost } from '../lib/model-location';
import { ConfirmDialog } from './ui/confirm-dialog';
import {
  pullModel,
  deleteModel,
  fetchModels,
  preloadModel,
  isTauri,
  getCloudKeyStatus,
  saveCloudKey,
} from '../lib/api';

/** Popular models that users can download from the catalogue. */
const CATALOGUE_MODELS = [
  { id: 'qwen3.5:0.8b', size: '~1 GB', desc: 'Qwen 3.5 0.8B — fast, lightweight' },
  { id: 'qwen3.5:2b', size: '~2.7 GB', desc: 'Qwen 3.5 2B' },
  { id: 'qwen3.5:4b', size: '~3.4 GB', desc: 'Qwen 3.5 4B — recommended default' },
  { id: 'qwen3.5:9b', size: '~6.6 GB', desc: 'Qwen 3.5 9B' },
  { id: 'qwen3.5:27b', size: '~17 GB', desc: 'Qwen 3.5 27B' },
  { id: 'qwen3.5:35b', size: '~24 GB', desc: 'Qwen 3.5 35B' },
  { id: 'qwen3.5:122b', size: '~81 GB', desc: 'Qwen 3.5 122B — largest' },
  { id: 'llama3.3:latest', size: '~4.9 GB', desc: 'Llama 3.3 8B' },
  { id: 'mistral:latest', size: '~4.1 GB', desc: 'Mistral 7B' },
  { id: 'gemma3:latest', size: '~3.3 GB', desc: 'Gemma 3 4B' },
  { id: 'deepseek-r1:7b', size: '~4.7 GB', desc: 'DeepSeek R1 7B' },
  { id: 'phi4:latest', size: '~9.1 GB', desc: 'Phi-4 14B' },
];

/** Cloud provider definitions */
interface CloudProvider {
  name: string;
  envKey: string;
  models: Array<{ id: string; desc: string }>;
}

const CLOUD_PROVIDERS: CloudProvider[] = [
  {
    name: 'OpenAI',
    envKey: 'OPENAI_API_KEY',
    models: [
      { id: 'gpt-4o', desc: 'GPT-4o — fast, multimodal' },
      { id: 'gpt-4o-mini', desc: 'GPT-4o Mini — cheap, fast' },
      { id: 'o3-mini', desc: 'o3-mini — reasoning' },
    ],
  },
  {
    name: 'Anthropic',
    envKey: 'ANTHROPIC_API_KEY',
    models: [
      { id: 'claude-sonnet-4-6', desc: 'Claude Sonnet 4.6 — balanced' },
      { id: 'claude-opus-4-6', desc: 'Claude Opus 4.6 — most capable' },
      { id: 'claude-haiku-4-5', desc: 'Claude Haiku 4.5 — fastest' },
    ],
  },
  {
    name: 'Google',
    envKey: 'GEMINI_API_KEY',
    models: [
      { id: 'gemini-3.8-flash', desc: 'Gemini 3.8 Flash — fast' },
      { id: 'gemini-3.1-pro-preview', desc: 'Gemini 3.1 Pro Preview — reasoning' },
      { id: 'gemini-3.1-flash-lite', desc: 'Gemini 3.1 Flash Lite — lightweight' },
    ],
  },
  {
    name: 'OpenRouter',
    envKey: 'OPENROUTER_API_KEY',
    models: [
      { id: 'openrouter/auto', desc: 'Auto — best model for the task' },
      { id: 'openrouter/anthropic/claude-sonnet-4.5', desc: 'Claude Sonnet 4.5 via OpenRouter' },
      { id: 'openrouter/deepseek/deepseek-r1-0528', desc: 'DeepSeek R1 via OpenRouter' },
    ],
  },
  {
    name: 'Atlas Cloud',
    envKey: 'ATLASCLOUD_API_KEY',
    models: [
      { id: 'atlascloud/openai/gpt-4.1-mini', desc: 'GPT-4.1 Mini via Atlas Cloud' },
      { id: 'atlascloud/deepseek-ai/deepseek-v3.2', desc: 'DeepSeek V3.2 via Atlas Cloud' },
      { id: 'atlascloud/Qwen/Qwen3-235B-A22B-Instruct-2507', desc: 'Qwen3 235B via Atlas Cloud' },
    ],
  },
];

type Tab = 'installed' | 'catalogue' | 'cloud';

export function CommandPalette() {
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
      setCloudKeyError(e?.message || 'Failed to read cloud key status');
    }
  }, [desktopKeyStorage]);

  const filtered = tab === 'installed'
    ? (query
        ? models.filter((m) => m.id.toLowerCase().includes(query.toLowerCase()))
        : models)
    : tab === 'catalogue'
    ? CATALOGUE_MODELS.filter((m) =>
        !installedIds.has(m.id) &&
        (!query || m.id.toLowerCase().includes(query.toLowerCase()) || m.desc.toLowerCase().includes(query.toLowerCase()))
      )
    : []; // cloud tab doesn't use filtered

  useEffect(() => {
    void refreshCloudKeyStatus();
  }, [refreshCloudKeyStatus]);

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
      addLogEntry({ timestamp: Date.now(), level: 'info', category: 'model', message: `Switching to ${modelId}...` });
      try {
        const status = await preloadModel(modelId);
        addLogEntry({
          timestamp: Date.now(),
          level: 'info',
          category: 'model',
          message: status === 'loaded' ? `${modelId} loaded` : `Switched to ${modelId}`,
        });
      } catch (e: any) {
        addLogEntry({ timestamp: Date.now(), level: 'error', category: 'model', message: `Failed to load ${modelId}: ${e.message}` });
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
        message: `Downloaded ${modelId}`,
      });
      await refreshModels();
      setSelectedModel(modelId);
    } catch (e: any) {
      setPullError(e.message || `Couldn’t download ${modelId}. Check your connection and the model name, then try again.`);
      useAppStore.getState().addLogEntry({
        timestamp: Date.now(), level: 'error', category: 'model',
        message: `Download failed for ${modelId}: ${e.message}`,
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
        message: `Deleted ${modelId}`,
      });
      await refreshModels();
      if (selectedModel === modelId) {
        const remaining = models.filter((m) => m.id !== modelId);
        if (remaining.length > 0) setSelectedModel(remaining[0].id);
      }
    } catch (e: any) {
      setPullError(`Couldn’t delete ${modelId}. ${e?.message || 'Check that Ollama is running, then try again.'}`);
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

  const handleSaveKey = async (provider: CloudProvider, value: string) => {
    const keyValue = value.trim();
    setSavingKey(provider.envKey);
    setCloudKeyError(null);

    try {
      await saveCloudKey(provider.envKey, keyValue);
      setApiKeys((prev) => ({ ...prev, [provider.envKey]: '' }));
      await refreshCloudKeyStatus();
      useAppStore.getState().addLogEntry({
        timestamp: Date.now(), level: 'info', category: 'model',
        message: `${provider.name} API key ${keyValue ? 'saved' : 'removed'}. Refreshing model list...`,
      });
      await refreshModels();
    } catch (e: any) {
      setCloudKeyError(e?.message || `Failed to save ${provider.name} API key`);
    } finally {
      setSavingKey(null);
    }
  };

  const handleKeyBlur = (provider: CloudProvider) => {
    const draft = apiKeys[provider.envKey] || '';
    if (draft.trim()) void handleSaveKey(provider, draft);
  };

  const TABS: Tab[] = ['installed', 'catalogue', 'cloud'];
  const TAB_LABELS: Record<Tab, string> = {
    installed: `Installed (${models.length})`,
    catalogue: 'Download',
    cloud: 'Cloud',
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
    if (e.key === 'ArrowRight') next = TABS[(i + 1) % TABS.length];
    else if (e.key === 'ArrowLeft') next = TABS[(i - 1 + TABS.length) % TABS.length];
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
          <DialogPrimitive.Title className="sr-only">Choose a Model</DialogPrimitive.Title>

          {/* Search */}
          <div className="flex items-center gap-3 border-b border-line px-4 py-3">
            <Search size={18} className="shrink-0 text-fg-3" aria-hidden="true" />
            <input
              ref={inputRef}
              type="search"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              onKeyDown={handleKeyDown}
              aria-label={tab === 'catalogue' ? 'Search models to download' : 'Search installed models'}
              placeholder={tab === 'catalogue' ? 'Search models to download' : tab === 'cloud' ? 'Search is for local models' : 'Search models'}
              disabled={tab === 'cloud'}
              className="min-w-0 flex-1 bg-transparent text-[0.9375rem] text-fg outline-none placeholder:text-fg-3 disabled:cursor-default [&::-webkit-search-cancel-button]:hidden"
            />
            <DialogPrimitive.Close
              aria-label="Close"
              className="inline-flex size-7 shrink-0 items-center justify-center rounded-md text-fg-3 transition-colors hover:bg-fill-1 hover:text-fg"
            >
              <X size={16} aria-hidden="true" />
            </DialogPrimitive.Close>
          </div>

          {/* Tabs */}
          <div role="tablist" aria-label="Model sources" className="flex gap-1 border-b border-line px-3 pt-1.5" onKeyDown={handleTabKeyDown}>
            {TABS.map((t) => (
              <button
                key={t}
                id={`${baseId}-tab-${t}`}
                type="button"
                role="tab"
                aria-selected={tab === t}
                aria-controls={`${baseId}-panel`}
                tabIndex={tab === t ? 0 : -1}
                onClick={() => setTab(t)}
                className={cn(
                  '-mb-px border-b-2 px-3 pt-1 pb-2 text-callout font-medium transition-colors',
                  tab === t ? 'border-tint text-fg' : 'border-transparent text-fg-3 hover:text-fg-2',
                )}
              >
                {TAB_LABELS[t]}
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
                <Check size={12} aria-hidden="true" /> Downloaded {pullSuccess}.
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
                    ? 'No models yet. Open Download to get one.'
                    : 'No models match your search.'}
                </p>
              ) : (
                <ul ref={listRef} aria-label="Installed models" className="px-1.5">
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
                          'group flex items-center gap-1 rounded-lg pr-1.5 transition-colors',
                          isSelected ? 'bg-fill-1' : 'hover:bg-fill-1',
                        )}
                        onMouseMove={() => idx !== selectedIdx && setSelectedIdx(idx)}
                      >
                        <button
                          type="button"
                          onClick={() => handleSelect(model.id)}
                          aria-current={isActive ? 'true' : undefined}
                          className="flex min-w-0 flex-1 items-center gap-3 rounded-lg px-2.5 py-2 text-left"
                        >
                          {isCloud ? (
                            <Cloud size={16} aria-hidden="true" className={isActive ? 'text-tint' : 'text-fg-3'} />
                          ) : (
                            <Cpu size={16} aria-hidden="true" className={isActive ? 'text-tint' : 'text-fg-3'} />
                          )}
                          <span className={cn('min-w-0 flex-1 truncate text-sm', isActive ? 'font-medium text-fg' : 'text-fg')}>
                            {model.id}
                          </span>
                          <span className="shrink-0 text-footnote text-fg-3">{host.label}</span>
                          {isActive && (
                            <span className={cn(pill, 'bg-tint-soft text-tint')}>In Use</span>
                          )}
                        </button>
                        {canDelete && (
                          <button
                            type="button"
                            onClick={() => setPendingDelete(model.id)}
                            disabled={isDeleting}
                            aria-label={`Delete ${model.id}`}
                            title="Delete model"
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
                <ul aria-label="Models to download" className="px-1.5">
                  {(filtered as typeof CATALOGUE_MODELS).map((model) => {
                    const isPulling = pulling === model.id;
                    const justInstalled = pullSuccess === model.id;
                    return (
                      <li key={model.id} className="flex items-center gap-3 rounded-lg px-2.5 py-2">
                        <Download size={16} className="shrink-0 text-fg-3" aria-hidden="true" />
                        <div className="min-w-0 flex-1">
                          <div className="truncate text-sm text-fg">{model.id}</div>
                          <div className="truncate text-footnote text-fg-3">{model.desc} · {model.size}</div>
                        </div>
                        <button
                          type="button"
                          onClick={() => handlePull(model.id)}
                          disabled={!!pulling || justInstalled}
                          aria-label={justInstalled ? `${model.id} installed` : `Download ${model.id}`}
                          className={cn(
                            'inline-flex h-7 shrink-0 items-center gap-1.5 rounded-md px-3 text-xs font-medium transition-colors disabled:cursor-not-allowed',
                            justInstalled
                              ? 'bg-tint-soft text-tint'
                              : 'bg-tint text-on-tint hover:bg-tint-hover disabled:opacity-50',
                          )}
                        >
                          {isPulling ? <><Loader2 size={12} className="animate-spin" aria-hidden="true" /> Downloading…</> :
                           justInstalled ? <><Check size={12} aria-hidden="true" /> Installed</> :
                           <><Download size={12} aria-hidden="true" /> Download</>}
                        </button>
                      </li>
                    );
                  })}
                </ul>
                <div className="mx-4 mt-2 border-t border-line pt-3 pb-1">
                  <label htmlFor={`${baseId}-custom`} className="mb-2 block text-footnote text-fg-2">
                    Or enter any Ollama model name
                  </label>
                  <div className="flex gap-2">
                    <input
                      id={`${baseId}-custom`}
                      type="text" value={customModel}
                      onChange={(e) => setCustomModel(e.target.value)}
                      onKeyDown={(e) => { if (e.key === 'Enter') { e.preventDefault(); handleCustomPull(); } }}
                      placeholder="e.g. codellama:7b"
                      className="h-8 min-w-0 flex-1 rounded-md border border-line-strong bg-field px-2.5 text-sm text-fg outline-none placeholder:text-fg-3 focus-visible:border-tint focus-visible:ring-2 focus-visible:ring-ring/30"
                    />
                    <button
                      type="button"
                      onClick={handleCustomPull} disabled={!customModel.trim() || !!pulling}
                      className="inline-flex h-8 items-center gap-1.5 rounded-md bg-tint px-3 text-xs font-medium text-on-tint transition-colors hover:bg-tint-hover disabled:cursor-not-allowed disabled:opacity-50"
                    >
                      <Download size={12} aria-hidden="true" /> Download
                    </button>
                  </div>
                </div>
              </>
            ) : (
              /* ── Cloud Models tab ── */
              <div className="px-4 py-2">
                <p className="mb-3 text-xs text-fg-2">
                  {desktopKeyStorage
                    ? 'Add an API key to use that provider’s models. Keys are kept in secure desktop storage.'
                    : 'Cloud provider keys are set in the server environment. Restart the server after you change them.'}
                </p>

                {CLOUD_PROVIDERS.map((provider) => {
                  const key = apiKeys[provider.envKey] || '';
                  const hasSavedKey = !!cloudKeyStatus[provider.envKey];
                  const hasKey = hasSavedKey || !!key.trim();
                  const isVisible = showKeys[provider.envKey];
                  const isSaving = savingKey === provider.envKey;
                  const inputId = `${baseId}-key-${provider.envKey}`;

                  return (
                    <section key={provider.name} className="mb-4" aria-labelledby={`${inputId}-label`}>
                      <div className="mb-2 flex items-center gap-2">
                        <Cloud size={14} aria-hidden="true" className={hasKey ? 'text-positive' : 'text-fg-3'} />
                        <h3 id={`${inputId}-label`} className="text-xs font-semibold text-fg">{provider.name}</h3>
                        {hasKey && (
                          <span className={cn(pill, 'bg-positive/10 text-positive')}>Connected</span>
                        )}
                      </div>

                      <div className="mb-2 flex gap-1.5">
                        <div className="flex flex-1 items-center rounded-md border border-line-strong bg-field focus-within:border-tint focus-within:ring-2 focus-within:ring-ring/30">
                          <Key size={12} className="ml-2.5 shrink-0 text-fg-3" aria-hidden="true" />
                          <input
                            id={inputId}
                            type={isVisible ? 'text' : 'password'}
                            value={key}
                            onChange={(e) => setApiKeys((prev) => ({ ...prev, [provider.envKey]: e.target.value }))}
                            onBlur={() => handleKeyBlur(provider)}
                            aria-label={`${provider.name} API key`}
                            placeholder={hasSavedKey ? 'Saved in secure storage' : provider.envKey}
                            disabled={!desktopKeyStorage || isSaving}
                            autoComplete="off"
                            spellCheck={false}
                            className="min-w-0 flex-1 bg-transparent px-2 py-1.5 font-mono text-xs text-fg outline-none placeholder:text-fg-3 disabled:cursor-not-allowed"
                          />
                          <button
                            type="button"
                            onClick={() => setShowKeys((prev) => ({ ...prev, [provider.envKey]: !prev[provider.envKey] }))}
                            aria-label={isVisible ? `Hide ${provider.name} key` : `Show ${provider.name} key`}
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
                            {isSaving ? 'Saving…' : 'Remove Key'}
                          </button>
                        )}
                      </div>

                      {hasKey && (
                        <ul className="ml-5 flex flex-col gap-0.5" aria-label={`${provider.name} models`}>
                          {provider.models.map((model) => {
                            const isActive = model.id === selectedModel;
                            return (
                              <li key={model.id}>
                                <button
                                  type="button"
                                  onClick={() => handleSelect(model.id)}
                                  aria-current={isActive ? 'true' : undefined}
                                  className={cn(
                                    'flex w-full items-center gap-2 rounded-md px-2.5 py-1.5 text-left transition-colors',
                                    isActive ? 'bg-tint-soft' : 'hover:bg-fill-1',
                                  )}
                                >
                                  <Cloud size={12} aria-hidden="true" className={isActive ? 'text-tint' : 'text-fg-3'} />
                                  <span className="min-w-0 flex-1">
                                    <span className={cn('block truncate text-xs', isActive ? 'font-medium text-tint' : 'text-fg')}>
                                      {model.id}
                                    </span>
                                    <span className="block truncate text-footnote text-fg-3">{model.desc}</span>
                                  </span>
                                  {isActive && (
                                    <span className={cn(pill, 'bg-tint-soft text-tint')}>In Use</span>
                                  )}
                                </button>
                              </li>
                            );
                          })}
                        </ul>
                      )}
                    </section>
                  );
                })}
              </div>
            )}
          </div>

          {/* Footer */}
          <div className="flex items-center gap-4 border-t border-line px-4 py-2 text-footnote text-fg-3">
            {tab === 'installed' ? (
              <>
                <span>↑↓ to move</span>
                <span>{returnKey} to choose</span>
                <span>Esc to close</span>
              </>
            ) : tab === 'catalogue' ? (
              <span>Models download from the Ollama registry and run locally.</span>
            ) : (
              <span>Cloud models send your messages to that provider.</span>
            )}
          </div>

          <ConfirmDialog
            open={pendingDelete !== null}
            onOpenChange={(open) => { if (!open) setPendingDelete(null); }}
            title={`Delete ${pendingDelete ?? 'model'}?`}
            description="This removes the model files from this device. You can download it again later."
            confirmLabel="Delete Model"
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

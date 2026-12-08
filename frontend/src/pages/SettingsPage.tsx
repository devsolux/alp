import { useLocale, useTranslation } from '@/lib/i18n';
import { useState, useEffect, useCallback, useMemo, useRef, type KeyboardEvent } from 'react';
import {
  Check,
  Sun,
  Moon,
  Monitor,
  Download,
  Upload,
  Trash2,
  Brain,
  RefreshCw,
} from 'lucide-react';
import { toast } from 'sonner';
import { conversationHistoryJson, parseConversationStore, useAppStore } from '../lib/store';
import type { TextSize, ThemeMode } from '../lib/theme';
import { deviceTimeZone, listTimeZones, resolveTimeZone, utcOffsetLabel } from '../lib/timezone';
import {
  checkHealth,
  getMemoryStats,
  getInferenceSource,
  setInferenceSource,
  getCloudKeyStatus,
  getServerHosts,
  detectOllama,
  isTauri,
  relaunchDesktopApp,
  type CloudKeyStatus,
  type InferenceSource,
  type OllamaPresence,
  type MemoryStats,
  type ServerHost,
} from '../lib/api';
import { isAutoUpdateDisabled, setAutoUpdateDisabled, useDesktopUpdate } from '../lib/desktop-update';
import { cn } from '@/lib/utils';
import {
  CLOUD_PROVIDER_OPTIONS,
  LOCAL_SERVERS,
  cloudModelLabel,
  cloudProviderOption,
  localServer,
  ollamaModelChoices,
} from '@/lib/inference-sources';
import {
  modelAfterListing,
  ollamaAvailable,
  ollamaChoiceLabel,
  ollamaDownloadNote,
} from '@/components/InferenceSourceSetup';
import { ModelPicker } from '@/components/ModelPicker';
import { KeyboardShortcutList } from '@/components/KeyboardShortcutList';
import { LanguageSelect } from '@/components/LanguageSelect';
import { Button } from '@/components/ui/button';
import { ConfirmDialog } from '@/components/ui/confirm-dialog';
import { localeDirection, logicalArrowKey } from '@/lib/locale';
import {
  ApiKeyInput,
  CLOUD_KEY_STATUS_CHANGED,
  FIELD_CLASS,
  SELECT_CLASS,
  Section,
  SettingRow,
  Slider,
  StatusText,
  Switch,
} from '@/components/settings/controls';
import { ActiveModelsRow, ModelProviderSections } from '@/components/settings/ModelProviders';
import { loadCloudModelList, loadServerModelList, type ModelListState } from '@/components/settings/model-lists';
import { EmbeddingSettings } from '@/components/settings/EmbeddingSettings';
import { OperatorSettings } from '@/components/settings/OperatorSettings';
import { MemoryContextRows } from '@/components/settings/MemoryContextRows';
import { SpeechInputRows, SpokenReplySettings, useSpeechSettings } from '@/components/settings/VoiceSettings';
import { useServerSettings } from '@/hooks/useServerSettings';

/**
 * The key that moves selection in a radio group, or null for any other key.
 * Arrow keys wrap around; Home and End jump to the ends.
 */
export function nextRadioIndex(current: number, key: string, count: number): number | null {
  switch (key) {
    case 'ArrowRight':
    case 'ArrowDown':
      return (current + 1) % count;
    case 'ArrowLeft':
    case 'ArrowUp':
      return (current - 1 + count) % count;
    case 'Home':
      return 0;
    case 'End':
      return count - 1;
    default:
      return null;
  }
}

const themeOptions: { value: ThemeMode; label: string; icon: typeof Sun }[] = [
  { value: 'light', label: 'Light', icon: Sun },
  { value: 'dark', label: 'Dark', icon: Moon },
  { value: 'system', label: 'System', icon: Monitor },
];

/** A segmented control with radio-group semantics: one tab stop, arrow keys move the selection. */
function ThemePicker({
  value,
  onChange,
  labelledBy,
  describedBy,
}: {
  value: ThemeMode;
  onChange: (value: ThemeMode) => void;
  labelledBy: string;
  describedBy?: string;
}) {
  const buttons = useRef<Array<HTMLButtonElement | null>>([]);
  const direction = localeDirection(useLocale());
  const t = useTranslation();
  const selected = Math.max(0, themeOptions.findIndex((opt) => opt.value === value));

  const onKeyDown = (index: number) => (event: KeyboardEvent<HTMLButtonElement>) => {
    const next = nextRadioIndex(index, logicalArrowKey(event.key, direction), themeOptions.length);
    if (next === null) return;
    event.preventDefault();
    onChange(themeOptions[next].value);
    buttons.current[next]?.focus();
  };

  return (
    <div
      role="radiogroup"
      aria-labelledby={labelledBy}
      aria-describedby={describedBy}
      className="flex gap-0.5 rounded-lg bg-fill-2 p-0.5 dark:bg-canvas"
    >
      {themeOptions.map((opt, index) => {
        const isActive = index === selected;
        return (
          <button
            key={opt.value}
            ref={(el) => { buttons.current[index] = el; }}
            type="button"
            role="radio"
            aria-checked={opt.value === value}
            tabIndex={isActive ? 0 : -1}
            onClick={() => onChange(opt.value)}
            onKeyDown={onKeyDown(index)}
            className={cn(
              'flex cursor-pointer items-center gap-1.5 rounded-md px-3 py-1.5 text-xs font-medium transition-colors motion-reduce:transition-none',
              isActive ? 'bg-elevated text-fg shadow-sm ring-1 ring-line dark:bg-fill-2' : 'text-fg-2 hover:text-fg',
            )}
          >
            <opt.icon size={14} aria-hidden="true" />
            {t(opt.label)}
          </button>
        );
      })}
    </div>
  );
}

type MemoryStatus =
  | { kind: 'loading' }
  | { kind: 'ready'; stats: MemoryStats }
  | { kind: 'error'; message: string };

export function MemoryStatusRow({
  status,
  onRetry,
}: {
  status: MemoryStatus;
  onRetry: () => void;
}) {
  const t = useTranslation();
  const locale = useLocale();
  const stats = status.kind === 'ready' ? status.stats : null;
  // The sentence has two values, so pick the plural form here rather than with t.plural.
  const oneEntry = stats !== null && new Intl.PluralRules(locale).select(stats.entries) === 'one';
  const description = status.kind === 'error'
    ? status.message
    : status.kind === 'loading'
      ? t('Checking memory backend…')
      : stats?.backend === 'none'
        ? t('Memory is not configured')
        : t(oneEntry ? '{1} backend — {2} entry' : '{1} backend — {2} entries', { 1: status.stats.backend, 2: status.stats.entries });
  const label = status.kind === 'loading'
    ? t('Checking…')
    : stats?.backend === 'none'
      ? t('Not configured')
      : stats
        ? t.plural(stats.entries, '{1} entry', '{1} entries')
        : t('Unavailable');

  return (
    <SettingRow label={t('Memory status')} description={description}>
      <div className="flex items-center gap-2">
        <Brain
          size={14}
          aria-hidden="true"
          className={stats && stats.backend !== 'none' ? 'text-tint' : 'text-fg-3'}
        />
        <span className="text-xs whitespace-nowrap text-fg-2">{label}</span>
        {status.kind === 'error' && (
          <Button variant="outline" size="xs" onClick={onRetry}>{t('Retry')}</Button>
        )}
      </div>
    </SettingRow>
  );
}

type UpdateCheckState = 'idle' | 'checking' | 'available' | 'latest' | 'failed';

const UPDATE_CHECK_MESSAGES: Record<UpdateCheckState, string> = {
  idle: '',
  checking: 'Checking…',
  available: 'An update is available. Install it from the banner at the top of the window.',
  latest: 'ALP is up to date.',
  failed: "Couldn't check for updates. Check your internet connection and try again.",
};

/** What the last save did. `message` is the shell's own error text, shown as it is. */
type SourceStatus = { kind: 'saved' } | { kind: 'error'; message?: string } | null;

type ConversationImport = NonNullable<ReturnType<typeof parseConversationStore>>;

export function SettingsPage() {
  const t = useTranslation();
  const settings = useAppStore((s) => s.settings);
  const timeZones = useMemo(listTimeZones, []);
  const updateSettings = useAppStore((s) => s.updateSettings);
  const conversations = useAppStore((s) => s.conversations);
  const serverInfo = useAppStore((s) => s.serverInfo);
  const desktop = isTauri();
  const [healthy, setHealthy] = useState<boolean | null>(null);
  const [saved, setSaved] = useState(false);

  const [autoUpdateEnabled, setAutoUpdateEnabled] = useState(() => !isAutoUpdateDisabled());
  const [updateCheckState, setUpdateCheckState] = useState<UpdateCheckState>('idle');

  const handleAutoUpdateToggle = useCallback((enabled: boolean) => {
    setAutoUpdateEnabled(enabled);
    setAutoUpdateDisabled(!enabled);
  }, []);

  const handleCheckNow = useCallback(async () => {
    if (!isTauri()) return;
    setUpdateCheckState('checking');
    try {
      // The shared store shows what it finds in the update banner.
      const update = await useDesktopUpdate.getState().check();
      setUpdateCheckState(update ? 'available' : 'latest');
    } catch {
      setUpdateCheckState('failed');
    }
    setTimeout(() => setUpdateCheckState('idle'), 4000);
  }, []);

  const [memoryStatus, setMemoryStatus] = useState<MemoryStatus>({ kind: 'loading' });
  const memoryRequestId = useRef(0);

  const [srcKind, setSrcKind] = useState<InferenceSource['kind']>('ollama');
  const [customModel, setCustomModel] = useState('');
  const [customEngine, setCustomEngine] = useState('lmstudio');
  // A custom source uses the address and key its server type has under Local Models.
  const [serverHosts, setServerHosts] = useState<ServerHost[]>([]);
  const customServer = localServer(customEngine);
  const customHost = serverHosts.find((entry) => entry.engine === customEngine)?.host ?? customServer.defaultUrl;
  const [cloudProvider, setCloudProvider] = useState(CLOUD_PROVIDER_OPTIONS[0].id as string);
  const [cloudModel, setCloudModel] = useState(CLOUD_PROVIDER_OPTIONS[0].models[0]);
  const [srcStatus, setSrcStatus] = useState<SourceStatus>(null);
  const cloudOption = cloudProviderOption(cloudProvider) ?? CLOUD_PROVIDER_OPTIONS[0];
  const locale = useLocale();
  // null follows the model the desktop app picks for this computer's memory.
  const [ollamaModel, setOllamaModel] = useState<string | null>(null);
  const [ollamaPresence, setOllamaPresence] = useState<OllamaPresence | null | undefined>(undefined);
  const ollamaChoices = ollamaModelChoices(ollamaPresence);
  const shownOllamaModel = ollamaModel ?? ollamaPresence?.recommended_model ?? '';
  const [serverModels, setServerModels] = useState<ModelListState>({ kind: 'idle' });
  const [cloudModels, setCloudModels] = useState<ModelListState>({ kind: 'idle' });
  const [savedKeys, setSavedKeys] = useState<CloudKeyStatus>({});
  const cloudKeySaved = !!savedKeys[cloudOption.keyName];
  const cloudRequest = useRef(0);
  const serverRequest = useRef(0);

  useEffect(() => {
    if (!desktop) return;
    const refresh = () => { getCloudKeyStatus().then(setSavedKeys).catch(() => {}); };
    refresh();
    window.addEventListener(CLOUD_KEY_STATUS_CHANGED, refresh);
    return () => window.removeEventListener(CLOUD_KEY_STATUS_CHANGED, refresh);
  }, [desktop]);

  // Ollama's downloaded models, each time its source is shown.
  useEffect(() => {
    if (!desktop || srcKind !== 'ollama') return;
    let current = true;
    detectOllama().then((presence) => { if (current) setOllamaPresence(presence); }).catch(() => {});
    return () => { current = false; };
  }, [desktop, srcKind]);

  // The provider's own list once its key is saved, again when the key changes.
  useEffect(() => {
    const request = ++cloudRequest.current;
    if (!desktop || srcKind !== 'cloud' || !cloudKeySaved) {
      setCloudModels({ kind: 'idle' });
      return;
    }
    setCloudModels({ kind: 'loading' });
    void loadCloudModelList(t, cloudOption).then((state) => {
      if (request !== cloudRequest.current) return;
      setCloudModels(state);
      // A provider default the provider no longer lists gives way to its first model.
      if (state.kind === 'ready' && state.live) {
        setCloudModel((current) => current === cloudOption.models[0] ? modelAfterListing(current, state.models) : current);
      }
    });
  }, [desktop, srcKind, cloudOption, cloudKeySaved, savedKeys, t]);

  // Read the addresses each time the custom source is shown: Local Models may have changed one.
  useEffect(() => {
    if (!desktop || srcKind !== 'custom') return;
    let current = true;
    getServerHosts().then((hosts) => { if (current) setServerHosts(hosts); }).catch(() => {});
    return () => { current = false; };
  }, [desktop, srcKind]);

  const loadServerModels = useCallback(async () => {
    const request = ++serverRequest.current;
    setServerModels({ kind: 'loading' });
    const state = await loadServerModelList(t, customServer, customHost, '');
    if (request !== serverRequest.current) return;
    setServerModels(state);
    if (state.kind === 'ready') setCustomModel((current) => current.trim() ? current : state.models[0]);
  }, [t, customServer, customHost]);

  useEffect(() => {
    getInferenceSource().then((s) => {
      setSrcKind(s.kind);
      if (s.kind === 'ollama' && s.model) setOllamaModel(s.model);
      if (s.kind === 'custom') {
        if (s.model) setCustomModel(s.model);
        if (s.engine) setCustomEngine(s.engine);
      }
      if (s.kind === 'cloud' && cloudProviderOption(s.provider)) {
        setCloudProvider(s.provider!);
        if (s.model) setCloudModel(s.model);
      }
    }).catch(() => {});
  }, []);

  const saveSource = useCallback(async () => {
    try {
      if (srcKind === 'custom') {
        // No key: the server keeps the one saved for this server type under Local Models.
        await setInferenceSource({ kind: 'custom', host: customHost, model: customModel, engine: customEngine });
      } else if (srcKind === 'cloud') {
        await setInferenceSource({ kind: 'cloud', provider: cloudProvider, model: cloudModel.trim() });
      } else {
        // No model saved means the desktop app picks one for this computer.
        await setInferenceSource({ kind: 'ollama', model: ollamaModel?.trim() || undefined });
      }
      setSrcStatus({ kind: 'saved' });
    } catch (e: any) {
      setSrcStatus({ kind: 'error', message: e?.message || undefined });
    }
  }, [srcKind, customHost, customModel, customEngine, cloudProvider, cloudModel, ollamaModel]);

  const refreshMemoryStatus = useCallback(async () => {
    const requestId = ++memoryRequestId.current;
    setMemoryStatus({ kind: 'loading' });
    try {
      const stats = await getMemoryStats();
      if (requestId === memoryRequestId.current) setMemoryStatus({ kind: 'ready', stats });
    } catch (error) {
      if (requestId === memoryRequestId.current) {
        setMemoryStatus({ kind: 'error', message: error instanceof Error ? error.message : String(error) });
      }
    }
  }, []);

  useEffect(() => {
    void refreshMemoryStatus();
    const onFocus = () => { void refreshMemoryStatus(); };
    window.addEventListener('focus', onFocus);
    return () => {
      window.removeEventListener('focus', onFocus);
      ++memoryRequestId.current;
    };
  }, [refreshMemoryStatus, settings.apiUrl]);

  // A link such as /settings#settings-models opens at that section.
  useEffect(() => {
    const id = decodeURIComponent(window.location.hash.slice(1));
    if (id) document.getElementById(id)?.scrollIntoView({ block: 'start' });
  }, []);

  useEffect(() => {
    checkHealth().then(setHealthy);
  }, []);

  const showSaved = () => {
    setSaved(true);
    setTimeout(() => setSaved(false), 1500);
  };

  // The settings the server keeps in config.toml: embeddings, memory and voice.
  const server = useServerSettings(settings.apiUrl, {
    onSaved: showSaved,
    onError: (message) => toast.error(t('Couldn’t save the setting: {1}', { 1: message })),
  });
  const serverValues = server.load.kind === 'ready' ? server.load.values : null;
  const speech = useSpeechSettings(settings.apiUrl);
  // The voice rows need both the speech engines and the saved settings.
  const speechLoad = server.load.kind === 'error' ? server.load : speech.load;
  const embeddingRestart = server.restartRequired.includes('tools.storage.embedding_model');

  const handleExport = () => {
    const blob = new Blob([conversationHistoryJson()], { type: 'application/json' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `alp-export-${new Date().toISOString().slice(0, 10)}.json`;
    a.click();
    URL.revokeObjectURL(url);
  };

  // An import replaces the stored history, so confirm first when there is
  // history to lose.
  const [pendingImport, setPendingImport] = useState<ConversationImport | null>(null);

  const applyImport = (data: ConversationImport) => {
    try {
      localStorage.setItem('alp-conversations', JSON.stringify(data));
    } catch {
      toast.error(t('Couldn’t import the conversations: browser storage is full. Delete some conversations, then try again.'));
      return;
    }
    useAppStore.getState().loadConversations();
    showSaved();
  };

  const handleImport = () => {
    const input = document.createElement('input');
    input.type = 'file';
    input.accept = '.json';
    input.onchange = (e) => {
      const file = (e.target as HTMLInputElement).files?.[0];
      if (!file) return;
      const reader = new FileReader();
      reader.onload = (ev) => {
        // Validate before replacing the history: a malformed file must not
        // become the stored history the app reads at every start.
        let data: ReturnType<typeof parseConversationStore> = null;
        try {
          data = parseConversationStore(JSON.parse(String(ev.target?.result ?? '')));
        } catch {
          data = null;
        }
        if (!data) {
          toast.error(t('This file is not an ALP conversation export. Choose a file you exported from Settings.'));
          return;
        }
        if (useAppStore.getState().conversations.length > 0) {
          setPendingImport(data);
        } else {
          applyImport(data);
        }
      };
      reader.readAsText(file);
    };
    input.click();
  };

  const [confirmClear, setConfirmClear] = useState(false);
  const conversationCount = (count: number) =>
    t.plural(count, '{1} conversation', '{1} conversations');
  const handleClear = () => {
    localStorage.removeItem('alp-conversations');
    useAppStore.getState().loadConversations();
    showSaved();
  };

  return (
    <div className="flex-1 overflow-y-auto px-6 py-10">
      <div className="mx-auto max-w-2xl">
        <header className="mb-8">
          <div className="flex items-center justify-between gap-3">
            <h1 className="text-lg font-semibold text-fg">{t('Settings')}</h1>
            {/* Always mounted, so screen readers announce each "Saved". */}
            <span role="status" className="flex min-h-6 items-center">
              {saved && (
                <span className="flex items-center gap-1 rounded-full bg-fill-1 px-2 py-1 text-xs text-fg-2">
                  <Check size={12} aria-hidden="true" className="text-positive" />
                  {t('Saved')}
                </span>
              )}
            </span>
          </div>
          <p className="mt-2 max-w-2xl text-sm text-fg-2">
            {t('Appearance, models, tools, memory, voice, keyboard shortcuts and your data. Changes save as you make them.')}
          </p>
        </header>

        <div className="flex flex-col gap-8">
          <Section id="settings-appearance" title={t('Appearance')}>
            <SettingRow
              label={t('App language')}
              description={t('Use your device language or choose a language for the ALP interface.')}
              controlId="settings-language"
            >
              <LanguageSelect
                id="settings-language"
                aria-describedby="settings-language-description"
                className={`${SELECT_CLASS} max-w-[min(14rem,50vw)]`}
                onSaved={showSaved}
              />
            </SettingRow>
            <SettingRow label={t('Theme')} description={t('Choose how ALP looks. System matches your device’s appearance.')} controlId="settings-theme" group>
              <ThemePicker
                value={settings.theme}
                onChange={(theme) => { updateSettings({ theme }); showSaved(); }}
                labelledBy="settings-theme-label"
                describedBy="settings-theme-description"
              />
            </SettingRow>
            <SettingRow
              label={t('Text size')}
              description={t('Scales text throughout ALP. Browser zoom still applies.')}
              controlId="settings-text-size"
            >
              <select
                id="settings-text-size"
                aria-describedby="settings-text-size-description"
                value={settings.fontSize}
                onChange={(e) => { updateSettings({ fontSize: e.target.value as TextSize }); showSaved(); }}
                className={SELECT_CLASS}
              >
                <option value="small">{t('Small')}</option>
                <option value="default">{t('Default')}</option>
                <option value="large">{t('Large')}</option>
              </select>
            </SettingRow>
            <SettingRow
              label={t('Time zone')}
              description={t('Dates and times in answers use this zone. Now: {1} ({2})', { 1: resolveTimeZone(settings.timeZone), 2: utcOffsetLabel(resolveTimeZone(settings.timeZone)) })}
              controlId="settings-time-zone"
            >
              <select
                id="settings-time-zone"
                aria-describedby="settings-time-zone-description"
                value={settings.timeZone}
                onChange={(e) => { updateSettings({ timeZone: e.target.value }); showSaved(); }}
                className={`${SELECT_CLASS} max-w-[14rem]`}
              >
                <option value="">{t('Automatic ({1})', { 1: deviceTimeZone() })}</option>
                {timeZones.map((zone) => (
                  <option key={zone} value={zone}>{zone}</option>
                ))}
              </select>
            </SettingRow>
          </Section>

          <Section id="settings-connection" title={t('Connection')}>
            <SettingRow label={t('Server status')} description={serverInfo ? `${serverInfo.engine} / ${serverInfo.model}` : t('Not connected')}>
              <StatusText tone={healthy === true ? 'positive' : healthy === false ? 'danger' : 'neutral'}>
                {healthy === true ? t('Connected') : healthy === false ? t('Disconnected') : t('Checking…')}
              </StatusText>
            </SettingRow>
            <SettingRow
              label={t('API URL')}
              description={t('Change this only if the ALP server runs on another port or host.')}
              controlId="settings-api-url"
            >
              <input
                id="settings-api-url"
                aria-describedby="settings-api-url-description"
                type="text"
                inputMode="url"
                autoCapitalize="off"
                spellCheck={false}
                value={settings.apiUrl}
                onChange={(e) => { updateSettings({ apiUrl: e.target.value }); showSaved(); }}
                placeholder="http://localhost:8000"
                className={`w-56 ${FIELD_CLASS}`}
              />
            </SettingRow>
            <SettingRow
              label={t('API key')}
              description={t('Needed only if the server was started with an API key.')}
              controlId="settings-api-key"
            >
              <input
                id="settings-api-key"
                aria-describedby="settings-api-key-description"
                type="password"
                value={settings.apiKey}
                onChange={(e) => { updateSettings({ apiKey: e.target.value }); showSaved(); }}
                placeholder="ALP_API_KEY"
                autoComplete="off"
                spellCheck={false}
                className={`w-56 ${FIELD_CLASS}`}
              />
            </SettingRow>
          </Section>

          <Section
            id="settings-operator"
            title={t('Operator')}
            description={t('The operator approves the actions that chat and agents ask to take. The API key alone can’t approve them.')}
          >
            <OperatorSettings apiUrl={settings.apiUrl} />
          </Section>

          <Section
            id="settings-models"
            title={t('Models')}
            description={t('ALP uses every source below at the same time. Chat, agents and the model picker offer only the models that are on.')}
          >
            <ActiveModelsRow />
            {desktop && (
              <>
                <SettingRow
                  label={t('Startup source')}
                  description={t('The source and model ALP starts with. Applies after you restart ALP.')}
                  controlId="settings-source"
                >
                  <select
                    id="settings-source"
                    aria-describedby="settings-source-description"
                    value={srcKind}
                    onChange={(e) => { setSrcKind(e.target.value as InferenceSource['kind']); setSrcStatus(null); }}
                    className={`w-56 ${SELECT_CLASS}`}
                  >
                    <option value="ollama">{t('Bundled Ollama (default)')}</option>
                    <option value="custom">{t('Custom OpenAI-compatible server')}</option>
                    <option value="cloud">{t('Cloud provider')}</option>
                  </select>
                </SettingRow>
                {srcKind === 'ollama' && ollamaAvailable(ollamaPresence) && (
                  <SettingRow
                    label={t('Model')}
                    description={ollamaDownloadNote(t, locale, shownOllamaModel, ollamaChoices)}
                    controlId="settings-source-ollama-model"
                  >
                    <div className="flex w-56 flex-col gap-1.5">
                      <ModelPicker
                        id="settings-source-ollama-model"
                        label={t('Model')}
                        options={ollamaChoices.map((choice) => ({ id: choice.id, label: ollamaChoiceLabel(t, locale, choice) }))}
                        value={shownOllamaModel}
                        onChange={(next) => { setOllamaModel(next); setSrcStatus(null); }}
                        placeholder="qwen3.5:9b"
                        describedBy="settings-source-ollama-model-description"
                        selectClassName={SELECT_CLASS}
                        inputClassName={FIELD_CLASS}
                      />
                    </div>
                  </SettingRow>
                )}
                {srcKind === 'cloud' && (
                  <>
                    <SettingRow
                      label={t('Provider')}
                      description={t('Add its API key under Cloud Providers below.')}
                      controlId="settings-source-provider"
                    >
                      <select
                        id="settings-source-provider"
                        aria-describedby="settings-source-provider-description"
                        value={cloudProvider}
                        onChange={(e) => {
                          const next = cloudProviderOption(e.target.value) ?? CLOUD_PROVIDER_OPTIONS[0];
                          setCloudProvider(next.id);
                          setCloudModel(next.models[0]);
                          setSrcStatus(null);
                        }}
                        className={`w-56 ${SELECT_CLASS}`}
                      >
                        {CLOUD_PROVIDER_OPTIONS.map((option) => (
                          <option key={option.id} value={option.id}>{option.name}</option>
                        ))}
                      </select>
                    </SettingRow>
                    <SettingRow
                      label={t('Model')}
                      description={
                        cloudModels.kind === 'loading'
                          ? t('Loading models…')
                          : cloudModels.kind === 'error'
                            ? cloudModels.message
                            : cloudModels.kind === 'ready'
                              ? cloudModels.live
                                ? t('The models {1} offers with this key.', { 1: cloudOption.name })
                                : t('{1} didn’t list its models, so these are ALP’s suggestions.', { 1: cloudOption.name })
                              : t('The model ALP starts with')
                      }
                      controlId="settings-source-cloud-model"
                    >
                      <div className="flex w-56 flex-col gap-1.5">
                        <ModelPicker
                          id="settings-source-cloud-model"
                          label={t('Model')}
                          options={(cloudModels.kind === 'ready' ? cloudModels.models : cloudOption.models)
                            .map((id) => ({ id, label: cloudModelLabel(id) }))}
                          value={cloudModel}
                          onChange={(next) => { setCloudModel(next); setSrcStatus(null); }}
                          placeholder={cloudOption.models[0]}
                          describedBy="settings-source-cloud-model-description"
                          selectClassName={SELECT_CLASS}
                          inputClassName={FIELD_CLASS}
                        />
                      </div>
                    </SettingRow>
                  </>
                )}
                {srcKind === 'custom' && (
                  <>
                    <SettingRow
                      label={t('Server type')}
                      description={t('ALP connects to {1} with the address and key under Local Models below.', { 1: customHost })}
                      controlId="settings-source-engine"
                    >
                      <select
                        id="settings-source-engine"
                        aria-describedby="settings-source-engine-description"
                        value={customEngine}
                        onChange={(e) => {
                          setCustomEngine(e.target.value);
                          serverRequest.current++;
                          setServerModels({ kind: 'idle' });
                          setSrcStatus(null);
                        }}
                        className={`w-56 ${SELECT_CLASS}`}
                      >
                        {LOCAL_SERVERS.map((server) => (
                          <option key={server.id} value={server.id}>{server.name}</option>
                        ))}
                      </select>
                    </SettingRow>
                    <SettingRow
                      label={t('Model')}
                      description={
                        serverModels.kind === 'loading'
                          ? t('Loading models…')
                          : serverModels.kind === 'error'
                            ? serverModels.message
                            : serverModels.kind === 'ready'
                              ? t.plural(serverModels.models.length, 'The server offers {1} model.', 'The server offers {1} models.')
                              : t('The model ID your server serves')
                      }
                      controlId="settings-source-model"
                    >
                      <div className="flex w-56 flex-col gap-1.5">
                        <ModelPicker
                          id="settings-source-model"
                          label={t('Model')}
                          options={(serverModels.kind === 'ready' ? serverModels.models : []).map((id) => ({ id, label: id }))}
                          value={customModel}
                          onChange={(next) => { setCustomModel(next); setSrcStatus(null); }}
                          placeholder="qwen3.5-9b"
                          describedBy="settings-source-model-description"
                          selectClassName={SELECT_CLASS}
                          inputClassName={FIELD_CLASS}
                        />
                        <Button
                          variant="secondary"
                          size="sm"
                          onClick={() => void loadServerModels()}
                          disabled={serverModels.kind === 'loading'}
                        >
                          <RefreshCw aria-hidden="true" className={cn(serverModels.kind === 'loading' && 'animate-spin motion-reduce:animate-none')} />
                          {t('Load Models')}
                        </Button>
                      </div>
                    </SettingRow>
                  </>
                )}
                <div className="flex flex-wrap items-center justify-end gap-2 border-b border-line-subtle py-3 last:border-b-0">
                  <p
                    role="status"
                    className={cn('me-auto min-w-0 text-xs break-words', srcStatus?.kind === 'error' ? 'text-danger' : 'text-fg-2')}
                  >
                    {srcStatus === null
                      ? ''
                      : srcStatus.kind === 'saved'
                        ? t('Saved. Restart ALP to use this source.')
                        : srcStatus.message ?? t('Couldn’t save the startup source. Check the model, then try again.')}
                  </p>
                  {srcStatus?.kind === 'saved' && (
                    <Button variant="secondary" onClick={() => void relaunchDesktopApp()}>{t('Restart Now')}</Button>
                  )}
                  <Button onClick={saveSource}>{t('Save Startup Source')}</Button>
                </div>
              </>
            )}
          </Section>

          <ModelProviderSections />

          <Section id="settings-model-defaults" title={t('Model Defaults')}>
            <SettingRow
              label={t('Temperature')}
              description={t('Lower is more focused, higher is more varied.')}
              controlId="settings-temperature"
            >
              <Slider
                id="settings-temperature"
                min={0}
                max={2}
                step={0.1}
                value={settings.temperature}
                onChange={(v) => { updateSettings({ temperature: parseFloat(v) }); showSaved(); }}
              />
            </SettingRow>
            <SettingRow
              label={t('Max tokens')}
              description={t('The longest reply a model may write.')}
              controlId="settings-max-tokens"
            >
              <Slider
                id="settings-max-tokens"
                min={256}
                max={32768}
                step={256}
                value={settings.maxTokens}
                onChange={(v) => { updateSettings({ maxTokens: parseInt(v) }); showSaved(); }}
              />
            </SettingRow>
          </Section>

          <Section
            id="settings-embeddings"
            title={t('Embeddings')}
            description={t('An embedding model in Ollama lets ALP find memories and knowledge by meaning, not only by keyword.')}
          >
            <EmbeddingSettings
              apiUrl={settings.apiUrl}
              onModelChange={(model) => server.save({ 'tools.storage.embedding_model': model })}
            />
            {embeddingRestart && (
              <div className="flex flex-wrap items-center justify-end gap-2 border-b border-line-subtle py-3 last:border-b-0">
                <p className="me-auto min-w-0 text-xs text-fg-2">
                  {t('Memory uses the new model after you restart ALP. Knowledge search uses it right away.')}
                </p>
                {desktop && (
                  <Button variant="secondary" onClick={() => void relaunchDesktopApp()}>{t('Restart Now')}</Button>
                )}
              </div>
            )}
          </Section>

          <Section
            id="settings-memory"
            title={t('Memory')}
            description={t('Changes apply from your next message. ALP saves them in its config file.')}
          >
            <MemoryStatusRow status={memoryStatus} onRetry={() => { void refreshMemoryStatus(); }} />
            <MemoryContextRows load={server.load} save={server.save} onRetry={() => { void server.reload(); }} />
          </Section>

          <Section
            id="settings-tools"
            title={t('Tools')}
            description={desktop
              ? t('ALP stores these keys in your system keychain.')
              : t('The local ALP server stores these keys.')}
          >
            <SettingRow label={t('Web search (Tavily)')} description={t('Used by the web search tool')} controlId="settings-key-tavily">
              <ApiKeyInput
                id="settings-key-tavily"
                label="Tavily"
                keyName="TAVILY_API_KEY"
                placeholder="tvly-..."
                toolName="web_search"
                describedBy="settings-key-tavily-description"
              />
            </SettingRow>
          </Section>

          <Section id="settings-dictation" title={t('Dictation')}>
            <SettingRow
              label={t('Voice input')}
              description={t('Dictate messages with the microphone.')}
              controlId="settings-speech-input"
            >
              <Switch
                id="settings-speech-input"
                describedBy="settings-speech-input-description"
                checked={settings.speechEnabled}
                onCheckedChange={(next) => { updateSettings({ speechEnabled: next }); showSaved(); }}
              />
            </SettingRow>
            {settings.speechEnabled && (
              <SpeechInputRows
                load={speechLoad}
                values={serverValues}
                save={server.save}
                onKeyChange={() => { void speech.keysChanged(); }}
              />
            )}
          </Section>

          <Section id="settings-voice" title={t('Spoken Replies')}>
            <SettingRow
              label={t('Read replies aloud')}
              description={t('Show a read-aloud button on assistant replies.')}
              controlId="settings-voice-output"
            >
              <Switch
                id="settings-voice-output"
                describedBy="settings-voice-output-description"
                checked={settings.voiceOutputEnabled}
                onCheckedChange={(next) => { updateSettings({ voiceOutputEnabled: next }); showSaved(); }}
              />
            </SettingRow>
            <SettingRow
              label={t('Speak replies automatically')}
              description={settings.voiceOutputEnabled
                ? t('Read each reply aloud as soon as it finishes.')
                : t('Turn on Read replies aloud to use this.')}
              controlId="settings-voice-autoplay"
            >
              <Switch
                id="settings-voice-autoplay"
                describedBy="settings-voice-autoplay-description"
                checked={settings.voiceAutoplay && settings.voiceOutputEnabled}
                disabled={!settings.voiceOutputEnabled}
                onCheckedChange={() => { updateSettings({ voiceAutoplay: !settings.voiceAutoplay }); showSaved(); }}
              />
            </SettingRow>
            {settings.voiceOutputEnabled && (
              <SpokenReplySettings
                load={speechLoad}
                values={serverValues}
                save={server.save}
                onKeyChange={speech.keysChanged}
              />
            )}
          </Section>

          <Section
            id="settings-keyboard"
            title={t('Keyboard Shortcuts')}
            description={t('These work anywhere in ALP.')}
          >
            <KeyboardShortcutList desktop={desktop} />
          </Section>

          <Section id="settings-data" title={t('Data')}>
            <SettingRow label={t('Conversations')} description={t.plural(conversations.length, '{1} conversation stored on this device', '{1} conversations stored on this device')}>
              <div className="flex gap-2">
                <Button variant="outline" size="sm" onClick={handleExport}>
                  <Download aria-hidden="true" />
                  {t('Export')}
                </Button>
                <Button variant="outline" size="sm" onClick={handleImport}>
                  <Upload aria-hidden="true" />
                  {t('Import…')}
                </Button>
              </div>
            </SettingRow>
            <SettingRow label={t('Delete all conversations')} description={t('Permanently removes every conversation from this device.')}>
              <Button
                variant="destructive"
                size="sm"
                onClick={() => setConfirmClear(true)}
                disabled={conversations.length === 0}
              >
                <Trash2 aria-hidden="true" />
                {t('Delete All')}
              </Button>
            </SettingRow>
          </Section>

          {desktop && (
            <Section id="settings-updates" title={t('Updates')}>
              <SettingRow
                label={t('Check automatically')}
                description={t('Look for new stable releases every 30 minutes.')}
                controlId="settings-auto-update"
              >
                <Switch
                  id="settings-auto-update"
                  describedBy="settings-auto-update-description"
                  checked={autoUpdateEnabled}
                  onCheckedChange={handleAutoUpdateToggle}
                />
              </SettingRow>
              <SettingRow
                label={t('Check for updates')}
                description={
                  <>{t('Look for a new stable release now.')}{' '}
                    <span role="status">{t(UPDATE_CHECK_MESSAGES[updateCheckState])}</span>
                  </>
                }
              >
                <Button
                  variant="outline"
                  size="sm"
                  onClick={handleCheckNow}
                  disabled={updateCheckState === 'checking'}
                >
                  <RefreshCw
                    aria-hidden="true"
                    className={updateCheckState === 'checking' ? 'animate-spin' : ''}
                  />
                  {updateCheckState === 'checking' ? t('Checking…') : t('Check Now')}
                </Button>
              </SettingRow>
            </Section>
          )}
        </div>
      </div>

      <ConfirmDialog
        open={confirmClear}
        onOpenChange={setConfirmClear}
        title={t('Delete All Conversations?')}
        description={t('This permanently deletes {1} from this device. Export them first if you want a copy.', {
          1: conversationCount(conversations.length),
        })}
        confirmLabel={t('Delete All Conversations')}
        destructive
        onConfirm={handleClear}
      />
      <ConfirmDialog
        open={pendingImport !== null}
        onOpenChange={(open) => { if (!open) setPendingImport(null); }}
        title={t('Replace Your Conversations?')}
        description={t('Importing replaces the {1} on this device with the {2} in the file. Export your current conversations first if you want to keep them.', {
          1: conversationCount(conversations.length),
          2: conversationCount(pendingImport ? Object.keys(pendingImport.conversations).length : 0),
        })}
        confirmLabel={t('Replace Conversations')}
        destructive
        onConfirm={() => { if (pendingImport) applyImport(pendingImport); }}
      />
    </div>
  );
}

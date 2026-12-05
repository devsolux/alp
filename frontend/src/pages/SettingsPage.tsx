import { useState, useEffect, useCallback, useMemo, useRef, type KeyboardEvent, type ReactNode } from 'react';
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
  fetchModels,
  fetchSpeechHealth,
  fetchTtsHealth,
  getMemoryConfig,
  getMemoryStats,
  getInferenceSource,
  setInferenceSource,
  getCloudKeyStatus,
  saveCloudKey,
  fetchToolCredentialStatus,
  saveToolCredentials,
  deleteToolCredential,
  isTauri,
  type InferenceSource,
  type MemoryConfig,
  type MemoryStats,
} from '../lib/api';
import { isAutoUpdateDisabled, setAutoUpdateDisabled, useDesktopUpdate } from '../lib/desktop-update';
import { cn } from '@/lib/utils';
import { describeModelHost } from '@/lib/model-location';
import { AboutCard, openAboutLink } from '@/components/AboutCard';
import { KeyboardShortcutList } from '@/components/KeyboardShortcutList';
import { Button } from '@/components/ui/button';
import { ConfirmDialog } from '@/components/ui/confirm-dialog';

const CLOUD_KEY_STATUS_CHANGED = 'alp-cloud-key-status-changed';

/** Text fields and selects. Focus uses the global :focus-visible outline. */
const FIELD_CLASS = 'h-8 rounded-lg border border-line-strong bg-field px-2.5 text-sm text-fg placeholder:text-fg-3';
const SELECT_CLASS = `${FIELD_CLASS} cursor-pointer`;
const SLIDER_CLASS = 'w-32 cursor-pointer accent-tint';

function plural(count: number, noun: string): string {
  return `${count} ${noun}${count === 1 ? '' : 's'}`;
}

/** The installed models, as the ALP server reports them, or why they're missing. */
export type LocalModelsState =
  | { kind: 'loading' }
  | { kind: 'ready'; models: string[] }
  | { kind: 'error' };

/**
 * Asks the ALP server for its installed models. The server knows where Ollama
 * runs, so the page never calls Ollama itself. /v1/models also lists hosted
 * models, such as NVIDIA's NIM API; only the ones the server reports as local
 * belong here.
 */
export async function loadLocalModels(): Promise<LocalModelsState> {
  try {
    const models = await fetchModels();
    return {
      kind: 'ready',
      models: models.filter((m) => describeModelHost(m.location).location === 'local').map((m) => m.id),
    };
  } catch {
    return { kind: 'error' };
  }
}

export function LocalModelList({ state }: { state: LocalModelsState }) {
  if (state.kind === 'loading') return <span role="status" className="text-xs text-fg-2">Loading models…</span>;
  if (state.kind === 'error') {
    return (
      <span role="alert" className="text-xs text-danger">
        Couldn’t list the models. Check that the ALP server is running, then reopen Settings.
      </span>
    );
  }
  if (state.models.length === 0) return <span className="text-xs text-fg-2">No models found</span>;
  return (
    <ul aria-label="Local models" className="flex max-w-xs flex-wrap justify-end gap-1">
      {state.models.map((name) => (
        <li key={name} className="flex items-center gap-1 rounded bg-fill-2 px-2 py-0.5 text-xs text-fg">
          <span aria-hidden="true" className="inline-block size-1.5 rounded-full bg-positive" />
          {name}
        </li>
      ))}
    </ul>
  );
}

function OllamaModelList() {
  const [state, setState] = useState<LocalModelsState>({ kind: 'loading' });
  useEffect(() => {
    let cancelled = false;
    void loadLocalModels().then((next) => {
      if (!cancelled) setState(next);
    });
    return () => { cancelled = true; };
  }, []);
  return <LocalModelList state={state} />;
}

function ApiKeyInput({
  id,
  label,
  keyName,
  placeholder,
  toolName,
}: {
  id: string;
  /** The provider, used in accessible names and the confirmation: "OpenAI". */
  label: string;
  keyName: string;
  placeholder: string;
  toolName?: string;
}) {
  const [value, setValue] = useState('');
  const [saved, setSaved] = useState(false);
  const [hasKey, setHasKey] = useState(false);
  const [error, setError] = useState('');
  const [confirmRemove, setConfirmRemove] = useState(false);
  const desktopKeyStorage = isTauri();
  const serverToolStorage = !desktopKeyStorage && !!toolName;
  const canManage = desktopKeyStorage || serverToolStorage;

  const refresh = useCallback(async () => {
    if (!canManage) {
      setHasKey(false);
      return;
    }
    try {
      const status = desktopKeyStorage
        ? await getCloudKeyStatus()
        : await fetchToolCredentialStatus(toolName!);
      setHasKey(!!status[keyName]);
    } catch {
      setHasKey(false);
    }
  }, [canManage, desktopKeyStorage, keyName, toolName]);

  useEffect(() => {
    void refresh();
    window.addEventListener(CLOUD_KEY_STATUS_CHANGED, refresh);
    return () => window.removeEventListener(CLOUD_KEY_STATUS_CHANGED, refresh);
  }, [refresh]);

  const save = async (v: string) => {
    const next = v.trim();
    if (!next) return;
    setError('');
    try {
      if (desktopKeyStorage) {
        await saveCloudKey(keyName, next);
      } else if (toolName) {
        await saveToolCredentials(toolName, { [keyName]: next });
      } else {
        return;
      }
      setValue('');
      setHasKey(true);
      setSaved(true);
      window.dispatchEvent(new Event(CLOUD_KEY_STATUS_CHANGED));
      setTimeout(() => setSaved(false), 2000);
    } catch (e: any) {
      setError(e?.message || `Couldn't save the ${label} key. Check the key and try again.`);
    }
  };

  const remove = async () => {
    setError('');
    try {
      if (desktopKeyStorage) {
        await saveCloudKey(keyName, '');
      } else if (toolName) {
        await deleteToolCredential(toolName, keyName);
      } else {
        return;
      }
      setValue('');
      setHasKey(false);
      setSaved(true);
      window.dispatchEvent(new Event(CLOUD_KEY_STATUS_CHANGED));
      setTimeout(() => setSaved(false), 2000);
    } catch (e: any) {
      setError(e?.message || `Couldn't remove the ${label} key. Try again.`);
    }
  };

  return (
    <div className="flex flex-col items-end">
      <div className="flex items-center gap-2">
        {/* No `disabled:` variants here: the input is matched as a whole in tests. */}
        <input
          id={id}
          type="password"
          value={value}
          onChange={e => setValue(e.target.value)}
          onBlur={() => { if (value.trim()) void save(value); }}
          onKeyDown={e => { if (e.key === 'Enter' && value.trim()) void save(value); }}
          placeholder={hasKey ? (desktopKeyStorage ? 'Saved in secure storage' : 'Saved by local server') : placeholder}
          disabled={!canManage}
          autoComplete="off"
          spellCheck={false}
          className={`w-48 ${FIELD_CLASS}${canManage ? '' : ' cursor-not-allowed opacity-60'}`}
        />
        {hasKey && (
          <Button
            variant="outline"
            size="sm"
            aria-label={`Remove ${label} API key`}
            className="border-danger/60 text-danger hover:bg-danger/10"
            onClick={() => setConfirmRemove(true)}
          >
            Remove
          </Button>
        )}
      </div>
      {/* Always mounted so the change is announced; empty, it takes no space. */}
      <span role="status" className={saved ? 'mt-1 text-xs text-positive' : ''}>{saved ? 'Saved' : ''}</span>
      {error && <span role="alert" className="mt-1 max-w-xs text-right text-xs text-danger">{error}</span>}
      <ConfirmDialog
        open={confirmRemove}
        onOpenChange={setConfirmRemove}
        title={`Remove ${label} API Key?`}
        description={`ALP can't use ${label} until you add a key again. Many providers show a key only once, so keep a copy before you remove it.`}
        confirmLabel="Remove Key"
        destructive
        onConfirm={remove}
      />
    </div>
  );
}

function CloudProviderStatus({ label, keyName }: { label: string; keyName: string }) {
  const [hasKey, setHasKey] = useState(false);
  const desktopKeyStorage = isTauri();

  const refresh = useCallback(async () => {
    if (!desktopKeyStorage) {
      setHasKey(false);
      return;
    }
    try {
      const status = await getCloudKeyStatus();
      setHasKey(!!status[keyName]);
    } catch {
      setHasKey(false);
    }
  }, [desktopKeyStorage, keyName]);

  useEffect(() => {
    void refresh();
    window.addEventListener(CLOUD_KEY_STATUS_CHANGED, refresh);
    return () => window.removeEventListener(CLOUD_KEY_STATUS_CHANGED, refresh);
  }, [refresh]);

  // A filled dot means a key is saved and a hollow ring means none, so the
  // state never depends on colour alone.
  return (
    <li className="flex items-center gap-1.5 text-xs text-fg-2">
      <span
        aria-hidden="true"
        className={cn(
          'inline-block size-2 rounded-full',
          hasKey ? 'bg-positive' : 'border border-line-strong',
        )}
      />
      {label}
      <span className="sr-only">{hasKey ? ': key saved' : ': no key'}</span>
    </li>
  );
}

/**
 * A settings group in the System Settings style: a heading above a rounded
 * inset list of rows.
 */
function Section({
  id,
  title,
  description,
  children,
}: {
  id: string;
  title: string;
  description?: ReactNode;
  children: ReactNode;
}) {
  return (
    <section aria-labelledby={`${id}-heading`} className="flex flex-col gap-2">
      <div className="px-1">
        <h2 id={`${id}-heading`} className="text-sm font-semibold text-fg">
          {title}
        </h2>
        {description && <p className="mt-0.5 text-xs text-fg-2">{description}</p>}
      </div>
      <div className="rounded-xl border border-line bg-elevated px-4">{children}</div>
    </section>
  );
}

/**
 * One setting: a label and description on the left, the control on the
 * right. With `controlId`, the label is a real <label> for that control and
 * the description gets the id `${controlId}-description` for
 * aria-describedby. Pass `group` when the control is a radio group, which a
 * <label> cannot name; it uses aria-labelledby on `${controlId}-label`.
 */
function SettingRow({
  label,
  description,
  controlId,
  group = false,
  children,
}: {
  label: string;
  description?: ReactNode;
  controlId?: string;
  group?: boolean;
  children: ReactNode;
}) {
  return (
    <div className="flex items-center justify-between gap-4 border-b border-line-subtle py-3 last:border-b-0">
      <div className="min-w-0 flex-1">
        {controlId && !group ? (
          <label htmlFor={controlId} id={`${controlId}-label`} className="block text-sm text-fg">
            {label}
          </label>
        ) : (
          <div id={controlId ? `${controlId}-label` : undefined} className="text-sm text-fg">
            {label}
          </div>
        )}
        {description && (
          <p
            id={controlId ? `${controlId}-description` : undefined}
            className="mt-0.5 text-xs break-words text-fg-2"
          >
            {description}
          </p>
        )}
      </div>
      <div className="shrink-0">{children}</div>
    </div>
  );
}

/** An on/off switch. Label it with a <label htmlFor> on `id`. */
function Switch({
  id,
  checked,
  onCheckedChange,
  disabled = false,
  describedBy,
}: {
  id: string;
  checked: boolean;
  onCheckedChange: (checked: boolean) => void;
  disabled?: boolean;
  describedBy?: string;
}) {
  return (
    <button
      id={id}
      type="button"
      role="switch"
      aria-checked={checked}
      aria-describedby={describedBy}
      disabled={disabled}
      onClick={() => onCheckedChange(!checked)}
      className={cn(
        'inline-flex h-6 w-11 shrink-0 cursor-pointer items-center rounded-full border p-0.5 transition-colors motion-reduce:transition-none',
        'disabled:cursor-default disabled:opacity-40',
        checked ? 'border-tint bg-tint' : 'border-line-strong bg-fill-2',
      )}
    >
      <span
        aria-hidden="true"
        className={cn(
          'inline-block size-5 rounded-full shadow-sm transition-transform motion-reduce:transition-none',
          checked ? 'translate-x-4.5 bg-on-tint' : 'translate-x-0 bg-elevated ring-1 ring-line-strong dark:bg-fg-2',
        )}
      />
    </button>
  );
}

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
  const selected = Math.max(0, themeOptions.findIndex((opt) => opt.value === value));

  const onKeyDown = (index: number) => (event: KeyboardEvent<HTMLButtonElement>) => {
    const next = nextRadioIndex(index, event.key, themeOptions.length);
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
            {opt.label}
          </button>
        );
      })}
    </div>
  );
}

/** A range input with its current value shown beside it. */
function Slider({
  id,
  min,
  max,
  step,
  value,
  onChange,
  format = String,
}: {
  id: string;
  min: number;
  max: number;
  step: number;
  value: number;
  onChange: (value: string) => void;
  format?: (value: number) => string;
}) {
  return (
    <div className="flex items-center gap-3">
      <input
        id={id}
        type="range"
        min={min}
        max={max}
        step={step}
        value={value}
        aria-describedby={`${id}-description`}
        onChange={(e) => onChange(e.target.value)}
        className={SLIDER_CLASS}
      />
      <output htmlFor={id} className="w-12 text-right text-xs text-fg-2 tabular-nums">
        {format(value)}
      </output>
    </div>
  );
}

/** A status dot beside its text label. The dot is decorative. */
function StatusText({ tone, children }: { tone: 'positive' | 'danger' | 'neutral'; children: ReactNode }) {
  return (
    <div className="flex items-center gap-2">
      <span
        aria-hidden="true"
        className={cn(
          'size-2 rounded-full',
          tone === 'positive' ? 'bg-positive' : tone === 'danger' ? 'bg-danger' : 'bg-fg-3',
        )}
      />
      <span className="text-xs text-fg-2">{children}</span>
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
  const stats = status.kind === 'ready' ? status.stats : null;
  const description = status.kind === 'error'
    ? status.message
    : status.kind === 'loading'
      ? 'Checking memory backend…'
      : stats?.backend === 'none'
        ? 'Memory is not configured'
        : `${stats?.backend} backend — ${stats?.entries} entries`;
  const label = status.kind === 'loading'
    ? 'Checking…'
    : stats?.backend === 'none'
      ? 'Not configured'
      : stats
        ? `${stats.entries} entries`
        : 'Unavailable';

  return (
    <SettingRow label="Memory status" description={description}>
      <div className="flex items-center gap-2">
        <Brain
          size={14}
          aria-hidden="true"
          className={stats && stats.backend !== 'none' ? 'text-tint' : 'text-fg-3'}
        />
        <span className="text-xs whitespace-nowrap text-fg-2">{label}</span>
        {status.kind === 'error' && (
          <Button variant="outline" size="xs" onClick={onRetry}>
            Retry
          </Button>
        )}
      </div>
    </SettingRow>
  );
}

type MemoryConfigStatus =
  | { kind: 'loading' }
  | { kind: 'ready'; config: MemoryConfig }
  | { kind: 'error'; message: string };

/** One read-only value the server reports. */
function ReadOnlyRow({ label, description, value }: { label: string; description: string; value: string }) {
  return (
    <SettingRow label={label} description={description}>
      <span className="text-sm whitespace-nowrap text-fg-2 tabular-nums">{value}</span>
    </SettingRow>
  );
}

/**
 * The memory-context settings the server runs with. `config.toml` sets them
 * and the server reads them at startup, so the app shows them rather than
 * offering controls that would change nothing.
 */
export function MemoryConfigRows({
  status,
  onRetry,
}: {
  status: MemoryConfigStatus;
  onRetry: () => void;
}) {
  if (status.kind === 'error') {
    return (
      <SettingRow label="Memory context" description={status.message}>
        <div className="flex items-center gap-2">
          <span className="text-xs whitespace-nowrap text-fg-2">Unavailable</span>
          <Button variant="outline" size="xs" onClick={onRetry}>
            Retry
          </Button>
        </div>
      </SettingRow>
    );
  }
  const config = status.kind === 'ready' ? status.config : null;
  const show = (value: (c: MemoryConfig) => string) => (config ? value(config) : 'Checking…');
  return (
    <>
      <ReadOnlyRow
        label="Memory context"
        description="Adds relevant memories to each message."
        value={show((c) => (c.context_from_memory ? 'On' : 'Off'))}
      />
      <ReadOnlyRow
        label="Results added"
        description="The most memories added to one message."
        value={show((c) => String(c.context_top_k))}
      />
      <ReadOnlyRow
        label="Minimum relevance"
        description="Memories scoring below this are left out."
        value={show((c) => String(c.context_min_score))}
      />
      <ReadOnlyRow
        label="Max context tokens"
        description="The most tokens memories may take up."
        value={show((c) => String(c.context_max_tokens))}
      />
    </>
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

type SourceStatus = { kind: 'saved' | 'error'; text: string } | null;

type ConversationImport = NonNullable<ReturnType<typeof parseConversationStore>>;

export function SettingsPage() {
  const settings = useAppStore((s) => s.settings);
  const timeZones = useMemo(listTimeZones, []);
  const updateSettings = useAppStore((s) => s.updateSettings);
  const conversations = useAppStore((s) => s.conversations);
  const serverInfo = useAppStore((s) => s.serverInfo);
  const desktop = isTauri();
  const [healthy, setHealthy] = useState<boolean | null>(null);
  const [speechBackendAvailable, setSpeechBackendAvailable] = useState<boolean | null>(null);
  const [ttsBackend, setTtsBackend] = useState<{ available: boolean; backend?: string; voice_id?: string } | null>(null);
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
  const [memoryConfig, setMemoryConfig] = useState<MemoryConfigStatus>({ kind: 'loading' });
  const memoryRequestId = useRef(0);

  const [srcKind, setSrcKind] = useState<InferenceSource['kind']>('ollama');
  const [customHost, setCustomHost] = useState('http://localhost:1234/v1');
  const [customModel, setCustomModel] = useState('');
  const [customEngine, setCustomEngine] = useState('lmstudio');
  const [customKey, setCustomKey] = useState('');
  const [srcStatus, setSrcStatus] = useState<SourceStatus>(null);

  useEffect(() => {
    getInferenceSource().then((s) => {
      setSrcKind(s.kind);
      if (s.host) setCustomHost(s.host);
      if (s.model) setCustomModel(s.model);
      if (s.engine) setCustomEngine(s.engine);
    }).catch(() => {});
  }, []);

  const saveSource = useCallback(async () => {
    try {
      if (srcKind === 'custom') {
        await setInferenceSource({ kind: 'custom', host: customHost, model: customModel, engine: customEngine, apiKey: customKey || undefined });
      } else {
        await setInferenceSource({ kind: 'ollama' });
      }
      setSrcStatus({ kind: 'saved', text: 'Saved. Restart ALP to use this source.' });
    } catch (e: any) {
      setSrcStatus({
        kind: 'error',
        text: e?.message ?? "Couldn't save the inference source. Check the server URL and model, then try again.",
      });
    }
  }, [srcKind, customHost, customModel, customEngine, customKey]);

  const refreshMemoryStatus = useCallback(async () => {
    const requestId = ++memoryRequestId.current;
    setMemoryStatus({ kind: 'loading' });
    setMemoryConfig({ kind: 'loading' });
    const [stats, config] = await Promise.allSettled([getMemoryStats(), getMemoryConfig()]);
    if (requestId !== memoryRequestId.current) return;
    const message = (reason: unknown) => (reason instanceof Error ? reason.message : String(reason));
    setMemoryStatus(
      stats.status === 'fulfilled'
        ? { kind: 'ready', stats: stats.value }
        : { kind: 'error', message: message(stats.reason) },
    );
    setMemoryConfig(
      config.status === 'fulfilled'
        ? { kind: 'ready', config: config.value }
        : { kind: 'error', message: message(config.reason) },
    );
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

  useEffect(() => {
    checkHealth().then(setHealthy);
    fetchSpeechHealth()
      .then((h) => setSpeechBackendAvailable(h.available))
      .catch(() => setSpeechBackendAvailable(false));
    fetchTtsHealth()
      .then((h) => setTtsBackend(h))
      .catch(() => setTtsBackend({ available: false }));
  }, []);

  const showSaved = () => {
    setSaved(true);
    setTimeout(() => setSaved(false), 1500);
  };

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
      toast.error("Couldn't import the conversations: browser storage is full. Delete some conversations, then try again.");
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
          toast.error('This file is not an ALP conversation export. Choose a file you exported from Settings.');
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
  const handleClear = () => {
    localStorage.removeItem('alp-conversations');
    useAppStore.getState().loadConversations();
    showSaved();
  };

  const themeDescription = 'Choose how ALP looks. System matches your device’s appearance.';

  return (
    <div className="flex-1 overflow-y-auto px-6 py-10">
      <div className="mx-auto max-w-2xl">
        <header className="mb-8">
          <div className="flex items-center justify-between gap-3">
            <h1 className="text-lg font-semibold text-fg">Settings</h1>
            {/* Always mounted, so screen readers announce each "Saved". */}
            <span role="status" className="flex min-h-6 items-center">
              {saved && (
                <span className="flex items-center gap-1 rounded-full bg-fill-1 px-2 py-1 text-xs text-fg-2">
                  <Check size={12} aria-hidden="true" className="text-positive" /> Saved
                </span>
              )}
            </span>
          </div>
          <p className="mt-2 max-w-2xl text-sm text-fg-2">
            Appearance, models, memory, voice, keyboard shortcuts and your data. Changes save as you make them.
          </p>
        </header>

        <div className="flex flex-col gap-8">
          <Section id="settings-appearance" title="Appearance">
            <SettingRow label="Theme" description={themeDescription} controlId="settings-theme" group>
              <ThemePicker
                value={settings.theme}
                onChange={(theme) => { updateSettings({ theme }); showSaved(); }}
                labelledBy="settings-theme-label"
                describedBy="settings-theme-description"
              />
            </SettingRow>
            <SettingRow
              label="Text size"
              description="Scales text throughout ALP. Browser zoom still applies."
              controlId="settings-text-size"
            >
              <select
                id="settings-text-size"
                aria-describedby="settings-text-size-description"
                value={settings.fontSize}
                onChange={(e) => { updateSettings({ fontSize: e.target.value as TextSize }); showSaved(); }}
                className={SELECT_CLASS}
              >
                <option value="small">Small</option>
                <option value="default">Default</option>
                <option value="large">Large</option>
              </select>
            </SettingRow>
            <SettingRow
              label="Time zone"
              description={`Dates and times in answers use this zone. Now: ${resolveTimeZone(settings.timeZone)} (${utcOffsetLabel(resolveTimeZone(settings.timeZone))})`}
              controlId="settings-time-zone"
            >
              <select
                id="settings-time-zone"
                aria-describedby="settings-time-zone-description"
                value={settings.timeZone}
                onChange={(e) => { updateSettings({ timeZone: e.target.value }); showSaved(); }}
                className={`${SELECT_CLASS} max-w-[14rem]`}
              >
                <option value="">Automatic ({deviceTimeZone()})</option>
                {timeZones.map((zone) => (
                  <option key={zone} value={zone}>{zone}</option>
                ))}
              </select>
            </SettingRow>
          </Section>

          <Section id="settings-connection" title="Connection">
            <SettingRow label="Server status" description={serverInfo ? `${serverInfo.engine} / ${serverInfo.model}` : 'Not connected'}>
              <StatusText tone={healthy === true ? 'positive' : healthy === false ? 'danger' : 'neutral'}>
                {healthy === true ? 'Connected' : healthy === false ? 'Disconnected' : 'Checking…'}
              </StatusText>
            </SettingRow>
            <SettingRow
              label="API URL"
              description="Change this only if the ALP server runs on another port or host."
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
              label="API key"
              description="Needed only if the server was started with an API key."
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

          <Section id="settings-models" title="Models">
            {desktop && (
              <>
                <SettingRow
                  label="Inference source"
                  description="Where the app runs models. Applies after you restart ALP."
                  controlId="settings-source"
                >
                  <select
                    id="settings-source"
                    aria-describedby="settings-source-description"
                    value={srcKind}
                    onChange={(e) => { setSrcKind(e.target.value as InferenceSource['kind']); setSrcStatus(null); }}
                    className={`w-56 ${SELECT_CLASS}`}
                  >
                    <option value="ollama">Bundled Ollama (default)</option>
                    <option value="custom">Custom OpenAI-compatible server</option>
                  </select>
                </SettingRow>
                {srcKind === 'custom' && (
                  <>
                    <SettingRow
                      label="Server URL"
                      description="For example, LM Studio: http://localhost:1234/v1"
                      controlId="settings-source-host"
                    >
                      <input
                        id="settings-source-host"
                        aria-describedby="settings-source-host-description"
                        type="text"
                        inputMode="url"
                        autoCapitalize="off"
                        spellCheck={false}
                        value={customHost}
                        onChange={(e) => { setCustomHost(e.target.value); setSrcStatus(null); }}
                        placeholder="http://localhost:1234/v1"
                        className={`w-56 ${FIELD_CLASS}`}
                      />
                    </SettingRow>
                    <SettingRow label="Model" description="The model ID your server serves" controlId="settings-source-model">
                      <input
                        id="settings-source-model"
                        aria-describedby="settings-source-model-description"
                        type="text"
                        autoCapitalize="off"
                        spellCheck={false}
                        value={customModel}
                        onChange={(e) => { setCustomModel(e.target.value); setSrcStatus(null); }}
                        placeholder="qwen2.5-7b-instruct"
                        className={`w-56 ${FIELD_CLASS}`}
                      />
                    </SettingRow>
                    <SettingRow label="Server type" description="The OpenAI-compatible engine" controlId="settings-source-engine">
                      <select
                        id="settings-source-engine"
                        aria-describedby="settings-source-engine-description"
                        value={customEngine}
                        onChange={(e) => { setCustomEngine(e.target.value); setSrcStatus(null); }}
                        className={`w-56 ${SELECT_CLASS}`}
                      >
                        <option value="lmstudio">LM Studio</option>
                        <option value="vllm">vLLM</option>
                        <option value="sglang">SGLang</option>
                        <option value="llamacpp">llama.cpp</option>
                        <option value="mlx">MLX</option>
                      </select>
                    </SettingRow>
                    <SettingRow
                      label="Server API key (optional)"
                      description="Only if your server requires one"
                      controlId="settings-source-key"
                    >
                      <input
                        id="settings-source-key"
                        aria-describedby="settings-source-key-description"
                        type="password"
                        autoComplete="off"
                        value={customKey}
                        onChange={(e) => { setCustomKey(e.target.value); setSrcStatus(null); }}
                        placeholder="Leave blank if none"
                        className={`w-56 ${FIELD_CLASS}`}
                      />
                    </SettingRow>
                  </>
                )}
                <div className="flex items-center justify-between gap-4 border-b border-line-subtle py-3">
                  <p
                    role="status"
                    className={cn('min-w-0 text-xs break-words', srcStatus?.kind === 'error' ? 'text-danger' : 'text-fg-2')}
                  >
                    {srcStatus?.text ?? ''}
                  </p>
                  <Button onClick={saveSource}>Save Inference Source</Button>
                </div>
              </>
            )}
            <SettingRow label="Local models (Ollama)" description="Models available for local inference">
              <OllamaModelList />
            </SettingRow>
            <p className="border-b border-line-subtle py-3 text-xs text-fg-2">
              To add a model, run{' '}
              <code className="rounded bg-fill-2 px-1 py-0.5 font-mono text-xs text-fg">ollama pull &lt;model-name&gt;</code>{' '}
              in your terminal.
            </p>
            <SettingRow
              label="Cloud providers"
              description={desktop
                ? 'A filled dot marks a provider with a saved API key.'
                : 'The ALP server reads cloud keys from its environment.'}
            >
              <ul aria-label="Cloud providers" className="flex max-w-xs flex-wrap justify-end gap-3">
                <CloudProviderStatus label="OpenAI" keyName="OPENAI_API_KEY" />
                <CloudProviderStatus label="Anthropic" keyName="ANTHROPIC_API_KEY" />
                <CloudProviderStatus label="Google" keyName="GEMINI_API_KEY" />
                <CloudProviderStatus label="OpenRouter" keyName="OPENROUTER_API_KEY" />
                <CloudProviderStatus label="Atlas Cloud" keyName="ATLASCLOUD_API_KEY" />
              </ul>
            </SettingRow>
          </Section>

          <Section id="settings-model-defaults" title="Model Defaults">
            <SettingRow
              label="Temperature"
              description="Lower is more focused, higher is more varied."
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
              label="Max tokens"
              description="The longest reply a model may write."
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
            id="settings-api-keys"
            title="API Keys"
            description={desktop
              ? 'ALP stores these keys in your system keychain.'
              : 'In the browser, cloud keys come from the ALP server’s environment. The desktop app stores them in the system keychain.'}
          >
            <SettingRow label="OpenAI" description="GPT models" controlId="settings-key-openai">
              <ApiKeyInput id="settings-key-openai" label="OpenAI" keyName="OPENAI_API_KEY" placeholder="sk-..." />
            </SettingRow>
            <SettingRow label="Anthropic" description="Claude models" controlId="settings-key-anthropic">
              <ApiKeyInput id="settings-key-anthropic" label="Anthropic" keyName="ANTHROPIC_API_KEY" placeholder="sk-ant-..." />
            </SettingRow>
            <SettingRow label="Google" description="Gemini models" controlId="settings-key-google">
              <ApiKeyInput id="settings-key-google" label="Google" keyName="GEMINI_API_KEY" placeholder="AI..." />
            </SettingRow>
            <SettingRow label="OpenRouter" description="Multi-provider routing" controlId="settings-key-openrouter">
              <ApiKeyInput id="settings-key-openrouter" label="OpenRouter" keyName="OPENROUTER_API_KEY" placeholder="sk-or-..." />
            </SettingRow>
            <SettingRow label="Atlas Cloud" description="Models routed through Atlas Cloud" controlId="settings-key-atlascloud">
              <ApiKeyInput id="settings-key-atlascloud" label="Atlas Cloud" keyName="ATLASCLOUD_API_KEY" placeholder="Atlas Cloud API key" />
            </SettingRow>
            <SettingRow label="Web search (Tavily)" description="Used by the web search tool" controlId="settings-key-tavily">
              <ApiKeyInput id="settings-key-tavily" label="Tavily" keyName="TAVILY_API_KEY" placeholder="tvly-..." toolName="web_search" />
            </SettingRow>
          </Section>

          <Section
            id="settings-memory"
            title="Memory"
            description={
              <>
                The server’s current settings. To change them, edit{' '}
                <code className="font-mono">~/.alp/config.toml</code> (
                <code className="font-mono">context_from_memory</code> under{' '}
                <code className="font-mono">[agent]</code>, the backend and context limits under{' '}
                <code className="font-mono">[tools.storage]</code>), then restart ALP.
              </>
            }
          >
            <MemoryStatusRow status={memoryStatus} onRetry={() => { void refreshMemoryStatus(); }} />
            <MemoryConfigRows status={memoryConfig} onRetry={() => { void refreshMemoryStatus(); }} />
          </Section>

          <Section id="settings-voice" title="Voice">
            <SettingRow
              label="Voice input"
              description="Dictate messages with the microphone."
              controlId="settings-speech-input"
            >
              <Switch
                id="settings-speech-input"
                describedBy="settings-speech-input-description"
                checked={settings.speechEnabled}
                onCheckedChange={(next) => { updateSettings({ speechEnabled: next }); showSaved(); }}
              />
            </SettingRow>
            <SettingRow
              label="Read replies aloud"
              description="Show a read-aloud button on assistant replies."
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
              label="Speak replies automatically"
              description={settings.voiceOutputEnabled
                ? 'Read each reply aloud as soon as it finishes.'
                : 'Turn on Read replies aloud to use this.'}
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
            <SettingRow label="Voice" description="The backend and voice used for spoken replies">
              <StatusText tone={ttsBackend?.available ? 'positive' : 'neutral'}>
                {ttsBackend === null ? 'Checking…'
                  : ttsBackend.available ? `${ttsBackend.backend}${ttsBackend.voice_id ? ` / ${ttsBackend.voice_id}` : ''}`
                  : 'Not configured'}
              </StatusText>
            </SettingRow>
            <SettingRow label="Speech backend" description="Voice input needs Whisper, Deepgram or another speech backend.">
              <StatusText tone={speechBackendAvailable === true ? 'positive' : 'neutral'}>
                {speechBackendAvailable === null ? 'Checking…'
                  : speechBackendAvailable ? 'Available'
                  : 'Not configured'}
              </StatusText>
            </SettingRow>
            {!speechBackendAvailable && speechBackendAvailable !== null && (
              <p className="py-3 text-xs text-fg-2">
                Set up a speech backend to use voice input. The{' '}
                <a
                  href="https://devsolux.github.io/alp/user-guide/tools/"
                  target="_blank"
                  rel="noopener noreferrer"
                  onClick={openAboutLink}
                  className="text-tint underline underline-offset-2 hover:text-tint-hover"
                >
                  tools guide
                  <span className="sr-only"> (opens in your browser)</span>
                </a>{' '}
                explains how.
              </p>
            )}
          </Section>

          <Section
            id="settings-keyboard"
            title="Keyboard Shortcuts"
            description="These work anywhere in ALP."
          >
            <KeyboardShortcutList desktop={desktop} />
          </Section>

          <Section id="settings-data" title="Data">
            <SettingRow label="Conversations" description={`${plural(conversations.length, 'conversation')} stored on this device`}>
              <div className="flex gap-2">
                <Button variant="outline" size="sm" onClick={handleExport}>
                  <Download aria-hidden="true" /> Export
                </Button>
                <Button variant="outline" size="sm" onClick={handleImport}>
                  <Upload aria-hidden="true" /> Import…
                </Button>
              </div>
            </SettingRow>
            <SettingRow label="Delete all conversations" description="Permanently removes every conversation from this device.">
              <Button
                variant="destructive"
                size="sm"
                onClick={() => setConfirmClear(true)}
                disabled={conversations.length === 0}
              >
                <Trash2 aria-hidden="true" /> Delete All
              </Button>
            </SettingRow>
          </Section>

          {desktop && (
            <Section id="settings-updates" title="Updates">
              <SettingRow
                label="Check automatically"
                description="Look for new stable releases every 30 minutes."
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
                label="Check for updates"
                description={
                  <>
                    Look for a new stable release now.{' '}
                    <span role="status">{UPDATE_CHECK_MESSAGES[updateCheckState]}</span>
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
                  {updateCheckState === 'checking' ? 'Checking…' : 'Check Now'}
                </Button>
              </SettingRow>
            </Section>
          )}

          <section aria-labelledby="settings-about-heading" className="flex flex-col gap-2">
            <h2 id="settings-about-heading" className="px-1 text-sm font-semibold text-fg">About</h2>
            <AboutCard />
          </section>
        </div>
      </div>

      <ConfirmDialog
        open={confirmClear}
        onOpenChange={setConfirmClear}
        title="Delete All Conversations?"
        description={`This permanently deletes ${plural(conversations.length, 'conversation')} from this device. Export them first if you want a copy.`}
        confirmLabel="Delete All Conversations"
        destructive
        onConfirm={handleClear}
      />
      <ConfirmDialog
        open={pendingImport !== null}
        onOpenChange={(open) => { if (!open) setPendingImport(null); }}
        title="Replace Your Conversations?"
        description={`Importing replaces the ${plural(conversations.length, 'conversation')} on this device with the ${plural(pendingImport ? Object.keys(pendingImport.conversations).length : 0, 'conversation')} in the file. Export your current conversations first if you want to keep them.`}
        confirmLabel="Replace Conversations"
        destructive
        onConfirm={() => { if (pendingImport) applyImport(pendingImport); }}
      />
    </div>
  );
}

import { useLocale, useTranslation } from '@/lib/i18n';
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
  checkCloudKey,
  checkInferenceEndpoint,
  detectOllama,
  fetchToolCredentialStatus,
  saveToolCredentials,
  deleteToolCredential,
  isTauri,
  type CloudKeyStatus,
  type InferenceSource,
  type MemoryConfig,
  type OllamaPresence,
  type MemoryStats,
} from '../lib/api';
import { isAutoUpdateDisabled, setAutoUpdateDisabled, useDesktopUpdate } from '../lib/desktop-update';
import { cn } from '@/lib/utils';
import { describeModelHost } from '@/lib/model-location';
import {
  CLOUD_PROVIDER_OPTIONS,
  LOCAL_SERVERS,
  cloudModelChoices,
  cloudModelLabel,
  cloudProviderOption,
  localServer,
  ollamaModelChoices,
  serverUrlProblem,
  type CloudProviderOption,
  type LocalServer,
} from '@/lib/inference-sources';
import type { Translate } from '@/lib/locale';
import {
  cloudKeyCheckMessage,
  endpointCheckMessage,
  modelAfterListing,
  ollamaAvailable,
  ollamaChoiceLabel,
  ollamaDownloadNote,
  serverUrlMessage,
} from '@/components/InferenceSourceSetup';
import { ModelPicker } from '@/components/ModelPicker';
import { AboutCard, openAboutLink } from '@/components/AboutCard';
import { KeyboardShortcutList } from '@/components/KeyboardShortcutList';
import { LanguageSelect } from '@/components/LanguageSelect';
import { Button } from '@/components/ui/button';
import { ConfirmDialog } from '@/components/ui/confirm-dialog';
import { localeDirection, logicalArrowKey } from '@/lib/locale';

const CLOUD_KEY_STATUS_CHANGED = 'alp-cloud-key-status-changed';

/** Text fields and selects. Focus uses the global :focus-visible outline. */
const FIELD_CLASS = 'h-8 rounded-lg border border-line-strong bg-field px-2.5 text-sm text-fg placeholder:text-fg-3';
const SELECT_CLASS = `${FIELD_CLASS} cursor-pointer`;
const SLIDER_CLASS = 'w-32 cursor-pointer accent-tint';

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
  const t = useTranslation();
  if (state.kind === 'loading') return <span role="status" className="text-xs text-fg-2">{t('Loading models…')}</span>;
  if (state.kind === 'error') {
    return (
      <span role="alert" className="text-xs text-danger">
        {t('Couldn’t list the models. Check that the ALP server is running, then reopen Settings.')}
      </span>
    );
  }
  if (state.models.length === 0) return <span className="text-xs text-fg-2">{t('No models found')}</span>;
  return (
    <ul aria-label={t('Local models')} className="flex max-w-xs flex-wrap justify-end gap-1">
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
  const t = useTranslation();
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
      setError(e?.message || t('Couldn’t save the {1} key. Check the key and try again.', { 1: label }));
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
      setError(e?.message || t('Couldn’t remove the {1} key. Try again.', { 1: label }));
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
          placeholder={hasKey ? (desktopKeyStorage ? t('Saved in secure storage') : t('Saved by local server')) : placeholder}
          disabled={!canManage}
          autoComplete="off"
          spellCheck={false}
          className={`w-48 ${FIELD_CLASS}${canManage ? '' : ' cursor-not-allowed opacity-60'}`}
        />
        {hasKey && (
          <Button
            variant="outline"
            size="sm"
            aria-label={t('Remove {1} API key', { 1: label })}
            className="border-danger/60 text-danger hover:bg-danger/10"
            onClick={() => setConfirmRemove(true)}
          >
            {t('Remove')}
          </Button>
        )}
      </div>
      {/* Always mounted so the change is announced; empty, it takes no space. */}
      <span role="status" className={saved ? 'mt-1 text-xs text-positive' : ''}>{saved ? t('Saved') : ''}</span>
      {error && <span role="alert" className="mt-1 max-w-xs text-end text-xs text-danger">{error}</span>}
      <ConfirmDialog
        open={confirmRemove}
        onOpenChange={setConfirmRemove}
        title={t('Remove {1} API Key?', { 1: label })}
        description={t('ALP can\'t use {1} until you add a key again. Many providers show a key only once, so keep a copy before you remove it.', { 1: label })}
        confirmLabel={t('Remove Key')}
        destructive
        onConfirm={remove}
      />
    </div>
  );
}

/** A model list the Models section asks a source for. */
export type ModelListState =
  | { kind: 'idle' }
  | { kind: 'loading' }
  | { kind: 'ready'; models: string[]; live: boolean }
  | { kind: 'error'; message: string };

const failureText = (err: unknown) => (err instanceof Error ? err.message : String(err));

/**
 * A cloud provider's models, asked with the key saved for it. A rejected key
 * is an error; a provider that lists nothing, or can't be asked, leaves ALP's
 * own suggestions so a model can still be chosen.
 */
export async function loadCloudModelList(
  t: Translate,
  provider: CloudProviderOption,
  check: typeof checkCloudKey = checkCloudKey,
): Promise<ModelListState> {
  let live: string[] | null = null;
  try {
    const result = await check(provider.id);
    if (result.status === 'invalid') {
      return { kind: 'error', message: cloudKeyCheckMessage(t, result, provider.name)?.text ?? '' };
    }
    if (result.status === 'valid') live = result.models;
  } catch {
    // The shell couldn't ask; the built-in list still works.
  }
  const choices = cloudModelChoices(provider, live);
  return { kind: 'ready', models: choices.models, live: choices.source === 'live' };
}

/** The models an OpenAI-compatible server lists at `host`, or why it can't say. */
export async function loadServerModelList(
  t: Translate,
  server: LocalServer,
  host: string,
  apiKey: string,
  check: typeof checkInferenceEndpoint = checkInferenceEndpoint,
): Promise<ModelListState> {
  const problem = serverUrlProblem(host);
  if (problem) return { kind: 'error', message: serverUrlMessage(t, problem, server) };
  try {
    const result = await check(host.trim(), null, apiKey.trim() || undefined);
    if ((result.status === 'ready' || result.status === 'model_missing') && result.models.length) {
      return { kind: 'ready', models: result.models, live: true };
    }
    const message = endpointCheckMessage(t, result, { url: host.trim(), name: server.name, model: '' });
    return { kind: 'error', message: message?.text ?? '' };
  } catch (err) {
    return { kind: 'error', message: failureText(err) };
  }
}

function CloudProviderStatus({ label, keyName }: { label: string; keyName: string }) {
  const t = useTranslation();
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
      <span aria-hidden="true">{label}</span>
      <span className="sr-only">{t(hasKey ? '{1}: key saved' : '{1}: no key', { 1: label })}</span>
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
          checked ? 'translate-x-4.5 bg-on-tint rtl:-translate-x-4.5' : 'translate-x-0 bg-elevated ring-1 ring-line-strong dark:bg-fg-2',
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

/** A range input with its current value, in the interface language's number format, beside it. */
function Slider({
  id,
  min,
  max,
  step,
  value,
  onChange,
}: {
  id: string;
  min: number;
  max: number;
  step: number;
  value: number;
  onChange: (value: string) => void;
}) {
  const locale = useLocale();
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
      <output htmlFor={id} className="w-12 text-end text-xs text-fg-2 tabular-nums">
        {new Intl.NumberFormat(locale).format(value)}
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
  const t = useTranslation();
  const locale = useLocale();
  const numbers = new Intl.NumberFormat(locale);
  if (status.kind === 'error') {
    return (
      <SettingRow label={t('Memory context')} description={status.message}>
        <div className="flex items-center gap-2">
          <span className="text-xs whitespace-nowrap text-fg-2">{t('Unavailable')}</span>
          <Button variant="outline" size="xs" onClick={onRetry}>{t('Retry')}</Button>
        </div>
      </SettingRow>
    );
  }
  const config = status.kind === 'ready' ? status.config : null;
  const show = (value: (c: MemoryConfig) => string) => (config ? value(config) : t('Checking…'));
  return (
    <>
      <ReadOnlyRow
        label={t('Memory context')}
        description={t('Adds relevant memories to each message.')}
        value={show((c) => (c.context_from_memory ? t('On') : t('Off')))}
      />
      <ReadOnlyRow
        label={t('Results added')}
        description={t('The most memories added to one message.')}
        value={show((c) => numbers.format(c.context_top_k))}
      />
      <ReadOnlyRow
        label={t('Minimum relevance')}
        description={t('Memories scoring below this are left out.')}
        value={show((c) => numbers.format(c.context_min_score))}
      />
      <ReadOnlyRow
        label={t('Max context tokens')}
        description={t('The most tokens memories may take up.')}
        value={show((c) => numbers.format(c.context_max_tokens))}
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

  const loadServerModels = useCallback(async () => {
    const request = ++serverRequest.current;
    setServerModels({ kind: 'loading' });
    const state = await loadServerModelList(t, localServer(customEngine), customHost, customKey);
    if (request !== serverRequest.current) return;
    setServerModels(state);
    if (state.kind === 'ready') setCustomModel((current) => current.trim() ? current : state.models[0]);
  }, [t, customEngine, customHost, customKey]);

  /** A different server, server type or key: its old list no longer applies. */
  const serverEdited = () => {
    serverRequest.current++;
    setServerModels({ kind: 'idle' });
    setSrcStatus(null);
  };

  useEffect(() => {
    getInferenceSource().then((s) => {
      setSrcKind(s.kind);
      if (s.kind === 'ollama' && s.model) setOllamaModel(s.model);
      if (s.kind === 'custom') {
        if (s.host) setCustomHost(s.host);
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
        await setInferenceSource({ kind: 'custom', host: customHost, model: customModel, engine: customEngine, apiKey: customKey || undefined });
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
  }, [srcKind, customHost, customModel, customEngine, customKey, cloudProvider, cloudModel, ollamaModel]);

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
            {t('Appearance, models, memory, voice, keyboard shortcuts and your data. Changes save as you make them.')}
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

          <Section id="settings-models" title={t('Models')}>
            {desktop && (
              <>
                <SettingRow
                  label={t('Inference source')}
                  description={t('Where the app runs models. Applies after you restart ALP.')}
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
                      description={t('Save its API key under API Keys below.')}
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
                      label={t('Server URL')}
                      description={t('For example, LM Studio: http://localhost:1234/v1')}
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
                        onChange={(e) => { setCustomHost(e.target.value); serverEdited(); }}
                        placeholder="http://localhost:1234/v1"
                        className={`w-56 ${FIELD_CLASS}`}
                      />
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
                    <SettingRow label={t('Server type')} description={t('The OpenAI-compatible engine')} controlId="settings-source-engine">
                      <select
                        id="settings-source-engine"
                        aria-describedby="settings-source-engine-description"
                        value={customEngine}
                        onChange={(e) => { setCustomEngine(e.target.value); serverEdited(); }}
                        className={`w-56 ${SELECT_CLASS}`}
                      >
                        {LOCAL_SERVERS.map((server) => (
                          <option key={server.id} value={server.id}>{server.name}</option>
                        ))}
                      </select>
                    </SettingRow>
                    <SettingRow
                      label={t('Server API key (optional)')}
                      description={t('Only if your server requires one')}
                      controlId="settings-source-key"
                    >
                      <input
                        id="settings-source-key"
                        aria-describedby="settings-source-key-description"
                        type="password"
                        autoComplete="off"
                        value={customKey}
                        onChange={(e) => { setCustomKey(e.target.value); serverEdited(); }}
                        placeholder={t('Leave blank if none')}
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
                    {srcStatus === null
                      ? ''
                      : srcStatus.kind === 'saved'
                        ? t('Saved. Restart ALP to use this source.')
                        : srcStatus.message ?? t('Couldn’t save the inference source. Check the server URL and model, then try again.')}
                  </p>
                  <Button onClick={saveSource}>{t('Save Inference Source')}</Button>
                </div>
              </>
            )}
            <SettingRow label={t('Local models (Ollama)')} description={t('Models available for local inference')}>
              <OllamaModelList />
            </SettingRow>
            <p className="border-b border-line-subtle py-3 text-xs text-fg-2">
              {t('To add a model, run this command in your terminal:')}{' '}
              <code dir="ltr" className="rounded bg-fill-2 px-1 py-0.5 font-mono text-xs text-fg">ollama pull &lt;model-name&gt;</code>
            </p>
            <SettingRow
              label={t('Cloud providers')}
              description={desktop
                ? t('A filled dot marks a provider with a saved API key.')
                : t('The ALP server reads cloud keys from its environment.')}
            >
              <ul aria-label={t('Cloud providers')} className="flex max-w-xs flex-wrap justify-end gap-3">
                <CloudProviderStatus label="OpenAI" keyName="OPENAI_API_KEY" />
                <CloudProviderStatus label="Anthropic" keyName="ANTHROPIC_API_KEY" />
                <CloudProviderStatus label="Google" keyName="GEMINI_API_KEY" />
                <CloudProviderStatus label="OpenRouter" keyName="OPENROUTER_API_KEY" />
                <CloudProviderStatus label="DeepSeek" keyName="DEEPSEEK_API_KEY" />
                <CloudProviderStatus label="MiniMax" keyName="MINIMAX_API_KEY" />
                <CloudProviderStatus label="Atlas Cloud" keyName="ATLASCLOUD_API_KEY" />
              </ul>
            </SettingRow>
          </Section>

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
            id="settings-api-keys"
            title={t('API Keys')}
            description={desktop
              ? t('ALP stores these keys in your system keychain.')
              : t('In the browser, cloud keys come from the ALP server’s environment. The desktop app stores them in the system keychain.')}
          >
            <SettingRow label="OpenAI" description={t('GPT models')} controlId="settings-key-openai">
              <ApiKeyInput id="settings-key-openai" label="OpenAI" keyName="OPENAI_API_KEY" placeholder="sk-..." />
            </SettingRow>
            <SettingRow label="Anthropic" description={t('Claude models')} controlId="settings-key-anthropic">
              <ApiKeyInput id="settings-key-anthropic" label="Anthropic" keyName="ANTHROPIC_API_KEY" placeholder="sk-ant-..." />
            </SettingRow>
            <SettingRow label="Google" description={t('Gemini models')} controlId="settings-key-google">
              <ApiKeyInput id="settings-key-google" label="Google" keyName="GEMINI_API_KEY" placeholder="AI..." />
            </SettingRow>
            <SettingRow label="OpenRouter" description={t('Multi-provider routing')} controlId="settings-key-openrouter">
              <ApiKeyInput id="settings-key-openrouter" label="OpenRouter" keyName="OPENROUTER_API_KEY" placeholder="sk-or-..." />
            </SettingRow>
            <SettingRow label="DeepSeek" description={t('DeepSeek models')} controlId="settings-key-deepseek">
              <ApiKeyInput id="settings-key-deepseek" label="DeepSeek" keyName="DEEPSEEK_API_KEY" placeholder="sk-..." />
            </SettingRow>
            <SettingRow label="MiniMax" description={t('MiniMax models')} controlId="settings-key-minimax">
              <ApiKeyInput id="settings-key-minimax" label="MiniMax" keyName="MINIMAX_API_KEY" placeholder={t('MiniMax API key')} />
            </SettingRow>
            <SettingRow label="Atlas Cloud" description={t('Models routed through Atlas Cloud')} controlId="settings-key-atlascloud">
              <ApiKeyInput id="settings-key-atlascloud" label="Atlas Cloud" keyName="ATLASCLOUD_API_KEY" placeholder={t('Atlas Cloud API key')} />
            </SettingRow>
            <SettingRow label={t('Web search (Tavily)')} description={t('Used by the web search tool')} controlId="settings-key-tavily">
              <ApiKeyInput id="settings-key-tavily" label="Tavily" keyName="TAVILY_API_KEY" placeholder="tvly-..." toolName="web_search" />
            </SettingRow>
          </Section>

          <Section
            id="settings-memory"
            title={t('Memory')}
            description={
              <>
                {t('The server’s current memory settings are read from this file. Restart ALP after editing it.')}{' '}
                <code dir="ltr" className="font-mono">~/.alp/config.toml</code> (
                <code dir="ltr" className="font-mono">[agent].context_from_memory</code>,{' '}
                <code dir="ltr" className="font-mono">[tools.storage]</code>)
              </>
            }
          >
            <MemoryStatusRow status={memoryStatus} onRetry={() => { void refreshMemoryStatus(); }} />
            <MemoryConfigRows status={memoryConfig} onRetry={() => { void refreshMemoryStatus(); }} />
          </Section>

          <Section id="settings-voice" title={t('Voice')}>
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
            <SettingRow label={t('Voice')} description={t('The backend and voice used for spoken replies')}>
              <StatusText tone={ttsBackend?.available ? 'positive' : 'neutral'}>
                {ttsBackend === null ? t('Checking…')
                  : ttsBackend.available ? `${ttsBackend.backend}${ttsBackend.voice_id ? ` / ${ttsBackend.voice_id}` : ''}`
                  : t('Not configured')}
              </StatusText>
            </SettingRow>
            <SettingRow label={t('Speech backend')} description={t('Voice input needs Whisper, Deepgram or another speech backend.')}>
              <StatusText tone={speechBackendAvailable === true ? 'positive' : 'neutral'}>
                {speechBackendAvailable === null ? t('Checking…')
                  : speechBackendAvailable ? t('Available')
                  : t('Not configured')}
              </StatusText>
            </SettingRow>
            {!speechBackendAvailable && speechBackendAvailable !== null && (
              <p className="py-3 text-xs text-fg-2">
                {t('Set up a speech backend to use voice input.')}{' '}
                <a
                  href="https://devsolux.github.io/alp/user-guide/tools/"
                  target="_blank"
                  rel="noopener noreferrer"
                  onClick={openAboutLink}
                  className="text-tint underline underline-offset-2 hover:text-tint-hover"
                >
                  {t('Tools guide')}
                  <span className="sr-only"> {t('(opens in your browser)')}</span>
                </a>
              </p>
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

          <section aria-labelledby="settings-about-heading" className="flex flex-col gap-2">
            <h2 id="settings-about-heading" className="px-1 text-sm font-semibold text-fg">{t('About')}</h2>
            <AboutCard />
          </section>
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

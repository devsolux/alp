import { useLocale, useTranslation } from '@/lib/i18n';
import { useCallback, useEffect, useReducer, useState, type FormEvent, type ReactNode } from 'react';
import {
  ArrowLeft,
  ArrowUpRight,
  ChevronRight,
  CircleCheck,
  Cloud,
  Cpu,
  Download,
  Globe,
  KeyRound,
  Loader2,
  Lock,
  RefreshCw,
  Server,
  ShieldCheck,
  TriangleAlert,
  type LucideIcon,
} from 'lucide-react';
import {
  checkCloudKey,
  checkInferenceEndpoint,
  detectOllama,
  getCloudKeyStatus,
  resetInferenceSource,
  stageInferenceSource,
  startBackend,
  type CloudKeyCheck,
  type CloudKeyStatus,
  type EndpointCheck,
  type InferenceSource,
  type OllamaPresence,
} from '@/lib/api';
import {
  CLOUD_PROVIDER_OPTIONS,
  LOCAL_SERVERS,
  OLLAMA_DOWNLOAD_URL,
  cloudModelChoices,
  cloudModelLabel,
  cloudProviderOption,
  defaultOllamaModel,
  localServer,
  ollamaModelChoices,
  serverUrlProblem,
  urlAfterServerChange,
  type CloudProviderId,
  type LocalServer,
  type LocalServerId,
  type OllamaModelChoice,
  type ServerUrlProblem,
} from '@/lib/inference-sources';
import { formatDownloadSize } from '@/lib/format';
import type { Locale, Translate } from '@/lib/locale';
import { cn } from '@/lib/utils';
import { AppIcon } from '@/components/AppIcon';
import { openAboutLink } from '@/components/AboutHero';
import { SetupLanguageSelect } from '@/components/LanguageSelect';
import { ModelPicker } from '@/components/ModelPicker';
import { errorText } from '@/lib/error-text';

export type InferenceSetupStep = 'choose' | 'ollama' | 'custom' | 'cloud';
export type InferenceSetupAction = 'choose_ollama' | 'choose_custom' | 'choose_cloud' | 'back';
export type InferenceSourceSubmission = InferenceSource & { apiKey?: string };

/** Pure navigation state: merely inspecting a source can never start setup. */
export function inferenceSetupReducer(
  state: InferenceSetupStep,
  action: InferenceSetupAction,
): InferenceSetupStep {
  switch (action) {
    case 'choose_ollama':
      return 'ollama';
    case 'choose_custom':
      return 'custom';
    case 'choose_cloud':
      return 'cloud';
    case 'back':
      return 'choose';
    default:
      return state;
  }
}

/**
 * Persist first, start second. Dependency injection keeps the consent boundary
 * directly testable without a Tauri runtime.
 */
export async function persistAndStartInferenceSource(
  source: InferenceSourceSubmission,
  persist: (value: InferenceSourceSubmission) => Promise<void> = stageInferenceSource,
  start: () => Promise<void> = startBackend,
  rollback: () => Promise<void> = resetInferenceSource,
): Promise<void> {
  let persisted = false;
  try {
    await persist(source);
    persisted = true;
    await start();
  } catch (error) {
    if (persisted) {
      await rollback().catch(() => {});
    }
    throw error;
  }
}

/**
 * Run a connection check and confirm the choice only when it passes. Nothing
 * is saved or started for a server that does not answer or a rejected key.
 */
export async function verifyThenConfirm<C>(
  verify: () => Promise<C>,
  passes: (result: C) => boolean,
  confirm: () => void,
): Promise<C> {
  const result = await verify();
  if (passes(result)) confirm();
  return result;
}

export const endpointCheckPasses = (check: EndpointCheck) => check.status === 'ready';

/**
 * What the cloud step's main button does: check the key (and load the
 * provider's models), or, once the key checked out and a model is chosen,
 * save the choice. A rejected or unconfirmed key never saves from here.
 */
export function cloudSubmitAction(result: CloudKeyCheck | null, model: string): 'check' | 'confirm' | 'choose' {
  if (result?.status !== 'valid') return 'check';
  return model.trim() ? 'confirm' : 'choose';
}

/** Whether setup can start Ollama. `null` means the shell could not tell, so don't block. */
export function ollamaAvailable(presence: OllamaPresence | null | undefined): boolean {
  return presence === null || (!!presence && (presence.installed || presence.running));
}

export interface CheckMessage {
  tone: 'error' | 'caution';
  text: string;
}

export function serverUrlMessage(t: Translate, problem: ServerUrlProblem, server: LocalServer): string {
  return problem === 'alp_port'
    ? t('Port 8000 is ALP’s own server. Start {1} on another port, such as 8001.', { 1: server.name })
    : t('Enter an http:// or https:// address without a user name, query or fragment, such as {1}.', { 1: server.defaultUrl });
}

export function endpointCheckMessage(
  t: Translate,
  check: EndpointCheck,
  server: { url: string; name: string; model: string },
): CheckMessage | null {
  switch (check.status) {
    case 'ready':
      // Asked only for the list: a server without models needs one loaded first.
      return !server.model && !check.models.length
        ? { tone: 'caution', text: t('The server is running, but it lists no models. Load a model in {1}, then try again.', { 1: server.name }) }
        : null;
    case 'unreachable':
      return { tone: 'error', text: t('Couldn’t reach {1}. Make sure {2} is running and the URL is right.', { 1: server.url, 2: server.name }) };
    case 'unauthorized':
      return { tone: 'error', text: t('The server rejected the API key. Check the key, or leave it blank if the server doesn’t need one.') };
    case 'incompatible':
      return {
        tone: 'error',
        text: t('Something answered at this address, but not an OpenAI-compatible server (HTTP {1}). Check the URL and the port.', { 1: String(check.http_status) }),
      };
    case 'model_missing':
      return {
        tone: 'caution',
        text: check.models.length
          ? t('The server is running, but it doesn’t list {1}. Choose one of its models:', { 1: server.model })
          : t('The server is running, but it lists no models. Load a model in {1}, then try again.', { 1: server.name }),
      };
  }
}

export function cloudKeyCheckMessage(t: Translate, check: CloudKeyCheck, providerName: string): CheckMessage | null {
  switch (check.status) {
    case 'valid':
      return null;
    case 'invalid':
      return { tone: 'error', text: t('{1} rejected this API key. Check that you copied all of it, or create a new key.', { 1: providerName }) };
    case 'unreachable':
      return { tone: 'error', text: t('Couldn’t reach {1}. Check your internet connection, then try again.', { 1: providerName }) };
    case 'unverified':
      return {
        tone: 'caution',
        text: t('{1} answered with HTTP {2}, so ALP couldn’t confirm the key. You can continue, and ALP will use the key when you chat.', { 1: providerName, 2: String(check.http_status) }),
      };
  }
}

/** An Ollama model as the picker lists it: its name and what choosing it means. */
export function ollamaChoiceLabel(t: Translate, locale: Locale, choice: OllamaModelChoice): string {
  const size = choice.sizeGb ? formatDownloadSize(choice.sizeGb, locale, t) : '';
  const note = choice.recommended
    ? choice.installed
      ? t('recommended, already downloaded')
      : size
        ? t('recommended for this computer, {1} download', { 1: size })
        : t('recommended for this computer')
    : choice.installed
      ? t('already downloaded')
      : size
        ? t('{1} download', { 1: size })
        : '';
  return note ? `${choice.id} — ${note}` : choice.id;
}

/** What choosing `model` will download, under the Ollama model picker. */
export function ollamaDownloadNote(
  t: Translate,
  locale: Locale,
  model: string,
  choices: readonly OllamaModelChoice[],
): string {
  const id = model.trim();
  if (!id) return t('Choose a downloaded model or a recommended Qwen model, or type any model name from ollama.com.');
  const choice = choices.find((option) => option.id === id);
  if (choice?.installed) return t('{1} is already downloaded, so nothing else downloads.', { 1: id });
  if (choice?.sizeGb) {
    return t('ALP will download {1} ({2}) after it starts Ollama.', { 1: id, 2: formatDownloadSize(choice.sizeGb, locale, t) });
  }
  return t('ALP will download {1} after it starts Ollama.', { 1: id });
}

/**
 * The cloud model to keep after the provider lists its models: the one already
 * chosen if the list has it, else the list's first.
 */
export function modelAfterListing(current: string, models: readonly string[]): string {
  return models.includes(current) ? current : (models[0] ?? current);
}

/** The primary button on each setup step. */
const PRIMARY_BUTTON_CLASS =
  'flex w-full cursor-pointer items-center justify-center gap-2 rounded-full bg-tint px-4 py-3 text-sm font-semibold text-on-tint transition-colors hover:bg-tint-hover disabled:cursor-not-allowed disabled:opacity-50 disabled:hover:bg-tint motion-reduce:transition-none';

/** A secondary action next to a message. */
const SECONDARY_BUTTON_CLASS =
  'inline-flex cursor-pointer items-center gap-1.5 rounded-full border border-line-strong bg-elevated px-3.5 py-1.5 text-xs font-medium text-fg transition-colors hover:bg-fill-2 disabled:cursor-not-allowed disabled:opacity-50 motion-reduce:transition-none';

/** Form fields. Focus uses the global :focus-visible outline. */
const FIELD_CLASS =
  'mt-1.5 block h-9 w-full rounded-lg border border-line-strong bg-field px-3 text-sm font-normal text-fg placeholder:text-fg-3';

/** A radio input hidden inside a label that draws the choice; the label shows its focus. */
const RADIO_LABEL_CLASS =
  'cursor-pointer border transition-colors motion-reduce:transition-none has-checked:border-tint has-checked:bg-tint-soft has-focus-visible:outline-2 has-focus-visible:outline-offset-2 has-focus-visible:outline-focus-ring';

function SetupFrame({ children }: { children: ReactNode }) {
  const t = useTranslation();
  return (
    <div className="fixed inset-0 flex overflow-y-auto bg-canvas">
      {/* m-auto centres without clipping the top when the window is short. */}
      <main className="m-auto w-full max-w-lg px-6 py-8">
        <div className="mb-8 text-center">
          <AppIcon size={64} className="mx-auto mb-4" />
          <h1 className="mb-1 text-2xl font-bold text-fg">{t('Choose Your Inference Source')}</h1>
          <p className="text-sm text-balance text-fg-2">{t('Nothing is installed, started, or downloaded until you confirm a choice.')}</p>
          <SetupLanguageSelect />
        </div>
        <div className="rounded-2xl border border-line bg-fill-1 p-6">
          {children}
        </div>
      </main>
    </div>
  );
}

/** A link that opens in the system browser from the desktop app. */
function BrowserLink({ href, children, button = false }: { href: string; children: ReactNode; button?: boolean }) {
  const t = useTranslation();
  return (
    <a
      href={href}
      target="_blank"
      rel="noopener noreferrer"
      onClick={openAboutLink}
      className={button
        ? SECONDARY_BUTTON_CLASS
        : 'inline-flex items-center gap-1 rounded-sm text-xs font-medium text-tint hover:underline'}
    >
      {children}
      <ArrowUpRight aria-hidden="true" className="size-3.5 shrink-0 rtl:-scale-x-100" />
      <span className="sr-only"> {t('(opens in your browser)')}</span>
    </a>
  );
}

function SourceCard({
  icon: Icon,
  title,
  description,
  privacy,
  privacyIcon: PrivacyIcon,
  onChoose,
  footer,
}: {
  icon: LucideIcon;
  title: string;
  description: string;
  privacy: string;
  privacyIcon: LucideIcon;
  onChoose: () => void;
  footer?: ReactNode;
}) {
  return (
    <li className="rounded-xl border border-line bg-elevated transition-colors hover:border-line-strong motion-reduce:transition-none">
      <button type="button" onClick={onChoose} className="flex w-full cursor-pointer items-start gap-4 rounded-xl p-4 text-start">
        <span aria-hidden="true" className="flex size-10 shrink-0 items-center justify-center rounded-lg bg-tint-soft text-tint">
          <Icon size={20} />
        </span>
        <span className="min-w-0 flex-1">
          <span className="block text-sm font-semibold text-fg">{title}</span>
          <span className="mt-1 block text-xs leading-relaxed text-fg-2">{description}</span>
          <span className="mt-2 flex items-center gap-1.5 text-footnote text-fg-2">
            <PrivacyIcon size={12} aria-hidden="true" className="shrink-0" />
            {privacy}
          </span>
        </span>
        <ChevronRight size={18} aria-hidden="true" className="mt-2.5 shrink-0 text-fg-3 rtl:-scale-x-100" />
      </button>
      {footer && <div className="border-t border-line-subtle px-4 py-2.5">{footer}</div>}
    </li>
  );
}

/** What the chooser says about Ollama on this computer, with a download link while it is missing. */
function OllamaPresenceNote({ presence }: { presence: OllamaPresence | null | undefined }) {
  const t = useTranslation();
  if (presence && (presence.installed || presence.running)) {
    return (
      <p className="flex items-center gap-1.5 text-xs text-fg-2">
        <CircleCheck size={14} aria-hidden="true" className="shrink-0 text-positive" />
        {presence.running ? t('Ollama is already running on this computer.') : t('Ollama is installed on this computer.')}
      </p>
    );
  }
  return (
    <div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-1.5">
      <p className="flex items-center gap-1.5 text-xs text-fg-2">
        <Download size={14} aria-hidden="true" className="shrink-0" />
        {presence ? t('Ollama isn’t installed yet. It’s a free download.') : t('Needs Ollama, a free app from ollama.com.')}
      </p>
      <BrowserLink href={OLLAMA_DOWNLOAD_URL}>{t('Download Ollama')}</BrowserLink>
    </div>
  );
}

export function InferenceSourceChooser({
  onChoose,
  ollama,
}: {
  onChoose: (source: InferenceSource['kind']) => void;
  ollama?: OllamaPresence | null;
}) {
  const t = useTranslation();
  return (
    <SetupFrame>
      <ul aria-label={t('Inference sources')} className="flex flex-col gap-3">
        <SourceCard
          icon={Cpu}
          title={t('Local Ollama')}
          description={t('Run models on this computer. Requires a separate confirmation before Ollama starts or a model downloads.')}
          privacy={t('Private: everything stays on this computer')}
          privacyIcon={Lock}
          onChoose={() => onChoose('ollama')}
          footer={<OllamaPresenceNote presence={ollama} />}
        />
        <SourceCard
          icon={Server}
          title={t('OpenAI-compatible server')}
          description={t('Connect to LM Studio, vLLM, SGLang, llama.cpp, MLX, or another compatible endpoint. Ollama stays off.')}
          privacy={t('Private: runs on a server you choose')}
          privacyIcon={Lock}
          onChoose={() => onChoose('custom')}
        />
        <SourceCard
          icon={Cloud}
          title={t('Cloud provider')}
          description={t('Use Anthropic, OpenAI, Google Gemini, OpenRouter, DeepSeek and more with your own API key. No download needed.')}
          privacy={t('Your messages go to the provider you choose')}
          privacyIcon={Globe}
          onChoose={() => onChoose('cloud')}
        />
      </ul>
    </SetupFrame>
  );
}

/** `label` is already translated: "Back" or "Cancel". */
function BackButton({ onClick, label, disabled = false }: { onClick: () => void; label: string; disabled?: boolean }) {
  return (
    <button
      type="button"
      onClick={onClick}
      disabled={disabled}
      className="mb-5 flex cursor-pointer items-center gap-1.5 rounded-md text-sm text-fg-2 hover:text-fg disabled:cursor-not-allowed disabled:opacity-50"
    >
      <ArrowLeft size={15} aria-hidden="true" className="rtl:-scale-x-100" />
      {label}
    </button>
  );
}

export function InferenceRecoveryButton({
  recovering,
  onChange,
}: {
  recovering: boolean;
  onChange: () => void;
}) {
  const t = useTranslation();
  return (
    <button
      type="button"
      onClick={onChange}
      disabled={recovering}
      className="mt-4 w-full cursor-pointer rounded-full border border-line bg-elevated px-4 py-2.5 text-sm font-medium text-fg-2 transition-colors hover:bg-fill-1 hover:text-fg disabled:cursor-not-allowed disabled:opacity-60 motion-reduce:transition-none"
    >
      {recovering ? t('Stopping Setup…') : t('Change Inference Source')}
    </button>
  );
}

export function OllamaConsent({
  onBack,
  onConfirm,
  onRecheck,
  busy = false,
  error = '',
  presence,
  checking = false,
  model = '',
  onModelChange,
}: {
  onBack: () => void;
  onConfirm: () => void;
  onRecheck?: () => void;
  busy?: boolean;
  error?: string;
  /** What the shell found: `undefined` while it looks, `null` when it cannot tell. */
  presence?: OllamaPresence | null;
  checking?: boolean;
  /** The model to start with; the picker shows once Ollama is found. */
  model?: string;
  onModelChange?: (model: string) => void;
}) {
  const t = useTranslation();
  const locale = useLocale();
  const looking = presence === undefined;
  const available = !looking && ollamaAvailable(presence);
  const choices = ollamaModelChoices(presence);
  const picking = available && !!onModelChange;
  return (
    <SetupFrame>
      <BackButton onClick={onBack} label={t('Back')} disabled={busy} />
      <div className="mb-5 flex items-start gap-3">
        <Download size={22} aria-hidden="true" className="mt-0.5 shrink-0 text-fg-2" />
        <div>
          <h2 className="mb-1 text-base font-semibold text-fg">{t('Allow Local Model Setup?')}</h2>
          <p className="text-sm leading-relaxed text-fg-2">
            {t('ALP will start Ollama and may download one model selected for this computer. Model downloads can use several gigabytes of disk space and network data.')}
          </p>
        </div>
      </div>

      <div role="status" className="mb-5">
        {looking ? (
          <p className="flex items-center gap-2 text-xs text-fg-2">
            <Loader2 size={14} aria-hidden="true" className="animate-spin" />
            {t('Looking for Ollama on this computer…')}
          </p>
        ) : available ? (
          presence && (
            <p className="flex items-center gap-2 text-xs text-fg-2">
              <CircleCheck size={16} aria-hidden="true" className="shrink-0 text-positive" />
              {presence.running ? t('Ollama is already running on this computer.') : t('Ollama is installed on this computer.')}
            </p>
          )
        ) : (
          <div className="rounded-lg border border-caution/30 bg-caution/10 p-3.5">
            <p className="flex items-center gap-2 text-sm font-medium text-fg">
              <TriangleAlert size={16} aria-hidden="true" className="shrink-0 text-caution" />
              {t('Ollama isn’t installed')}
            </p>
            <p className="mt-1 text-xs leading-relaxed text-fg-2">
              {t('Ollama is the free app that runs models on your computer. Download and install it, open it once, then choose Check Again.')}
            </p>
            <div className="mt-3 flex flex-wrap gap-2">
              <BrowserLink href={OLLAMA_DOWNLOAD_URL} button>{t('Download Ollama')}</BrowserLink>
              {onRecheck && (
                <button type="button" onClick={onRecheck} disabled={checking} className={SECONDARY_BUTTON_CLASS}>
                  <RefreshCw size={13} aria-hidden="true" className={cn(checking && 'animate-spin motion-reduce:animate-none')} />
                  {checking ? t('Checking…') : t('Check Again')}
                </button>
              )}
            </div>
          </div>
        )}
      </div>

      {picking && (
        <div className="mb-5">
          <label htmlFor="ollama-model" className="text-xs font-medium text-fg-2">{t('Model')}</label>
          <ModelPicker
            id="ollama-model"
            label={t('Model')}
            options={choices.map((choice) => ({ id: choice.id, label: ollamaChoiceLabel(t, locale, choice) }))}
            value={model}
            onChange={onModelChange}
            disabled={busy}
            placeholder="qwen3.5:9b"
            describedBy="ollama-model-note"
            selectClassName={FIELD_CLASS}
            inputClassName={FIELD_CLASS}
          />
          <p id="ollama-model-note" className="mt-1.5 text-footnote text-fg-2">
            {ollamaDownloadNote(t, locale, model, choices)}
          </p>
        </div>
      )}

      <div className="mb-5 flex items-start gap-2.5 rounded-lg bg-elevated px-3.5 py-3 text-xs text-fg-2">
        <ShieldCheck size={16} aria-hidden="true" className="shrink-0 text-positive" />
        {t('Going back leaves Ollama stopped and does not save this choice.')}
      </div>
      {error && (
        <SetupError message={error} hint={t('Try again, or go back and connect to another server instead.')} />
      )}
      <button
        type="button"
        onClick={onConfirm}
        disabled={busy || !available || (picking && !model.trim())}
        className={PRIMARY_BUTTON_CLASS}
      >
        {busy && <Loader2 size={16} aria-hidden="true" className="animate-spin" />}
        {busy ? t('Starting Local Setup…') : t('Use Ollama and Continue')}
      </button>
    </SetupFrame>
  );
}

/** What went wrong (the backend's message) and what to do next. */
function SetupError({ message, hint }: { message: string; hint: string }) {
  return (
    <div
      role="alert"
      className="mb-4 rounded-lg border border-danger/20 bg-danger/10 px-3.5 py-3 text-sm text-danger"
    >
      <p className="select-text wrap-anywhere">{message}</p>
      <p className="mt-1 text-xs">{hint}</p>
    </div>
  );
}

/** The outcome of a connection check: an error, or a caution with a way forward. */
function CheckNotice({ message, children }: { message: CheckMessage; children?: ReactNode }) {
  const error = message.tone === 'error';
  return (
    <div
      role={error ? 'alert' : 'status'}
      className={cn(
        'rounded-lg border px-3.5 py-3 text-sm',
        error ? 'border-danger/20 bg-danger/10 text-danger' : 'border-caution/30 bg-caution/10 text-fg',
      )}
    >
      <p className="flex items-start gap-2 select-text wrap-anywhere">
        {!error && <TriangleAlert size={16} aria-hidden="true" className="mt-0.5 shrink-0 text-caution" />}
        <span>{message.text}</span>
      </p>
      {children}
    </div>
  );
}

function SubmitButton({ busy, checking, idle, checkingLabel }: { busy: boolean; checking: boolean; idle: string; checkingLabel: string }) {
  const t = useTranslation();
  const working = busy || checking;
  return (
    <button type="submit" disabled={working} className={PRIMARY_BUTTON_CLASS}>
      {working && <Loader2 size={16} aria-hidden="true" className="animate-spin" />}
      {checking ? checkingLabel : busy ? t('Connecting…') : idle}
    </button>
  );
}

export function CustomEndpointSetup({
  onCancel,
  onConfirm,
  busy = false,
  error = '',
  check = checkInferenceEndpoint,
}: {
  onCancel: () => void;
  onConfirm: (source: InferenceSourceSubmission) => void;
  busy?: boolean;
  error?: string;
  check?: typeof checkInferenceEndpoint;
}) {
  const t = useTranslation();
  const [engine, setEngine] = useState<LocalServerId>('lmstudio');
  const [host, setHost] = useState(localServer('lmstudio').defaultUrl);
  const [model, setModel] = useState('');
  const [apiKey, setApiKey] = useState('');
  const [checking, setChecking] = useState(false);
  const [result, setResult] = useState<EndpointCheck | null>(null);
  const [problem, setProblem] = useState('');
  /** What the server listed, or null until it has been asked. */
  const [serverModels, setServerModels] = useState<string[] | null>(null);
  /** The last check only listed models; no model was named. */
  const [listing, setListing] = useState(false);
  const server = localServer(engine);
  const working = busy || checking;

  const edited = () => {
    setResult(null);
    setProblem('');
  };

  /** A different server, server type or key: its old model list no longer applies. */
  const serverEdited = () => {
    edited();
    setServerModels(null);
  };

  const submission = (modelId: string): InferenceSourceSubmission => ({
    kind: 'custom',
    host: host.trim(),
    model: modelId.trim(),
    engine,
    apiKey: apiKey.trim() || undefined,
  });

  /** Checks the server, with `modelId` to connect or without it to list its models. */
  const run = async (modelId: string) => {
    const urlProblem = serverUrlProblem(host);
    if (urlProblem) {
      setResult(null);
      setProblem(serverUrlMessage(t, urlProblem, server));
      return;
    }
    const source = submission(modelId);
    const onlyList = !source.model;
    setChecking(true);
    edited();
    setListing(onlyList);
    try {
      const outcome = onlyList
        ? await check(source.host ?? '', null, source.apiKey)
        : await verifyThenConfirm(
          () => check(source.host ?? '', source.model ?? '', source.apiKey),
          endpointCheckPasses,
          () => onConfirm(source),
        );
      if (outcome.status === 'ready' || outcome.status === 'model_missing') {
        setServerModels(outcome.models);
        if (onlyList && outcome.models.length) setModel(outcome.models[0]);
      }
      setResult(outcome);
    } catch (err) {
      setProblem(errorText(err, t));
    } finally {
      setChecking(false);
    }
  };

  const connect = (modelId: string) => run(modelId);

  const submit = (event: FormEvent) => {
    event.preventDefault();
    void run(model);
  };

  const notice = result && endpointCheckMessage(t, result, {
    url: host.trim(),
    name: server.name,
    model: listing ? '' : model.trim(),
  });
  const listed = listing && result?.status === 'ready' && result.models.length > 0;

  return (
    <SetupFrame>
      <BackButton onClick={onCancel} label={t('Cancel')} disabled={working} />
      <form onSubmit={submit} aria-labelledby="custom-endpoint-title" className="flex flex-col gap-4">
        <div>
          <h2 id="custom-endpoint-title" className="mb-1 text-base font-semibold text-fg">{t('Connect Your Server')}</h2>
          <p className="text-xs leading-relaxed text-fg-2">
            {t('ALP checks that the server answers before it saves anything. Ollama stays off and downloads nothing.')}
          </p>
        </div>

        <fieldset disabled={working}>
          <legend className="text-xs font-medium text-fg-2">{t('Server type')}</legend>
          <div className="mt-1.5 flex flex-wrap gap-1.5">
            {LOCAL_SERVERS.map((option) => (
              <label
                key={option.id}
                className={cn(RADIO_LABEL_CLASS, 'rounded-full border-line-strong bg-elevated px-3 py-1.5 text-xs font-medium text-fg hover:bg-fill-2')}
              >
                <input
                  type="radio"
                  name="custom-server-type"
                  value={option.id}
                  checked={engine === option.id}
                  onChange={() => {
                    setEngine(option.id);
                    setHost((current) => urlAfterServerChange(option.id, current));
                    serverEdited();
                  }}
                  className="sr-only"
                />
                {option.name}
              </label>
            ))}
          </div>
        </fieldset>

        <section aria-label={server.name} className="rounded-lg border border-line bg-elevated px-3.5 py-3">
          <p className="text-xs leading-relaxed text-fg-2">{server.summary(t)}</p>
          {server.startCommand && (
            <p className="mt-2 text-xs text-fg-2">
              {t('Start it with:')}{' '}
              <code dir="ltr" className="rounded bg-fill-2 px-1.5 py-0.5 font-mono text-footnote text-fg select-all">{server.startCommand}</code>
            </p>
          )}
          <p className="mt-2.5">
            <BrowserLink href={server.getUrl}>{t('Get {1}', { 1: server.name })}</BrowserLink>
          </p>
        </section>

        <label className="text-xs font-medium text-fg-2">{t('Server URL')}<input
            aria-label={t('Server URL')}
            type="url"
            required
            dir="ltr"
            value={host}
            disabled={working}
            onChange={(event) => {
              setHost(event.target.value);
              serverEdited();
            }}
            placeholder={server.defaultUrl}
            autoCapitalize="off"
            spellCheck={false}
            className={FIELD_CLASS}
          />
        </label>
        <div>
          <label htmlFor="custom-model" className="text-xs font-medium text-fg-2">{t('Model ID')}</label>
          <ModelPicker
            id="custom-model"
            label={t('Model ID')}
            options={(serverModels ?? []).map((id) => ({ id, label: id }))}
            value={model}
            onChange={(next) => {
              setModel(next);
              edited();
            }}
            disabled={working}
            placeholder={t('Leave blank to list the server’s models')}
            describedBy={listed ? 'custom-model-note' : undefined}
            selectClassName={FIELD_CLASS}
            inputClassName={FIELD_CLASS}
          />
          {listed && (
            <p id="custom-model-note" role="status" className="mt-1.5 text-footnote text-fg-2">
              {t.plural(serverModels?.length ?? 0, 'The server offers {1} model. Choose one, then connect.', 'The server offers {1} models. Choose one, then connect.')}
            </p>
          )}
        </div>
        <label className="text-xs font-medium text-fg-2">{t('API key (optional)')}<input
            type="password"
            value={apiKey}
            disabled={working}
            onChange={(event) => {
              setApiKey(event.target.value);
              serverEdited();
            }}
            placeholder={t('Leave blank if none')}
            autoComplete="off"
            spellCheck={false}
            className={FIELD_CLASS}
          />
        </label>

        {problem && (
          <CheckNotice message={{ tone: 'error', text: problem }} />
        )}
        {notice && (
          <CheckNotice message={notice}>
            {result?.status === 'model_missing' && (
              <>
                {result.models.length > 0 && (
                  <ul aria-label={t('Models on this server')} className="mt-2.5 flex flex-wrap gap-1.5">
                    {result.models.slice(0, 12).map((id) => (
                      <li key={id}>
                        <button
                          type="button"
                          disabled={working}
                          onClick={() => {
                            setModel(id);
                            void connect(id);
                          }}
                          className="cursor-pointer rounded-full border border-line-strong bg-elevated px-2.5 py-1 font-mono text-footnote text-fg hover:bg-fill-2 disabled:cursor-not-allowed disabled:opacity-50"
                        >
                          {id}
                        </button>
                      </li>
                    ))}
                  </ul>
                )}
                <button
                  type="button"
                  disabled={working}
                  onClick={() => onConfirm(submission(model))}
                  className={cn(SECONDARY_BUTTON_CLASS, 'mt-3')}
                >
                  {t('Use {1} Anyway', { 1: model.trim() })}
                </button>
              </>
            )}
          </CheckNotice>
        )}
        {error && (
          <SetupError
            message={error}
            hint={t('Check that the server is running and that the URL and model ID are right, then try again.')}
          />
        )}
        <SubmitButton
          busy={busy}
          checking={checking}
          idle={model.trim() ? t('Check and Connect') : t('Find Models')}
          checkingLabel={t('Checking the connection…')}
        />
      </form>
    </SetupFrame>
  );
}

export function CloudProviderSetup({
  onCancel,
  onConfirm,
  busy = false,
  error = '',
  savedKeys = {},
  check = checkCloudKey,
}: {
  onCancel: () => void;
  onConfirm: (source: InferenceSourceSubmission) => void;
  busy?: boolean;
  error?: string;
  /** Which provider keys the keychain already holds. */
  savedKeys?: CloudKeyStatus;
  check?: typeof checkCloudKey;
}) {
  const t = useTranslation();
  const [providerId, setProviderId] = useState<CloudProviderId>('anthropic');
  const provider = cloudProviderOption(providerId) ?? CLOUD_PROVIDER_OPTIONS[0];
  const [model, setModel] = useState(provider.models[0]);
  const [apiKey, setApiKey] = useState('');
  const [checking, setChecking] = useState(false);
  const [result, setResult] = useState<CloudKeyCheck | null>(null);
  const [problem, setProblem] = useState('');
  const working = busy || checking;
  const keySaved = !!savedKeys[provider.keyName];
  // The model list shows once the key is checked: the provider's own list,
  // or the built-in one when it gave none or could not confirm the key.
  const keyChecked = result?.status === 'valid' || result?.status === 'unverified';
  const choices = cloudModelChoices(provider, result?.status === 'valid' ? result.models : null);

  const edited = () => {
    setResult(null);
    setProblem('');
  };

  const source = (): InferenceSourceSubmission & { model: string } => ({
    kind: 'cloud',
    provider: provider.id,
    model,
    apiKey: apiKey.trim() || undefined,
  });

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    const submission = source();
    const action = cloudSubmitAction(result, submission.model);
    if (action === 'confirm') onConfirm({ ...submission, model: submission.model.trim() });
    if (action === 'choose') setProblem(t('Choose a model, or type its ID.'));
    if (action !== 'check') return;
    if (!submission.apiKey && !keySaved) {
      setProblem(t('Paste your {1} API key.', { 1: provider.name }));
      return;
    }
    setChecking(true);
    edited();
    try {
      const outcome = await check(provider.id, submission.apiKey);
      if (outcome.status === 'valid' || outcome.status === 'unverified') {
        const listed = cloudModelChoices(provider, outcome.status === 'valid' ? outcome.models : null);
        setModel((current) => modelAfterListing(current, listed.models));
      }
      setResult(outcome);
    } catch (err) {
      setProblem(errorText(err, t));
    } finally {
      setChecking(false);
    }
  };

  const notice = result && cloudKeyCheckMessage(t, result, provider.name);

  return (
    <SetupFrame>
      <BackButton onClick={onCancel} label={t('Cancel')} disabled={working} />
      <form onSubmit={(event) => void submit(event)} aria-labelledby="cloud-provider-title" className="flex flex-col gap-4">
        <div>
          <h2 id="cloud-provider-title" className="mb-1 text-base font-semibold text-fg">{t('Connect a Cloud Provider')}</h2>
          <p className="text-xs leading-relaxed text-fg-2">
            {t('Your messages, and any files you share in a chat, go to the provider you choose. ALP keeps the API key in your system keychain.')}
          </p>
        </div>

        <fieldset disabled={working}>
          <legend className="text-xs font-medium text-fg-2">{t('Provider')}</legend>
          <div className="mt-1.5 grid grid-cols-1 gap-2 min-[420px]:grid-cols-2">
            {CLOUD_PROVIDER_OPTIONS.map((option) => (
              <label
                key={option.id}
                className={cn(RADIO_LABEL_CLASS, 'flex items-start justify-between gap-2 rounded-lg border-line bg-elevated px-3 py-2.5 hover:border-line-strong')}
              >
                <input
                  type="radio"
                  name="cloud-provider"
                  value={option.id}
                  checked={providerId === option.id}
                  onChange={() => {
                    setProviderId(option.id);
                    setModel(option.models[0]);
                    setApiKey('');
                    edited();
                  }}
                  className="peer sr-only"
                />
                <span className="min-w-0">
                  <span className="block text-sm font-medium text-fg">{option.name}</span>
                  <span className="block text-footnote text-fg-2">{option.summary(t)}</span>
                </span>
                <CircleCheck size={16} aria-hidden="true" className="mt-0.5 hidden shrink-0 text-tint peer-checked:block" />
              </label>
            ))}
          </div>
        </fieldset>

        <div>
          <label className="text-xs font-medium text-fg-2">{t('{1} API key', { 1: provider.name })}<input
              type="password"
              value={apiKey}
              disabled={working}
              required={!keySaved}
              onChange={(event) => {
                setApiKey(event.target.value);
                edited();
              }}
              placeholder={keySaved ? t('Saved in your keychain') : provider.keyPlaceholder}
              autoComplete="off"
              spellCheck={false}
              dir="ltr"
              className={FIELD_CLASS}
            />
          </label>
          <div className="mt-1.5 flex flex-wrap items-center justify-between gap-x-3 gap-y-1">
            <p className="flex items-center gap-1.5 text-footnote text-fg-2">
              <KeyRound size={12} aria-hidden="true" className="shrink-0" />
              {keySaved
                ? t('A key is already saved. Leave this blank to keep using it.')
                : t('Create a key in your {1} account.', { 1: provider.name })}
            </p>
            <BrowserLink href={provider.keyUrl}>{t('Get an API Key')}</BrowserLink>
          </div>
        </div>

        {keyChecked ? (
          <div>
            <label htmlFor="cloud-model" className="text-xs font-medium text-fg-2">{t('Model')}</label>
            <ModelPicker
              id="cloud-model"
              label={t('Model')}
              options={choices.models.map((id) => ({ id, label: cloudModelLabel(id) }))}
              value={model}
              onChange={(next) => {
                setModel(next);
                setProblem('');
              }}
              disabled={working}
              placeholder={provider.models[0]}
              describedBy="cloud-model-note"
              selectClassName={FIELD_CLASS}
              inputClassName={FIELD_CLASS}
            />
            <p id="cloud-model-note" className="mt-1.5 text-footnote text-fg-2">
              {choices.source === 'live'
                ? t('The models {1} offers with this key.', { 1: provider.name })
                : t('{1} didn’t list its models, so these are ALP’s suggestions.', { 1: provider.name })}
            </p>
          </div>
        ) : (
          <p className="text-footnote text-fg-2">
            {t('After ALP checks the key, choose from {1}’s current models.', { 1: provider.name })}
          </p>
        )}

        {problem && <CheckNotice message={{ tone: 'error', text: problem }} />}
        {notice && (
          <CheckNotice message={notice}>
            {result?.status === 'unverified' && (
              <button
                type="button"
                disabled={working || !model.trim()}
                onClick={() => onConfirm({ ...source(), model: model.trim() })}
                className={cn(SECONDARY_BUTTON_CLASS, 'mt-3')}
              >
                {t('Continue Anyway')}
              </button>
            )}
          </CheckNotice>
        )}
        {error && (
          <SetupError
            message={error}
            hint={t('Check the provider and API key, then try again.')}
          />
        )}
        <SubmitButton
          busy={busy}
          checking={checking}
          idle={result?.status === 'valid' ? t('Continue') : t('Verify Key')}
          checkingLabel={t('Verifying the key…')}
        />
      </form>
    </SetupFrame>
  );
}

/** Looks for Ollama on mount and on request; `undefined` while it looks. */
function useOllamaPresence() {
  const [presence, setPresence] = useState<OllamaPresence | null | undefined>(undefined);
  const [checking, setChecking] = useState(false);
  const refresh = useCallback(async () => {
    setChecking(true);
    setPresence(await detectOllama());
    setChecking(false);
  }, []);
  useEffect(() => {
    void refresh();
  }, [refresh]);
  return { presence, checking, refresh };
}

function useSavedCloudKeys(): CloudKeyStatus {
  const [saved, setSaved] = useState<CloudKeyStatus>({});
  useEffect(() => {
    getCloudKeyStatus().then(setSaved).catch(() => {});
  }, []);
  return saved;
}

export function InferenceSourceSetup({
  onStarted,
  initialStep = 'choose',
}: {
  onStarted: (kind: InferenceSource['kind']) => void;
  initialStep?: InferenceSetupStep;
}) {
  const t = useTranslation();
  const [step, dispatch] = useReducer(inferenceSetupReducer, initialStep);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const ollama = useOllamaPresence();
  const savedKeys = useSavedCloudKeys();
  // null until the person picks a model: then the default follows what
  // Ollama reports, so it lands on a downloaded model when there is one.
  const [ollamaModel, setOllamaModel] = useState<string | null>(null);
  const chosenOllamaModel = ollamaModel ?? defaultOllamaModel(ollama.presence);

  const navigate = (action: InferenceSetupAction) => {
    setError('');
    dispatch(action);
  };

  const begin = async (source: InferenceSourceSubmission) => {
    setBusy(true);
    setError('');
    try {
      await persistAndStartInferenceSource(source);
      onStarted(source.kind);
    } catch (err) {
      setError(errorText(err, t));
      setBusy(false);
    }
  };

  if (step === 'ollama') {
    return (
      <OllamaConsent
        busy={busy}
        error={error}
        presence={ollama.presence}
        checking={ollama.checking}
        onRecheck={() => void ollama.refresh()}
        onBack={() => navigate('back')}
        model={chosenOllamaModel}
        onModelChange={setOllamaModel}
        onConfirm={() => void begin({ kind: 'ollama', model: chosenOllamaModel.trim() })}
      />
    );
  }
  if (step === 'custom') {
    return (
      <CustomEndpointSetup
        busy={busy}
        error={error}
        onCancel={() => navigate('back')}
        onConfirm={(source) => void begin(source)}
      />
    );
  }
  if (step === 'cloud') {
    return (
      <CloudProviderSetup
        busy={busy}
        error={error}
        savedKeys={savedKeys}
        onCancel={() => navigate('back')}
        onConfirm={(source) => void begin(source)}
      />
    );
  }
  return (
    <InferenceSourceChooser
      ollama={ollama.presence}
      onChoose={(source) => navigate(`choose_${source}`)}
    />
  );
}

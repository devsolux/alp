import { useTranslation } from '@/lib/i18n';
import { useReducer, useState, type FormEvent } from 'react';
import { ArrowLeft, Cpu, Download, Loader2, Server, ShieldCheck } from 'lucide-react';
import {
  resetInferenceSource,
  stageInferenceSource,
  startBackend,
  type InferenceSource,
} from '../lib/api';
import { AppIcon } from '@/components/AppIcon';
import { SetupLanguageSelect } from '@/components/LanguageSelect';

export type InferenceSetupStep = 'choose' | 'ollama' | 'custom';
export type InferenceSetupAction = 'choose_ollama' | 'choose_custom' | 'back';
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

/** The primary button on each setup step. */
const PRIMARY_BUTTON_CLASS =
  'flex w-full cursor-pointer items-center justify-center gap-2 rounded-xl bg-tint px-4 py-3 text-sm font-semibold text-on-tint transition-colors hover:bg-tint-hover disabled:cursor-not-allowed disabled:opacity-50 disabled:hover:bg-tint motion-reduce:transition-none';

/** Form fields. Focus uses the global :focus-visible outline. */
const FIELD_CLASS =
  'mt-1.5 block h-9 w-full rounded-lg border border-line-strong bg-field px-3 text-sm font-normal text-fg placeholder:text-fg-3';

function SetupFrame({ children }: { children: React.ReactNode }) {
  const t = useTranslation();
  return (
    <div className="fixed inset-0 flex overflow-y-auto bg-canvas">
      {/* m-auto centres without clipping the top when the window is short. */}
      <main className="m-auto w-full max-w-lg px-6 py-8">
        <div className="mb-8 text-center">
          <AppIcon size={64} className="mx-auto mb-4" />
          <h1 className="mb-1 text-2xl font-bold text-fg">{t('Choose Your Inference Source')}</h1>
          <p className="text-sm text-fg-2">{t('Nothing is installed, started, or downloaded until you confirm a choice.')}</p>
          <SetupLanguageSelect />
        </div>
        <div className="rounded-2xl border border-line bg-fill-1 p-6">
          {children}
        </div>
      </main>
    </div>
  );
}

const CHOICE_CLASS =
  'flex w-full cursor-pointer items-start gap-4 rounded-xl border border-line bg-elevated p-4 text-start transition-colors hover:border-line-strong hover:bg-fill-1 motion-reduce:transition-none';

export function InferenceSourceChooser({
  onChoose,
}: {
  onChoose: (source: 'ollama' | 'custom') => void;
}) {
  const t = useTranslation();
  return (
    <SetupFrame>
      <div className="flex flex-col gap-3">
        <button type="button" onClick={() => onChoose('ollama')} className={CHOICE_CLASS}>
          <Cpu size={22} aria-hidden="true" className="mt-0.5 shrink-0 text-fg-2" />
          <span>
            <span className="block text-sm font-semibold text-fg">{t('Local Ollama')}</span>
            <span className="mt-1 block text-xs text-fg-2">
              {t('Run models on this computer. Requires a separate confirmation before Ollama starts or a model downloads.')}
            </span>
          </span>
        </button>
        <button type="button" onClick={() => onChoose('custom')} className={CHOICE_CLASS}>
          <Server size={22} aria-hidden="true" className="mt-0.5 shrink-0 text-fg-2" />
          <span>
            <span className="block text-sm font-semibold text-fg">{t('OpenAI-compatible server')}</span>
            <span className="mt-1 block text-xs text-fg-2">
              {t('Connect to LM Studio, vLLM, SGLang, llama.cpp, MLX, or another compatible endpoint. Ollama stays off.')}
            </span>
          </span>
        </button>
      </div>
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
      className="mt-4 w-full cursor-pointer rounded-xl border border-line bg-elevated px-4 py-2.5 text-sm font-medium text-fg-2 transition-colors hover:bg-fill-1 hover:text-fg disabled:cursor-not-allowed disabled:opacity-60 motion-reduce:transition-none"
    >
      {recovering ? t('Stopping Setup…') : t('Change Inference Source')}
    </button>
  );
}

export function OllamaConsent({
  onBack,
  onConfirm,
  busy = false,
  error = '',
}: {
  onBack: () => void;
  onConfirm: () => void;
  busy?: boolean;
  error?: string;
}) {
  const t = useTranslation();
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
        disabled={busy}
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

export function CustomEndpointSetup({
  onCancel,
  onConfirm,
  busy = false,
  error = '',
}: {
  onCancel: () => void;
  onConfirm: (source: InferenceSourceSubmission) => void;
  busy?: boolean;
  error?: string;
}) {
  const t = useTranslation();
  const [host, setHost] = useState('http://localhost:1234/v1');
  const [model, setModel] = useState('');
  const [engine, setEngine] = useState('lmstudio');
  const [apiKey, setApiKey] = useState('');

  const submit = (event: FormEvent) => {
    event.preventDefault();
    onConfirm({
      kind: 'custom',
      host: host.trim(),
      model: model.trim(),
      engine,
      apiKey: apiKey.trim() || undefined,
    });
  };

  return (
    <SetupFrame>
      <BackButton onClick={onCancel} label={t('Cancel')} disabled={busy} />
      <form onSubmit={submit} aria-labelledby="custom-endpoint-title" className="flex flex-col gap-4">
        <div>
          <h2 id="custom-endpoint-title" className="mb-1 text-base font-semibold text-fg">{t('Connect Your Server')}</h2>
          <p className="text-xs text-fg-2">
            {t('ALP will connect only after you submit this form. Ollama will not start or download models.')}
          </p>
        </div>
        <label className="text-xs font-medium text-fg-2">{t('Server URL')}<input
            aria-label={t('Server URL')}
            type="url"
            required
            value={host}
            onChange={(event) => setHost(event.target.value)}
            autoCapitalize="off"
            spellCheck={false}
            className={FIELD_CLASS}
          />
        </label>
        <label className="text-xs font-medium text-fg-2">{t('Model ID')}<input
            aria-label={t('Model ID')}
            type="text"
            required
            value={model}
            onChange={(event) => setModel(event.target.value)}
            placeholder="qwen2.5-7b-instruct"
            autoCapitalize="off"
            spellCheck={false}
            className={FIELD_CLASS}
          />
        </label>
        <label className="text-xs font-medium text-fg-2">{t('Server type')}<select
            value={engine}
            onChange={(event) => setEngine(event.target.value)}
            className={`${FIELD_CLASS} cursor-pointer`}
          >
            <option value="lmstudio">LM Studio</option>
            <option value="vllm">vLLM</option>
            <option value="sglang">SGLang</option>
            <option value="llamacpp">llama.cpp</option>
            <option value="mlx">MLX</option>
          </select>
        </label>
        <label className="text-xs font-medium text-fg-2">{t('API key (optional)')}<input
            type="password"
            value={apiKey}
            onChange={(event) => setApiKey(event.target.value)}
            autoComplete="off"
            spellCheck={false}
            className={FIELD_CLASS}
          />
        </label>
        {error && (
          <SetupError
            message={error}
            hint={t('Check that the server is running and that the URL and model ID are right, then try again.')}
          />
        )}
        <button
          type="submit"
          disabled={busy || !host.trim() || !model.trim()}
          className={PRIMARY_BUTTON_CLASS}
        >
          {busy && <Loader2 size={16} aria-hidden="true" className="animate-spin" />}
          {busy ? t('Connecting…') : t('Save and Connect')}
        </button>
      </form>
    </SetupFrame>
  );
}

export function InferenceSourceSetup({ onStarted }: { onStarted: () => void }) {
  const [step, dispatch] = useReducer(inferenceSetupReducer, 'choose');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  const begin = async (source: InferenceSourceSubmission) => {
    setBusy(true);
    setError('');
    try {
      await persistAndStartInferenceSource(source);
      onStarted();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
      setBusy(false);
    }
  };

  if (step === 'ollama') {
    return (
      <OllamaConsent
        busy={busy}
        error={error}
        onBack={() => dispatch('back')}
        onConfirm={() => void begin({ kind: 'ollama' })}
      />
    );
  }
  if (step === 'custom') {
    return (
      <CustomEndpointSetup
        busy={busy}
        error={error}
        onCancel={() => dispatch('back')}
        onConfirm={(source) => void begin(source)}
      />
    );
  }
  return (
    <InferenceSourceChooser
      onChoose={(source) => dispatch(source === 'ollama' ? 'choose_ollama' : 'choose_custom')}
    />
  );
}

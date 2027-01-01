import { useTranslation } from '@/lib/i18n';
import { useState, useEffect, useCallback, useRef } from 'react';
import { ArrowUpRight, Loader2, CheckCircle2, XCircle, Cloud, Cpu, RefreshCw, Server, Database } from 'lucide-react';
import {
  getSetupStatus,
  getInferenceSource,
  fetchRecommendedModel,
  loadAvailableModels,
  resetInferenceSource,
  startBackend,
  type InferenceSource,
  type SetupStatus,
} from '../lib/api';
import { useAppStore } from '../lib/store';
import { activeModelList } from '../lib/active-models';
import { cloudProviderOption, OLLAMA_DOWNLOAD_URL } from '@/lib/inference-sources';
import type { Translate } from '@/lib/locale';
import { InferenceRecoveryButton, InferenceSourceSetup, type InferenceSetupStep } from './InferenceSourceSetup';
import { AppIcon } from '@/components/AppIcon';
import { ExternalLink } from '@/components/ExternalLink';
import { SetupLanguageSelect } from '@/components/LanguageSelect';
import { errorText } from '@/lib/error-text';

const STEPS = [
  { key: 'ollama_ready', label: 'Inference Engine', icon: Cpu, detail: 'Starting Ollama…' },
  { key: 'model_ready', label: 'AI Model', icon: Database, detail: 'Loading the model…' },
  { key: 'server_ready', label: 'API Server', icon: Server, detail: 'Starting the server…' },
] as const;

const CUSTOM_STEPS = [
  { key: 'ollama_ready', label: 'Inference Engine', icon: Cpu, detail: 'Connecting to your server…' },
  { key: 'model_ready', label: 'Endpoint', icon: Database, detail: 'Checking the endpoint…' },
  { key: 'server_ready', label: 'API Server', icon: Server, detail: 'Starting the server…' },
] as const;

const CLOUD_STEPS = [
  { key: 'ollama_ready', label: 'Cloud Provider', icon: Cloud, detail: 'Connecting to your provider…' },
  { key: 'model_ready', label: 'AI Model', icon: Database, detail: 'Checking the API key…' },
  { key: 'server_ready', label: 'API Server', icon: Server, detail: 'Starting the server…' },
] as const;

type StepKey = (typeof STEPS)[number]['key'];
type SetupSource = SetupStatus['source'];

export function setupSteps(source: SetupSource) {
  return source === 'custom' ? CUSTOM_STEPS : source === 'cloud' ? CLOUD_STEPS : STEPS;
}

/** A provider id as people read it: "anthropic" → "Anthropic". */
const providerName = (id: string | null | undefined) => cloudProviderOption(id ?? undefined)?.name ?? id ?? '';

/**
 * The translated text for the shell's current step, or `null` for a code this
 * version does not know (the row then shows its own generic text).
 */
export function setupDetailMessage(
  t: Translate,
  status: Pick<SetupStatus, 'detail_code' | 'detail_value'>,
): string | null {
  const value = status.detail_value ?? '';
  switch (status.detail_code) {
    case 'starting':
      return t('Getting ready…');
    case 'starting_ollama':
      return t('Starting Ollama…');
    case 'ollama_ready':
      return t('Ollama is running.');
    case 'checking_model':
      return t('Checking for {1}…', { 1: value });
    case 'downloading_model':
      return t('Downloading {1}. This can take a few minutes.', { 1: value });
    case 'using_installed_model':
      return t('Using the installed model {1}.', { 1: value });
    case 'model_ready':
      return t('Model ready.');
    case 'connecting_endpoint':
      return t('Connecting to {1}…', { 1: value });
    case 'endpoint_ready':
      return t('Connected to your server.');
    case 'connecting_cloud':
      return t('Connecting to {1}…', { 1: providerName(value) });
    case 'cloud_ready':
      return t('Using {1}.', { 1: providerName(value) });
    case 'downloading_alp':
      return t('Downloading ALP. This happens only on the first launch.');
    case 'installing_dependencies':
      return t('Installing dependencies. The first start can take a few minutes.');
    case 'verifying_extension':
      return t('Checking the Rust extension…');
    case 'starting_server':
      return t('Starting the server…');
    case 'ready':
      return t('Ready');
    default:
      return null;
  }
}

/** What a failure the UI understands means, translated, and the fix it offers. */
export interface SetupFailure {
  message: string;
  /** Offer a link to download Ollama. */
  downloadOllama: boolean;
  /** Offer to run setup again. */
  retry: boolean;
}

export function setupFailure(
  t: Translate,
  status: Pick<SetupStatus, 'error' | 'error_code' | 'error_value'>,
): SetupFailure | null {
  if (!status.error) return null;
  const value = status.error_value ?? '';
  switch (status.error_code) {
    case 'ollama_unavailable':
      return {
        message: t('ALP couldn’t start Ollama. Install Ollama, or open it if it’s already installed, then try again.'),
        downloadOllama: true,
        retry: true,
      };
    case 'model_download_failed':
      return {
        message: t('Couldn’t download {1}. Check your internet connection, then try again.', { 1: value }),
        downloadOllama: false,
        retry: true,
      };
    case 'endpoint_unreachable':
      return {
        message: t('Couldn’t reach your server at {1}. Make sure it’s running, then try again.', { 1: value }),
        downloadOllama: false,
        retry: true,
      };
    case 'cloud_key_missing':
      return {
        message: t('No API key is saved for {1}. Choose Change Inference Source to enter one.', { 1: providerName(value) }),
        downloadOllama: false,
        retry: false,
      };
    case 'server_unverified':
      return {
        message: t('Another server that ALP can’t verify is using port {1}. Stop that server, then try again.', { 1: value }),
        downloadOllama: false,
        retry: true,
      };
    case 'server_stopped':
      return {
        message: t('The ALP server stopped unexpectedly. Try again to start it.'),
        downloadOllama: false,
        retry: true,
      };
    default:
      // Errors without a code are technical (a missing tool, a busy port) and
      // their English text names the exact fix, so show it as it is.
      return { message: status.error, downloadOllama: false, retry: false };
  }
}

function StepRow({
  icon: Icon,
  label,
  done,
  active,
  failed,
  detail,
}: {
  icon: typeof Cpu;
  label: string;
  done: boolean;
  active: boolean;
  failed: boolean;
  /** Already translated. */
  detail: string;
}) {
  const t = useTranslation();
  return (
    <li
      aria-current={active ? 'step' : undefined}
      className={`flex items-center gap-4 rounded-xl border px-5 py-4 transition-colors motion-reduce:transition-none ${
        done
          ? 'border-transparent bg-tint-soft'
          : failed
            ? 'border-danger/30 bg-danger/5'
            : active
              ? 'border-line bg-elevated'
              : 'border-transparent'
      }`}
    >
      <div
        aria-hidden="true"
        className={`flex size-10 shrink-0 items-center justify-center rounded-lg ${
          done ? 'bg-tint text-on-tint' : failed ? 'bg-danger/10 text-danger' : 'bg-fill-2 text-fg-2'
        }`}
      >
        <Icon size={18} />
      </div>
      <div className="min-w-0 flex-1">
        <div className="text-sm font-medium text-fg">{t(label)}</div>
        <div className={`truncate text-xs ${failed ? 'text-danger' : 'text-fg-2'}`}>
          {done ? t('Ready') : failed ? t('Didn’t finish') : active ? detail : t('Waiting')}
        </div>
      </div>
      <div className="shrink-0" aria-hidden="true">
        {done ? (
          <CheckCircle2 size={18} className="text-tint" />
        ) : failed ? (
          <XCircle size={18} className="text-danger" />
        ) : active ? (
          <Loader2 size={18} className="animate-spin text-tint" />
        ) : (
          <div className="size-4 rounded-full border-2 border-line-strong" />
        )}
      </div>
    </li>
  );
}

export function SetupScreen({ onReady }: { onReady: () => void }) {
  const t = useTranslation();
  const [status, setStatus] = useState<SetupStatus | null>(null);
  const [statusChecked, setStatusChecked] = useState(false);
  const [setupInitiated, setSetupInitiated] = useState(false);
  // The source just chosen, until the shell's status reports it.
  const [chosenSource, setChosenSource] = useState<InferenceSource['kind'] | null>(null);
  const [chooserStep, setChooserStep] = useState<InferenceSetupStep>('choose');
  const [recovering, setRecovering] = useState(false);
  const [retrying, setRetrying] = useState(false);
  const [recoveryError, setRecoveryError] = useState('');
  const handedOffRef = useRef(false);
  const poll = useCallback(async () => {
    const s = await getSetupStatus();
    if (s) setStatus(s);
    setStatusChecked(true);
    if (s?.phase === 'ready' && !handedOffRef.current) {
      handedOffRef.current = true;
      // Pre-select a model BEFORE handing off so the chat is usable on
      // first send. Without this, the main app's post-mount fetch can
      // lose a race to a fast first message and Ollama 400s.
      try {
        const [models, rec, source] = await Promise.all([
          loadAvailableModels().catch(() => []),
          fetchRecommendedModel().catch(() => ({ model: '', reason: '' })),
          getInferenceSource().catch(() => null),
        ]);
        const store = useAppStore.getState();
        const hadSelection = !!store.selectedModel;
        store.setModels(models);
        store.setModelsLoading(false);
        const chatModels = activeModelList(models, store.settings.activeModels);
        // A cloud setup names its model; the server lists it first.
        const configured = source?.kind === 'cloud' && source.model && chatModels.some((m) => m.id === source.model)
          ? source.model
          : '';
        const recommended = configured
          || (rec.model && chatModels.some((m) => m.id === rec.model) ? rec.model : chatModels[0]?.id || '');
        if (recommended && (!hadSelection || configured)) {
          store.setSelectedModel(recommended);
        }
      } catch {
        // Non-fatal: store.setModels auto-selects on later fetch, and
        // the InputArea guards the empty-model case with a toast.
      }
      setTimeout(() => onReady(), 600);
    }
  }, [onReady]);

  const returnToChooser = useCallback(async (step: InferenceSetupStep) => {
    await resetInferenceSource();
    handedOffRef.current = false;
    setChooserStep(step);
    setChosenSource(null);
    setSetupInitiated(false);
    setStatus(null);
    await poll();
  }, [poll]);

  const changeInferenceSource = useCallback(async () => {
    setRecovering(true);
    setRecoveryError('');
    try {
      await returnToChooser('choose');
    } catch (error) {
      setRecoveryError(error instanceof Error ? error.message : String(error));
    } finally {
      setRecovering(false);
    }
  }, [returnToChooser]);

  /**
   * Start again with the saved source. A first-run choice is discarded when
   * setup fails, so then the same source's setup step opens instead: it asks
   * for consent and checks the connection again.
   */
  const retrySetup = useCallback(async () => {
    const source = status?.source;
    setRetrying(true);
    setRecoveryError('');
    try {
      try {
        await startBackend();
        await poll();
      } catch {
        await returnToChooser(source === 'ollama' || source === 'custom' || source === 'cloud' ? source : 'choose');
      }
    } catch (error) {
      setRecoveryError(error instanceof Error ? error.message : String(error));
    } finally {
      setRetrying(false);
    }
  }, [poll, returnToChooser, status?.source]);

  useEffect(() => {
    poll();
    const interval = setInterval(poll, 800);
    return () => clearInterval(interval);
  }, [poll]);

  if (statusChecked && status?.requires_source && !setupInitiated) {
    return (
      <InferenceSourceSetup
        initialStep={chooserStep}
        onStarted={(kind) => {
          setChosenSource(kind);
          setSetupInitiated(true);
          void poll();
        }}
      />
    );
  }

  const activeStep: StepKey | null =
    status && !status.ollama_ready
      ? 'ollama_ready'
      : status && !status.model_ready
        ? 'model_ready'
        : status && !status.server_ready
          ? 'server_ready'
          : null;

  const source: SetupSource = status && status.source !== 'unconfigured'
    ? status.source
    : chosenSource ?? 'unconfigured';
  const steps = setupSteps(source);
  const failure = status ? setupFailure(t, status) : null;
  const readyCount =
    (status?.ollama_ready ? 1 : 0) + (status?.model_ready ? 1 : 0) + (status?.server_ready ? 1 : 0);
  const activeLabel = steps.find((step) => step.key === activeStep)?.label;
  const liveDetail = status ? setupDetailMessage(t, status) : null;
  const working = recovering || retrying;

  return (
    <div className="fixed inset-0 flex overflow-y-auto bg-canvas">
      {/* m-auto centres without clipping the top when the window is short. */}
      <main className="m-auto w-full max-w-md px-6 py-8">
        {/* Logo */}
        <div className="mb-10 text-center">
          <AppIcon size={64} className="mx-auto mb-4" />
          <h1 className="mb-1 text-2xl font-bold text-fg">ALP</h1>
          <p className="text-sm text-fg-2">
            {!statusChecked
              ? t('Checking your saved setup…')
              : source === 'custom'
                ? t('Connecting to your AI server…')
                : source === 'cloud'
                  ? t('Connecting to your cloud provider…')
                  : t('Setting up your local AI…')}
          </p>
          <SetupLanguageSelect />
        </div>

        {/* Announces each step once, not every detail update. */}
        <p role="status" className="sr-only">
          {failure
            ? ''
            : activeLabel
              ? t('{1}: in progress', { 1: t(activeLabel) })
              : readyCount === 3 ? t('Setup complete') : ''}
        </p>

        {/* Steps */}
        <ol aria-label={t('Setup steps')} className="mb-8 flex flex-col gap-2">
          {steps.map((step) => (
            <StepRow
              key={step.key}
              icon={step.icon}
              label={step.label}
              done={status?.[step.key] ?? false}
              active={!failure && activeStep === step.key}
              failed={!!failure && activeStep === step.key}
              detail={activeStep === step.key && liveDetail ? liveDetail : t(step.detail)}
            />
          ))}
        </ol>

        {/* Error */}
        {failure && status?.error && (
          <div
            role="alert"
            className="rounded-xl border border-danger/20 bg-danger/10 px-4 py-3 text-sm text-danger"
          >
            <p className="flex items-start gap-3">
              <XCircle size={16} aria-hidden="true" className="mt-0.5 shrink-0" />
              <span className="min-w-0 wrap-anywhere whitespace-pre-line select-text">{failure.message}</span>
            </p>
            {(failure.downloadOllama || failure.retry) && (
              <div className="mt-3 flex flex-wrap gap-2 ps-7">
                {failure.downloadOllama && (
                  <ExternalLink
                    href={OLLAMA_DOWNLOAD_URL}
                    className="inline-flex items-center gap-1.5 rounded-full bg-tint px-3.5 py-1.5 text-xs font-semibold text-on-tint hover:bg-tint-hover"
                  >
                    {t('Download Ollama')}
                    <ArrowUpRight aria-hidden="true" className="size-3.5 rtl:-scale-x-100" />
                    <span className="sr-only"> {t('(opens in your browser)')}</span>
                  </ExternalLink>
                )}
                {failure.retry && (
                  <button
                    type="button"
                    onClick={() => void retrySetup()}
                    disabled={working}
                    className="inline-flex cursor-pointer items-center gap-1.5 rounded-full border border-line-strong bg-elevated px-3.5 py-1.5 text-xs font-medium text-fg hover:bg-fill-2 disabled:cursor-not-allowed disabled:opacity-50"
                  >
                    <RefreshCw size={13} aria-hidden="true" className={retrying ? 'animate-spin motion-reduce:animate-none' : ''} />
                    {retrying ? t('Trying Again…') : t('Try Again')}
                  </button>
                )}
              </div>
            )}
            {status.error_code && (
              <details className="mt-3 ps-7 text-xs text-fg-2">
                <summary className="cursor-pointer select-none">{t('Technical details')}</summary>
                <p dir="ltr" className="mt-1.5 wrap-anywhere whitespace-pre-line select-text">{status.error}</p>
              </details>
            )}
          </div>
        )}

        {recoveryError && (
          <div role="alert" className="mt-3 rounded-xl px-4 py-3 text-sm text-danger select-text">
            {errorText(recoveryError, t)}
          </div>
        )}

        {statusChecked && status && !status.requires_source && status.phase !== 'ready' && (
          <InferenceRecoveryButton
            recovering={recovering}
            onChange={() => void changeInferenceSource()}
          />
        )}

        {/* Progress bar */}
        {!failure && (
          <div
            role="progressbar"
            aria-label={t('Setup progress')}
            aria-valuemin={0}
            aria-valuemax={3}
            aria-valuenow={readyCount}
            aria-valuetext={t('{1} of 3 steps ready', { 1: readyCount })}
            className="mt-4 h-1 overflow-hidden rounded-full bg-fill-2"
          >
            <div
              className="h-full rounded-full bg-tint transition-[width] duration-500 motion-reduce:transition-none"
              style={{ width: `${(readyCount / 3) * 100}%` }}
            />
          </div>
        )}
      </main>
    </div>
  );
}

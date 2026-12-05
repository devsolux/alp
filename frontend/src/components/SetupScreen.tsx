import { useTranslation } from '@/lib/i18n';
import { useState, useEffect, useCallback, useRef } from 'react';
import { Loader2, CheckCircle2, XCircle, Cpu, Server, Database } from 'lucide-react';
import {
  getSetupStatus,
  fetchModels,
  fetchRecommendedModel,
  resetInferenceSource,
  type SetupStatus,
} from '../lib/api';
import { useAppStore } from '../lib/store';
import { isEmbedOnlyModel } from '../lib/model-capabilities';
import { InferenceRecoveryButton, InferenceSourceSetup } from './InferenceSourceSetup';
import { AppIcon } from '@/components/AppIcon';
import { SetupLanguageSelect } from '@/components/LanguageSelect';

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

type StepKey = (typeof STEPS)[number]['key'];

function StepRow({
  icon: Icon,
  label,
  done,
  active,
  detail,
}: {
  icon: typeof Cpu;
  label: string;
  done: boolean;
  active: boolean;
  detail: string;
}) {
  const t = useTranslation();
  return (
    <li
      aria-current={active ? 'step' : undefined}
      className={`flex items-center gap-4 rounded-xl border px-5 py-4 transition-colors motion-reduce:transition-none ${
        done ? 'border-transparent bg-tint-soft' : active ? 'border-line bg-elevated' : 'border-transparent'
      }`}
    >
      <div
        aria-hidden="true"
        className={`flex size-10 shrink-0 items-center justify-center rounded-lg ${
          done ? 'bg-tint text-on-tint' : 'bg-fill-2 text-fg-2'
        }`}
      >
        <Icon size={18} />
      </div>
      <div className="min-w-0 flex-1">
        <div className="text-sm font-medium text-fg">{t(label)}</div>
        <div className="truncate text-xs text-fg-2">
          {done ? t('Ready') : active ? t(detail) : t('Waiting')}
        </div>
      </div>
      <div className="shrink-0" aria-hidden="true">
        {done ? (
          <CheckCircle2 size={18} className="text-tint" />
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
  const [recovering, setRecovering] = useState(false);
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
        const [models, rec] = await Promise.all([
          fetchModels().catch(() => []),
          fetchRecommendedModel().catch(() => ({ model: '', reason: '' })),
        ]);
        const store = useAppStore.getState();
        const hadSelection = !!store.selectedModel;
        store.setModels(models);
        store.setModelsLoading(false);
        const chatModels = models.filter((m) => !isEmbedOnlyModel(m.id));
        const recommended = rec.model && chatModels.some((m) => m.id === rec.model)
          ? rec.model
          : chatModels[0]?.id || '';
        if (recommended && !hadSelection) {
          store.setSelectedModel(recommended);
        }
      } catch {
        // Non-fatal: store.setModels auto-selects on later fetch, and
        // the InputArea guards the empty-model case with a toast.
      }
      setTimeout(() => onReady(), 600);
    }
  }, [onReady]);

  const changeInferenceSource = useCallback(async () => {
    setRecovering(true);
    setRecoveryError('');
    try {
      await resetInferenceSource();
      handedOffRef.current = false;
      setSetupInitiated(false);
      setStatus(null);
      await poll();
    } catch (error) {
      setRecoveryError(error instanceof Error ? error.message : String(error));
    } finally {
      setRecovering(false);
    }
  }, [poll]);

  useEffect(() => {
    poll();
    const interval = setInterval(poll, 800);
    return () => clearInterval(interval);
  }, [poll]);

  if (statusChecked && status?.requires_source && !setupInitiated) {
    return (
      <InferenceSourceSetup
        onStarted={() => {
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

  const steps = status?.source === 'custom' ? CUSTOM_STEPS : STEPS;
  const readyCount =
    (status?.ollama_ready ? 1 : 0) + (status?.model_ready ? 1 : 0) + (status?.server_ready ? 1 : 0);
  const activeLabel = steps.find((step) => step.key === activeStep)?.label;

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
              : status?.source === 'custom'
                ? t('Connecting to your AI server…')
                : t('Setting up your local AI…')}
          </p>
          <SetupLanguageSelect />
        </div>

        {/* Announces each step once, not every detail update. */}
        <p role="status" className="sr-only">
          {activeLabel ? t('{1}: in progress', { 1: t(activeLabel) }) : readyCount === 3 ? t('Setup complete') : ''}
        </p>

        {/* Steps */}
        <ol aria-label={t('Setup steps')} className="mb-8 flex flex-col gap-2">
          {steps.map((step) => (
            <StepRow
              key={step.key}
              icon={step.icon}
              label={step.label}
              done={status?.[step.key] ?? false}
              active={activeStep === step.key}
              detail={
                activeStep === step.key && status?.detail
                  ? status.detail
                  : step.detail
              }
            />
          ))}
        </ol>

        {/* Error */}
        {status?.error && (
          <div
            role="alert"
            className="flex items-start gap-3 rounded-xl border border-danger/20 bg-danger/10 px-4 py-3 text-sm text-danger"
          >
            <XCircle size={16} aria-hidden="true" className="mt-0.5 shrink-0" />
            <span className="min-w-0 wrap-anywhere select-text">{status.error}</span>
          </div>
        )}

        {recoveryError && (
          <div role="alert" className="mt-3 rounded-xl px-4 py-3 text-sm text-danger select-text">
            {recoveryError}
          </div>
        )}

        {statusChecked && status && !status.requires_source && status.phase !== 'ready' && (
          <InferenceRecoveryButton
            recovering={recovering}
            onChange={() => void changeInferenceSource()}
          />
        )}

        {/* Progress bar */}
        {!status?.error && (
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

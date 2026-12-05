import { useTranslation } from '@/lib/i18n';
import { Loader2, Mic, Square } from 'lucide-react';
import type { SpeechState } from '../../hooks/useSpeech';
import { cn } from '../../lib/utils';

interface MicButtonProps {
  state: SpeechState;
  onClick: () => void;
  disabled?: boolean;
  reason?: 'not-enabled' | 'no-backend' | 'streaming';
}

export function MicButton({ state, onClick, disabled, reason }: MicButtonProps) {
  const t = useTranslation();
  const label =
    reason === 'not-enabled'
      ? t('Voice input is off. Turn it on in Settings.')
      : reason === 'no-backend'
        ? t('Voice input needs a speech backend. Set one up in Settings.')
        : reason === 'streaming'
          ? t('Voice input is available when the answer finishes')
          : state === 'recording'
            ? t('Stop recording')
            : state === 'transcribing'
              ? t('Transcribing…')
              : t('Dictate a message');

  const isInactive = disabled || state === 'transcribing';
  const recording = state === 'recording';

  return (
    <button
      type="button"
      onClick={onClick}
      // aria-disabled keeps the reason reachable by keyboard and screen readers.
      aria-disabled={isInactive || undefined}
      aria-label={label}
      aria-pressed={recording}
      title={label}
      onClickCapture={(e) => {
        if (isInactive) {
          e.preventDefault();
          e.stopPropagation();
        }
      }}
      className={cn(
        'inline-flex size-8 shrink-0 items-center justify-center rounded-full transition-colors',
        recording
          ? 'bg-danger text-canvas'
          : isInactive
            ? 'cursor-default text-fg-3 opacity-50'
            : 'text-fg-2 hover:bg-fill-1 hover:text-fg',
      )}
    >
      {state === 'transcribing' ? (
        <Loader2 size={16} className="animate-spin" aria-hidden="true" />
      ) : recording ? (
        <Square size={12} fill="currentColor" aria-hidden="true" />
      ) : (
        <Mic size={17} aria-hidden="true" />
      )}
    </button>
  );
}

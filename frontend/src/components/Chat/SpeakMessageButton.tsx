import { useTranslation } from '@/lib/i18n';
import { Volume2, Square } from 'lucide-react';
import { useTts } from '../../hooks/useTts';
import { useAppStore } from '../../lib/store';

interface Props {
  messageId: string;
  content: string;
}

/** Reads one assistant message aloud through the server's TTS backend. */
export function SpeakMessageButton({ messageId, content }: Props) {
  const t = useTranslation();
  const voiceOutputEnabled = useAppStore((s) => s.settings.voiceOutputEnabled);
  const { speak, stop, speakingId, available, state, error, errorId } = useTts();

  if (!voiceOutputEnabled || !available) return null;

  // Playback is global, so this button reflects the shared utterance only when
  // that utterance is this message.
  const isMine = speakingId === messageId;
  const busy = isMine && (state === 'loading' || state === 'speaking');
  // The store keeps English, so a language change also changes the message.
  const messageError = errorId === messageId && error ? t(error) : null;

  return (
    <>
      <button
        type="button"
        onClick={() => (busy ? stop() : speak(messageId, content))}
        className={`inline-flex size-7 items-center justify-center rounded-md transition-colors hover:bg-fill-1 ${busy ? 'text-tint' : 'text-fg-3 hover:text-fg'}`}
        title={
          messageError ||
          (isMine && state === 'loading'
            ? t('Preparing audio…')
            : isMine && state === 'speaking'
              ? t('Stop')
              : t('Read aloud'))
        }
        aria-label={busy ? t('Stop reading message') : t('Read message aloud')}
      >
        {busy ? <Square size={14} aria-hidden="true" /> : <Volume2 size={15} aria-hidden="true" />}
      </button>
      {messageError && (
        <span role="alert" className="text-xs text-danger">
          {messageError}
        </span>
      )}
    </>
  );
}

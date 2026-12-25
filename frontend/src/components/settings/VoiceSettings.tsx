import { useCallback, useEffect, useRef, useState } from 'react';
import { Play, Square } from 'lucide-react';
import { useLocale, useTranslation } from '@/lib/i18n';
import {
  fetchSpeechSettings,
  fetchVoices,
  reloadSpeech,
  type ServerSettings,
  type SpeechEngineInfo,
  type SpeechSettings,
  type VoiceList,
} from '@/lib/api';
import { useTtsStore } from '@/lib/tts';
import type { ServerSettingsControl } from '@/hooks/useServerSettings';
import { Button } from '@/components/ui/button';
import { ApiKeyInput, SELECT_CLASS, SettingRow, Slider, StatusText } from './controls';
import {
  dictationLanguages,
  engineLabel,
  formatMegabytes,
  groupVoices,
  previewSentence,
  voiceLabel,
} from './settings-labels';
import { localeTag } from '@/lib/locale';
import { errorText } from '@/lib/error-text';

export type SpeechLoad =
  | { kind: 'loading' }
  | { kind: 'ready'; speech: SpeechSettings }
  | { kind: 'error'; message: string };

export type VoicesLoad =
  | { kind: 'loading' }
  | { kind: 'ready'; list: VoiceList }
  | { kind: 'error'; message: string };

type Save = ServerSettingsControl['save'];

const PREVIEW_ID = 'settings-voice-preview';
const POLL_MS = 1500;
// Engines that are not OpenAI keep their own key in Settings > Voice.
const OPENAI_KEY = 'OPENAI_API_KEY';

/** Speech engines and their state, refreshed while speech-to-text reloads. */
export function useSpeechSettings(apiUrl: string) {
  const [load, setLoad] = useState<SpeechLoad>({ kind: 'loading' });
  const request = useRef(0);

  const refresh = useCallback(async (quiet = false) => {
    const mine = ++request.current;
    if (!quiet) setLoad({ kind: 'loading' });
    try {
      const speech = await fetchSpeechSettings();
      if (mine === request.current) setLoad({ kind: 'ready', speech });
    } catch (error) {
      if (mine === request.current && !quiet) {
        setLoad({ kind: 'error', message: error instanceof Error ? error.message : String(error) });
      }
    }
  }, []);

  /** After a speech key was saved or removed: the server picks it up, then the lists refresh. */
  const keysChanged = useCallback(async () => {
    try {
      const speech = await reloadSpeech();
      ++request.current;
      setLoad({ kind: 'ready', speech });
    } catch {
      await refresh(true);
    }
    void useTtsStore.getState().recheckHealth();
  }, [refresh]);

  useEffect(() => {
    void refresh();
    return () => { ++request.current; };
  }, [refresh, apiUrl]);

  const loading = load.kind === 'ready' && load.speech.stt.loading;
  useEffect(() => {
    if (!loading) return;
    const timer = setTimeout(() => { void refresh(true); }, POLL_MS);
    return () => clearTimeout(timer);
  }, [loading, load, refresh]);

  return { load, refresh, keysChanged };
}

function engineById(engines: SpeechEngineInfo[], id: string): SpeechEngineInfo | undefined {
  return engines.find((engine) => engine.id === id);
}

/** The key field for an engine that keeps its own key (Deepgram, Cartesia, ElevenLabs). */
function EngineKeyRow({ engine, onChange }: { engine: SpeechEngineInfo; onChange: () => void }) {
  const t = useTranslation();
  const id = `settings-key-${engine.id}`;
  return (
    <SettingRow
      label={t('{1} API key', { 1: engine.name })}
      description={t('Used only for speech. Saved on this device.')}
      controlId={id}
    >
      <ApiKeyInput
        id={id}
        label={engine.name}
        keyName={engine.key_name}
        placeholder={engine.key_name}
        toolName="speech"
        describedBy={`${id}-description`}
        onChange={onChange}
      />
    </SettingRow>
  );
}

/** A note for an engine that can't run yet, or null when it can. */
function missingNote(t: ReturnType<typeof useTranslation>, engine: SpeechEngineInfo | undefined): string | null {
  if (!engine?.missing) return null;
  if (engine.missing === 'package') return t('{1} isn’t installed on the ALP server.', { 1: engine.name });
  return engine.key_name === OPENAI_KEY
    ? t('Add your OpenAI key under Cloud Providers to use it.')
    : t('Add your {1} key below to use it.', { 1: engine.name });
}

/**
 * Dictation: the speech-to-text engine, the Whisper model it runs and the
 * language it listens for.
 */
export function SpeechInputRows({
  load,
  values,
  save,
  onKeyChange,
}: {
  load: SpeechLoad;
  values: ServerSettings | null;
  save: Save;
  onKeyChange: () => void;
}) {
  const t = useTranslation();
  const locale = useLocale();
  if (load.kind !== 'ready' || !values) {
    return (
      <SettingRow
        label={t('Speech engine')}
        description={load.kind === 'error' ? errorText(load.message, t) : t('Checking speech engines…')}
      >
        <span />
      </SettingRow>
    );
  }
  const { stt } = load.speech;
  const engine = values['speech.backend'];
  const selected = engineById(stt.engines, engine);
  const active = stt.active ? engineById(stt.engines, stt.active) : undefined;
  const whisper = engine === 'auto' || engine === 'faster-whisper';
  // Why nothing transcribes: the chosen engine's gap, the server's error, or no engine at all.
  const problem = missingNote(t, selected)
    ?? (stt.loading || active ? null : stt.error || (engine === 'auto'
      ? t('No engine is ready. Install Whisper on the ALP server, or add a key for a cloud engine.')
      : null));
  const status = stt.loading
    ? { tone: 'neutral' as const, text: t('Loading…') }
    : active
      ? { tone: 'positive' as const, text: t('Using {1}', { 1: active.name }) }
      : { tone: 'danger' as const, text: t('Unavailable') };

  return (
    <>
      <SettingRow
        label={t('Speech engine')}
        description={problem ?? t('Automatic uses Whisper on this device, then a cloud engine with a key.')}
        controlId="settings-stt-engine"
      >
        <div className="flex flex-col items-end gap-1.5">
          <select
            id="settings-stt-engine"
            aria-describedby="settings-stt-engine-description"
            value={engine}
            onChange={(event) => void save({ 'speech.backend': event.target.value })}
            className={`w-56 ${SELECT_CLASS}`}
          >
            <option value="auto">{t('Automatic')}</option>
            {stt.engines.map((option) => (
              <option key={option.id} value={option.id}>{engineLabel(t, option)}</option>
            ))}
          </select>
          <StatusText tone={status.tone}>{status.text}</StatusText>
        </div>
      </SettingRow>
      {whisper && (
        <SettingRow
          label={t('Whisper model')}
          description={t('Larger models are more accurate but slower. ALP downloads a model the first time it’s used.')}
          controlId="settings-stt-model"
        >
          <select
            id="settings-stt-model"
            aria-describedby="settings-stt-model-description"
            value={values['speech.model']}
            onChange={(event) => void save({ 'speech.model': event.target.value })}
            className={`w-56 ${SELECT_CLASS}`}
          >
            {stt.models.map((model) => (
              <option key={model.name} value={model.name}>
                {t('{1} ({2})', { 1: model.name, 2: formatMegabytes(model.size_mb, locale) })}
              </option>
            ))}
          </select>
        </SettingRow>
      )}
      <SettingRow
        label={t('Spoken language')}
        description={t('Choosing your language makes dictation faster and more accurate.')}
        controlId="settings-stt-language"
      >
        <select
          id="settings-stt-language"
          aria-describedby="settings-stt-language-description"
          value={values['speech.language']}
          onChange={(event) => void save({ 'speech.language': event.target.value })}
          className={`w-56 ${SELECT_CLASS}`}
        >
          <option value="">{t('Detect automatically')}</option>
          {dictationLanguages(locale, values['speech.language']).map((language) => (
            <option key={language.code} value={language.code}>{language.label}</option>
          ))}
        </select>
      </SettingRow>
      {selected && selected.key_name && selected.key_name !== OPENAI_KEY && (
        <EngineKeyRow engine={selected} onChange={onKeyChange} />
      )}
    </>
  );
}

/**
 * Spoken replies: the text-to-speech engine, its voice with a preview, and
 * the speaking rate. Presentational; {@link SpokenReplySettings} loads voices.
 */
export function SpokenReplyRows({
  load,
  voices,
  values,
  save,
  available,
  previewState,
  previewError,
  onPreview,
  onStopPreview,
  onEngineChange,
  onKeyChange,
}: {
  load: SpeechLoad;
  voices: VoicesLoad;
  values: ServerSettings | null;
  save: Save;
  /** Whether the server can speak now: null while it checks. */
  available: boolean | null;
  previewState: 'idle' | 'loading' | 'speaking';
  previewError: string;
  onPreview: () => void;
  onStopPreview: () => void;
  onEngineChange: (engine: string) => void;
  onKeyChange: () => void;
}) {
  const t = useTranslation();
  const locale = useLocale();
  if (load.kind !== 'ready' || !values) {
    return (
      <SettingRow
        label={t('Voice engine')}
        description={load.kind === 'error' ? errorText(load.message, t) : t('Checking voice engines…')}
      >
        <span />
      </SettingRow>
    );
  }
  const { tts } = load.speech;
  const engine = values['speech.tts_backend'];
  const selected = engineById(tts.engines, engine);
  const voiceId = values['speech.voice_id'];
  const list = voices.kind === 'ready' ? voices.list.voices : [];
  const groups = groupVoices(list, locale);
  // A saved voice the list doesn't hold (an older or private one) stays selectable.
  const unlisted = voiceId && !list.some((voice) => voice.id === voiceId);
  const canPreview = !selected?.missing && voices.kind === 'ready' && list.length > 0;
  const status = selected?.missing
    ? { tone: 'danger' as const, text: t('Unavailable') }
    : available === null
      ? { tone: 'neutral' as const, text: t('Checking…') }
      : available
        ? { tone: 'positive' as const, text: t('Ready') }
        : { tone: 'danger' as const, text: t('Unavailable') };
  const voiceDescription = voices.kind === 'error'
    ? errorText(voices.message, t)
    : voices.kind === 'loading'
      ? t('Loading voices…')
      : selected?.missing === 'key'
        ? t('Add a key to see this engine’s voices.')
        : t('Preview plays a short sample with the speed below.');

  return (
    <>
      <SettingRow
        label={t('Voice engine')}
        description={missingNote(t, selected) ?? t('Kokoro speaks on this device. Cloud engines send the reply text to their provider.')}
        controlId="settings-tts-engine"
      >
        <div className="flex flex-col items-end gap-1.5">
          <select
            id="settings-tts-engine"
            aria-describedby="settings-tts-engine-description"
            value={engine}
            onChange={(event) => onEngineChange(event.target.value)}
            className={`w-56 ${SELECT_CLASS}`}
          >
            {tts.engines.map((option) => (
              <option key={option.id} value={option.id}>{engineLabel(t, option)}</option>
            ))}
          </select>
          <StatusText tone={status.tone}>{status.text}</StatusText>
        </div>
      </SettingRow>
      <SettingRow label={t('Voice')} description={voiceDescription} controlId="settings-tts-voice">
        <div className="flex items-center gap-2">
          <select
            id="settings-tts-voice"
            aria-describedby="settings-tts-voice-description"
            value={voiceId}
            disabled={voices.kind !== 'ready' || list.length === 0}
            onChange={(event) => void save({ 'speech.voice_id': event.target.value })}
            className={`w-44 ${SELECT_CLASS}`}
          >
            {!voiceId && <option value="">{t('Engine default')}</option>}
            {unlisted && <option value={voiceId}>{voiceId}</option>}
            {groups.map((group) => group.label ? (
              <optgroup key={group.label} label={group.label}>
                {group.voices.map((voice) => (
                  <option key={voice.id} value={voice.id}>{voiceLabel(t, voice)}</option>
                ))}
              </optgroup>
            ) : group.voices.map((voice) => (
              <option key={voice.id} value={voice.id}>{voiceLabel(t, voice)}</option>
            )))}
          </select>
          {previewState === 'idle' ? (
            <Button
              variant="outline"
              size="icon-sm"
              onClick={onPreview}
              disabled={!canPreview}
              aria-label={t('Preview voice')}
              title={t('Preview voice')}
            >
              <Play aria-hidden="true" />
            </Button>
          ) : (
            <Button
              variant="outline"
              size="icon-sm"
              onClick={onStopPreview}
              aria-label={t('Stop preview')}
              title={t('Stop preview')}
            >
              <Square aria-hidden="true" className={previewState === 'loading' ? 'animate-pulse motion-reduce:animate-none' : ''} />
            </Button>
          )}
        </div>
      </SettingRow>
      <SettingRow label={t('Speaking rate')} description={t('How fast replies are read aloud.')} controlId="settings-tts-speed">
        <Slider
          id="settings-tts-speed"
          min={0.5}
          max={2}
          step={0.05}
          value={values['speech.voice_speed']}
          format={(value) => `${new Intl.NumberFormat(localeTag(locale), { maximumFractionDigits: 2 }).format(value)}×`}
          onChange={(value) => void save({ 'speech.voice_speed': Number(value) }, { debounce: true })}
        />
      </SettingRow>
      {selected && selected.key_name && selected.key_name !== OPENAI_KEY && (
        <EngineKeyRow engine={selected} onChange={onKeyChange} />
      )}
      {/* Always mounted so a failed preview is announced. */}
      <p role="alert" className={previewError ? 'py-3 text-xs text-danger' : ''}>{previewError}</p>
    </>
  );
}

/** Loads the voices of the chosen engine and plays previews through the shared voice player. */
export function SpokenReplySettings({
  load,
  values,
  save,
  onKeyChange,
}: {
  load: SpeechLoad;
  values: ServerSettings | null;
  save: Save;
  onKeyChange: () => Promise<void>;
}) {
  const t = useTranslation();
  const locale = useLocale();
  const engine = values?.['speech.tts_backend'] ?? '';
  const [voices, setVoices] = useState<VoicesLoad>({ kind: 'loading' });
  const [keyVersion, setKeyVersion] = useState(0);
  const available = useTtsStore((s) => s.available);
  const speakingId = useTtsStore((s) => s.speakingId);
  const ttsState = useTtsStore((s) => s.state);
  const ttsError = useTtsStore((s) => s.error);
  const errorId = useTtsStore((s) => s.errorId);

  useEffect(() => { void useTtsStore.getState().ensureHealth(); }, []);

  useEffect(() => {
    if (!engine) return;
    let current = true;
    setVoices({ kind: 'loading' });
    fetchVoices(engine)
      .then((list) => { if (current) setVoices({ kind: 'ready', list }); })
      .catch((error: unknown) => {
        if (current) setVoices({ kind: 'error', message: error instanceof Error ? error.message : String(error) });
      });
    return () => { current = false; };
  }, [engine, keyVersion]);

  const voiceId = values?.['speech.voice_id'] ?? '';
  const voice = voices.kind === 'ready' ? voices.list.voices.find((v) => v.id === voiceId) : undefined;
  const previewing = speakingId === PREVIEW_ID;

  return (
    <SpokenReplyRows
      load={load}
      voices={voices}
      values={values}
      save={save}
      available={available}
      previewState={previewing ? ttsState : 'idle'}
      previewError={errorId === PREVIEW_ID && ttsError ? t(ttsError) : ''}
      onPreview={() => {
        void useTtsStore.getState().speak(PREVIEW_ID, previewSentence(voice?.language ?? '', locale), {
          voiceId: voiceId || undefined,
          speed: values?.['speech.voice_speed'],
        });
      }}
      onStopPreview={() => useTtsStore.getState().stop()}
      onEngineChange={(next) => {
        useTtsStore.getState().stop();
        void save({ 'speech.tts_backend': next }).then(() => useTtsStore.getState().recheckHealth());
      }}
      onKeyChange={() => {
        void onKeyChange().then(() => setKeyVersion((v) => v + 1));
      }}
    />
  );
}

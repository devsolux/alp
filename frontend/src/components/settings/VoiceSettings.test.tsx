import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it, vi } from 'vitest';
import type { ServerSettings, SpeechEngineInfo, SpeechSettings, VoiceOption } from '@/lib/api';

vi.mock('@/lib/store', () => ({ useAppStore: vi.fn() }));

import { SpeechInputRows, SpokenReplyRows, type SpeechLoad, type VoicesLoad } from './VoiceSettings';

const engine = (id: string, name: string, extra: Partial<SpeechEngineInfo> = {}): SpeechEngineInfo => ({
  id,
  name,
  local: false,
  missing: '',
  key_name: '',
  ...extra,
});

const speech: SpeechSettings = {
  stt: {
    engine: 'auto',
    model: 'base',
    language: '',
    active: 'faster-whisper',
    loading: false,
    error: '',
    engines: [
      engine('faster-whisper', 'Whisper', { local: true }),
      engine('openai', 'OpenAI', { key_name: 'OPENAI_API_KEY' }),
      engine('deepgram', 'Deepgram', { key_name: 'DEEPGRAM_API_KEY', missing: 'key' }),
    ],
    models: [{ name: 'base', size_mb: 145 }, { name: 'large-v3', size_mb: 3100 }],
  },
  tts: {
    engine: 'kokoro',
    voice_id: 'af_heart',
    speed: 1,
    active: null,
    engines: [
      engine('kokoro', 'Kokoro', { local: true }),
      engine('openai_tts', 'OpenAI', { key_name: 'OPENAI_API_KEY' }),
      engine('elevenlabs', 'ElevenLabs', { key_name: 'ELEVENLABS_API_KEY', missing: 'key' }),
    ],
  },
};

const values = (extra: Partial<ServerSettings> = {}): ServerSettings => ({
  'tools.storage.embedding_model': 'nomic-embed-text',
  'agent.context_from_memory': true,
  'tools.storage.context_top_k': 5,
  'tools.storage.context_min_score': 0,
  'tools.storage.context_max_tokens': 2048,
  'speech.backend': 'auto',
  'speech.model': 'base',
  'speech.language': '',
  'speech.tts_backend': 'kokoro',
  'speech.voice_id': 'af_heart',
  'speech.voice_speed': 1,
  ...extra,
});

const ready: SpeechLoad = { kind: 'ready', speech };

function input(settings: ServerSettings, load: SpeechLoad = ready) {
  return renderToStaticMarkup(<SpeechInputRows load={load} values={settings} save={vi.fn()} onKeyChange={vi.fn()} />);
}

function output(settings: ServerSettings, voices: VoicesLoad, options: { available?: boolean | null; previewState?: 'idle' | 'loading' | 'speaking' } = {}) {
  return renderToStaticMarkup(
    <SpokenReplyRows
      load={ready}
      voices={voices}
      values={settings}
      save={vi.fn()}
      available={options.available ?? true}
      previewState={options.previewState ?? 'idle'}
      previewError=""
      onPreview={vi.fn()}
      onStopPreview={vi.fn()}
      onEngineChange={vi.fn()}
      onKeyChange={vi.fn()}
    />,
  );
}

const voice = (id: string, name: string, language: string, gender: VoiceOption['gender'] = ''): VoiceOption => ({ id, name, language, gender });
const kokoroVoices: VoicesLoad = {
  kind: 'ready',
  list: {
    engine: 'kokoro',
    missing: '',
    selected: 'af_heart',
    voices: [voice('af_heart', 'Heart', 'en-US', 'female'), voice('ff_siwis', 'Siwis', 'fr-FR', 'female')],
  },
};

describe('Settings dictation', () => {
  it('offers the engines with what each still needs, and the engine in use', () => {
    const html = input(values());

    expect(html).toContain('<option value="auto" selected="">Automatic</option>');
    expect(html).toContain('Whisper (on this device)');
    expect(html).toContain('Deepgram (needs API key)');
    expect(html).toContain('Using Whisper');
  });

  it('offers Whisper models with their download size only for Whisper', () => {
    expect(input(values())).toContain('large-v3 (3.1 GB)');
    expect(input(values({ 'speech.backend': 'openai' }))).not.toContain('settings-stt-model');
  });

  it('asks for the Deepgram key in place and points OpenAI to Cloud Providers', () => {
    const deepgram = input(values({ 'speech.backend': 'deepgram' }));
    const openai = input(values({ 'speech.backend': 'openai' }));

    expect(deepgram).toContain('Add your Deepgram key below to use it.');
    expect(deepgram).toContain('id="settings-key-deepgram"');
    expect(openai).not.toContain('settings-key-');
  });

  it('keeps a saved language that isn’t in the list', () => {
    expect(input(values({ 'speech.language': 'fi' }))).toContain('<option value="fi" selected="">Finnish</option>');
  });

  it('says why Automatic has no engine, or shows the server’s error', () => {
    const none: SpeechLoad = { kind: 'ready', speech: { ...speech, stt: { ...speech.stt, active: null } } };
    const failed: SpeechLoad = { kind: 'ready', speech: { ...speech, stt: { ...speech.stt, active: null, error: 'Whisper failed to load: out of memory' } } };

    expect(input(values(), none)).toContain('No engine is ready. Install Whisper on the ALP server, or add a key for a cloud engine.');
    expect(input(values(), failed)).toContain('Whisper failed to load: out of memory');
    expect(input(values())).toContain('Automatic uses Whisper on this device');
  });

  it('says it is loading while speech-to-text restarts', () => {
    const loading: SpeechLoad = { kind: 'ready', speech: { ...speech, stt: { ...speech.stt, loading: true, active: null } } };
    expect(input(values(), loading)).toContain('Loading…');
  });
});

describe('Settings spoken replies', () => {
  it('groups voices by language and plays a preview', () => {
    const html = output(values(), kokoroVoices);

    expect(html).toContain('<optgroup label="American English"><option value="af_heart" selected="">Heart, female</option></optgroup>');
    expect(html).toContain('<optgroup label="French (France)">');
    expect(html).toMatch(/<button[^>]*aria-label="Preview voice"(?![^>]*disabled="")/);
    expect(html).toContain('aria-valuetext="1×"');
  });

  it('offers Stop while a preview plays', () => {
    expect(output(values(), kokoroVoices, { previewState: 'speaking' })).toContain('aria-label="Stop preview"');
  });

  it('keeps a saved voice the list doesn’t hold', () => {
    expect(output(values({ 'speech.voice_id': 'custom_voice' }), kokoroVoices)).toContain('<option value="custom_voice" selected="">custom_voice</option>');
  });

  it('asks for a cloud engine’s key before listing its voices', () => {
    const html = output(
      values({ 'speech.tts_backend': 'elevenlabs', 'speech.voice_id': '' }),
      { kind: 'ready', list: { engine: 'elevenlabs', missing: 'key', selected: '', voices: [] } },
    );

    expect(html).toContain('Add a key to see this engine’s voices.');
    expect(html).toContain('id="settings-key-elevenlabs"');
    expect(html).toMatch(/<button[^>]*disabled=""[^>]*aria-label="Preview voice"|<button[^>]*aria-label="Preview voice"[^>]*disabled=""/);
    expect(html).toContain('>Unavailable<');
  });

  it('shows why the voices couldn’t load', () => {
    expect(output(values(), { kind: 'error', message: 'ElevenLabs rejected the API key' })).toContain('ElevenLabs rejected the API key');
  });
});

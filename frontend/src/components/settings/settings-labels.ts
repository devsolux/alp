import { localeTag, type Locale, type Translate } from '@/lib/locale';
import type {
  EmbeddingCoverage,
  EmbeddingModelOption,
  SpeechEngineInfo,
  VoiceOption,
} from '@/lib/api';

/** A language's name in the interface language, or the tag itself when the browser can't name it. */
export function languageName(tag: string, locale: Locale): string {
  if (!tag) return '';
  try {
    return new Intl.DisplayNames([localeTag(locale)], { type: 'language' }).of(tag) ?? tag;
  } catch {
    return tag;
  }
}

/** An engine as a menu item: its name and what it still needs, if anything. */
export function engineLabel(t: Translate, engine: SpeechEngineInfo): string {
  if (engine.missing === 'package') return t('{1} (not installed)', { 1: engine.name });
  if (engine.missing === 'key') return t('{1} (needs API key)', { 1: engine.name });
  return engine.local
    ? t('{1} (on this device)', { 1: engine.name })
    : t('{1} (cloud)', { 1: engine.name });
}

/** A voice as a menu item: its name, and whether it is female or male when the provider says. */
export function voiceLabel(t: Translate, voice: VoiceOption): string {
  if (voice.gender === 'female') return t('{1}, female', { 1: voice.name });
  if (voice.gender === 'male') return t('{1}, male', { 1: voice.name });
  return voice.name;
}

export interface VoiceGroup {
  /** The group heading: a language name, or empty for voices of no stated language. */
  label: string;
  voices: VoiceOption[];
}

/** Voices grouped by language, groups in the order their first voice appears. */
export function groupVoices(voices: readonly VoiceOption[], locale: Locale): VoiceGroup[] {
  const groups = new Map<string, VoiceOption[]>();
  for (const voice of voices) {
    const list = groups.get(voice.language);
    if (list) list.push(voice);
    else groups.set(voice.language, [voice]);
  }
  return [...groups].map(([language, list]) => ({ label: languageName(language, locale), voices: list }));
}

// A sample sentence in the voice's own language, so a preview shows how the
// voice really sounds. These are spoken, not interface text.
const PREVIEW_SENTENCES: Record<string, string> = {
  en: 'Hello! This is how I sound when I read your replies.',
  fr: 'Bonjour ! Voici ma voix quand je lis vos réponses.',
  it: 'Ciao! Ecco come suona la mia voce quando leggo le risposte.',
  es: '¡Hola! Así suena mi voz cuando leo tus respuestas.',
  pt: 'Olá! É assim que a minha voz soa quando leio as respostas.',
  de: 'Hallo! So klinge ich, wenn ich deine Antworten vorlese.',
  nl: 'Hallo! Zo klink ik als ik je antwoorden voorlees.',
  tr: 'Merhaba! Yanıtlarını okurken sesim böyle duyulur.',
  ru: 'Привет! Так звучит мой голос, когда я читаю ответы.',
  ar: 'مرحبًا! هكذا يبدو صوتي عندما أقرأ الردود.',
  zh: '你好！这是我朗读回复时的声音。',
  ja: 'こんにちは。これが返信を読み上げるときの私の声です。',
  hi: 'नमस्ते! जवाब पढ़ते समय मेरी आवाज़ ऐसी सुनाई देती है।',
};

/** What a voice preview says: a sentence in the voice's language, else the interface language's. */
export function previewSentence(voiceLanguage: string, interfaceLanguage: string): string {
  const base = (tag: string) => tag.split('-')[0].toLowerCase();
  return PREVIEW_SENTENCES[base(voiceLanguage)]
    ?? PREVIEW_SENTENCES[base(interfaceLanguage)]
    ?? PREVIEW_SENTENCES.en;
}

/** Languages Whisper recognises well, offered for dictation. */
export const DICTATION_LANGUAGES = [
  'ar', 'de', 'en', 'es', 'fr', 'hi', 'it', 'ja', 'ko', 'nl', 'pl', 'pt', 'ru', 'sv', 'tr', 'uk', 'zh',
] as const;

/** Dictation languages sorted by their name in the interface language, with `current` kept when unlisted. */
export function dictationLanguages(locale: Locale, current: string): { code: string; label: string }[] {
  const codes: string[] = [...DICTATION_LANGUAGES];
  if (current && !codes.includes(current)) codes.push(current);
  return codes
    .map((code) => ({ code, label: languageName(code, locale) }))
    .sort((a, b) => a.label.localeCompare(b.label, locale));
}

/** A size in megabytes or gigabytes, in the interface language's number format. */
export function formatMegabytes(megabytes: number, locale: Locale): string {
  const gigabytes = megabytes >= 1000;
  return new Intl.NumberFormat(localeTag(locale), {
    style: 'unit',
    unit: gigabytes ? 'gigabyte' : 'megabyte',
    maximumFractionDigits: gigabytes ? 1 : 0,
  }).format(gigabytes ? megabytes / 1000 : megabytes);
}

/**
 * An embedding model as a menu item. Only a running Ollama can say what it
 * has downloaded, so without one the name stands alone.
 */
export function embeddingModelLabel(t: Translate, model: EmbeddingModelOption, ollamaRunning: boolean): string {
  return model.installed || !ollamaRunning ? model.name : t('{1} (not downloaded)', { 1: model.name });
}

/** What an embedding model offers, from what ALP knows about it. */
export function embeddingModelDescription(t: Translate, model: EmbeddingModelOption | undefined): string {
  if (!model?.dimensions) return t('An embedding model downloaded in Ollama.');
  return model.multilingual
    ? t('{1} dimensions. Understands many languages.', { 1: model.dimensions })
    : t('{1} dimensions. Best with English text.', { 1: model.dimensions });
}

/** How much of the knowledge index the current model has embedded. */
export function coverageText(t: Translate, coverage: EmbeddingCoverage): string {
  if (coverage.total === 0) return t('Nothing indexed yet. Knowledge from connectors appears here.');
  if (coverage.current === coverage.total) {
    return t.plural(coverage.total, 'The only passage uses this model.', 'All {1} passages use this model.');
  }
  return t('{1} of {2} passages use this model. The rest are found by keyword until you re-embed them.', {
    1: coverage.current,
    2: coverage.total,
  });
}

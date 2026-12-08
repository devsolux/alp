import type { ModelInfo, ServerInfo, UsageData } from '../types';
import { mergeAvailableModels, type CloudCatalog } from './active-models';
import { serializeToolCallArguments } from './tool-call';
import { timeZoneHeaders } from './timezone';
import { readSseStream } from '@/lib/sse-parser';

declare global {
  interface Window {
    __TAURI_INTERNALS__?: unknown;
  }
}

export const isTauri = () => typeof window !== 'undefined' && !!window.__TAURI_INTERNALS__;

// ---------------------------------------------------------------------------
// External links
// ---------------------------------------------------------------------------

/**
 * The absolute web URL a link may open outside the app, or null. The desktop
 * shell opens https URLs only (`plugins.shell.open` in tauri.conf.json), so
 * plain http is accepted in the browser alone. Links with credentials in the
 * authority (`https://bank.example@evil.example`) are refused: they exist to
 * disguise the real host.
 */
export function externalWebUrl(href: string, desktop: boolean = isTauri()): string | null {
  let url: URL;
  try {
    url = new URL(href);
  } catch {
    return null;
  }
  const allowed = desktop ? ['https:'] : ['http:', 'https:'];
  if (!allowed.includes(url.protocol) || url.username || url.password) return null;
  return url.href;
}

/**
 * Opens a web link outside the app window: the system browser in the desktop
 * app, a new tab without an opener in the browser.
 */
export async function openExternalUrl(href: string): Promise<void> {
  const desktop = isTauri();
  const url = externalWebUrl(href, desktop);
  if (!url) {
    throw new Error(
      desktop ? 'Only https links can be opened from the desktop app.' : 'Only web links can be opened.',
    );
  }
  if (desktop) {
    const { open } = await import('@tauri-apps/plugin-shell');
    await open(url);
    return;
  }
  window.open(url, '_blank', 'noopener,noreferrer');
}

export type CloudKeyStatus = Record<string, boolean>;

export async function getCloudKeyStatus(): Promise<CloudKeyStatus> {
  if (!isTauri()) return {};
  try {
    const { invoke } = await import('@tauri-apps/api/core');
    const rows = await invoke<Array<{ key: string; set: boolean }>>('get_cloud_key_status');
    return Object.fromEntries(rows.map((row) => [row.key, row.set]));
  } catch (e: any) {
    throw new Error(e?.message ?? e ?? 'Failed to read cloud key status');
  }
}

export async function saveCloudKey(keyName: string, keyValue: string): Promise<void> {
  if (!isTauri()) {
    throw new Error('Cloud API keys can be saved in the desktop app only.');
  }
  try {
    const { invoke } = await import('@tauri-apps/api/core');
    await invoke('save_cloud_key', { keyName, keyValue });
  } catch (e: any) {
    throw new Error(e?.message ?? e ?? 'Failed to save cloud key');
  }
}

// Cached API base URL fetched from the Tauri backend at startup.
// This avoids hardcoding the port — the Rust backend is the single
// source of truth for ALP_PORT.
let _tauriApiBase: string | null = null;

/** Pre-fetch the API base URL from the Tauri backend (call once at init). */
export async function initApiBase(): Promise<void> {
  if (!isTauri()) return;
  try {
    const { invoke } = await import('@tauri-apps/api/core');
    _tauriApiBase = await invoke<string>('get_api_base');
  } catch {
    // If the command fails, fall through to the default base URL.
  }
}

const DESKTOP_API_FALLBACK = 'http://127.0.0.1:8000';

const getSettingsApiUrl = (): string => {
  try {
    const raw = localStorage.getItem('alp-settings');
    if (raw) {
      const parsed = JSON.parse(raw);
      if (parsed.apiUrl) return parsed.apiUrl.replace(/\/+$/, '');
    }
  } catch {}
  return '';
};

export const getBase = (): string => {
  const settingsUrl = getSettingsApiUrl();
  if (settingsUrl) return settingsUrl;
  if (import.meta.env.VITE_API_URL) return import.meta.env.VITE_API_URL;
  if (isTauri()) return _tauriApiBase || DESKTOP_API_FALLBACK;
  return '';
};

// Resolve the local server API key (ALP_API_KEY). When `alp serve`
// is started with a key, AuthMiddleware 401s every /v1 and /api request that
// lacks a Bearer token — so the frontend must send it (#266). Sourced from the
// same settings blob as the API URL, with an optional build-time env override.
// Returns '' when unset, so a keyless local server keeps working unchanged.
export const getApiKey = (): string => {
  try {
    const raw = localStorage.getItem('alp-settings');
    if (raw) {
      const parsed = JSON.parse(raw);
      if (parsed.apiKey) return String(parsed.apiKey);
    }
  } catch {}
  if (import.meta.env.VITE_ALP_API_KEY) {
    return import.meta.env.VITE_ALP_API_KEY as string;
  }
  return '';
};

// Build request headers with the Bearer Authorization token when a local key
// is configured, merging any caller-supplied headers. Adds no Authorization
// header when no key is set, so keyless local dev is byte-for-byte unchanged.
export const authHeaders = (
  extra: Record<string, string> = {},
): Record<string, string> => {
  const key = getApiKey();
  return key ? { ...extra, Authorization: `Bearer ${key}` } : { ...extra };
};

// Centralized fetch for the local server: prepends getBase() and injects the
// Bearer auth header (when a key is set) on every call. Using this everywhere
// guarantees no /v1 or /api request is sent without auth: a direct fetch()
// omits the header and gets a 401 (#266). `path` can be a
// server-relative path or an absolute URL on the configured API server.
// Never forward that server's credentials to another origin or app prefix.
const resolveApiUrl = (path: string): string => {
  if (path.startsWith('//') || path.includes('\\') || /[\u0000-\u001f\u007f]/.test(path) || path.trim() !== path) {
    throw new Error('Invalid API request URL');
  }
  const base = getBase().replace(/\/+$/, '');
  const page = typeof window !== 'undefined' && window.location?.href
    ? window.location.href : 'http://localhost/';
  const boundary = new URL(base || '/', page);
  const absolute = /^[a-z][a-z0-9+.-]*:/i.test(path);
  const url = absolute ? path : `${base}${path.startsWith('/') ? '' : '/'}${path}`;
  const target = new URL(url, page);
  const prefix = boundary.pathname.replace(/\/+$/, '');
  const insidePrefix = (pathname: string) => pathname === prefix || pathname.startsWith(`${prefix}/`);
  const decodedPath = prefix
    ? new URL(decodeURIComponent(target.pathname), target.origin).pathname : target.pathname;
  if (
    !['http:', 'https:'].includes(target.protocol)
    || target.origin !== boundary.origin
    || target.username || target.password
    || boundary.username || boundary.password || boundary.search || boundary.hash
    || (prefix && (!insidePrefix(target.pathname) || !insidePrefix(decodedPath)))
  ) {
    throw new Error('API request must stay on the configured server');
  }
  return url;
};

export const apiFetch = async (
  path: string,
  init: RequestInit = {},
): Promise<Response> => {
  const url = resolveApiUrl(path);
  const headers = authHeaders(
    (init.headers as Record<string, string> | undefined) ?? {},
  );
  return fetch(url, { ...init, headers });
};

async function tauriInvoke<T>(command: string, args: Record<string, unknown> = {}): Promise<T> {
  const { invoke } = await import('@tauri-apps/api/core');
  const apiUrl = getBase();
  return invoke<T>(command, { apiUrl, ...args });
}

// ---------------------------------------------------------------------------
// Setup status (desktop only)
// ---------------------------------------------------------------------------

export interface SetupStatus {
  phase: string;
  /** English progress text; the UI shows a translation of `detail_code` instead. */
  detail: string;
  ollama_ready: boolean;
  server_ready: boolean;
  model_ready: boolean;
  /** English error text, shown as is when `error_code` is null. */
  error: string | null;
  source: 'unconfigured' | InferenceSource['kind'];
  requires_source: boolean;
  /** Stable code for the current step, such as `downloading_model`. */
  detail_code: string;
  /** The model, host or provider the current step names. */
  detail_value: string | null;
  /** Stable code for an error the UI can explain, such as `ollama_unavailable`. */
  error_code: string | null;
  /** The host or provider an `error_code` names. */
  error_value: string | null;
}

export async function getSetupStatus(): Promise<SetupStatus | null> {
  if (!isTauri()) return null;
  try {
    const { invoke } = await import('@tauri-apps/api/core');
    return await invoke<SetupStatus>('get_setup_status');
  } catch {
    return null;
  }
}

/** Start desktop services after an inference source has been persisted. */
export async function startBackend(): Promise<void> {
  if (!isTauri()) throw new Error('The desktop backend is available in the desktop app only.');
  try {
    const { invoke } = await import('@tauri-apps/api/core');
    await invoke<void>('start_backend');
  } catch (e: any) {
    throw new Error(e?.message ?? e ?? 'Failed to start the desktop backend');
  }
}

/** Stop an in-flight setup and return the desktop to its inert source chooser. */
export async function resetInferenceSource(): Promise<void> {
  if (!isTauri()) throw new Error('Inference setup recovery is available in the desktop app only.');
  try {
    const { invoke } = await import('@tauri-apps/api/core');
    await invoke<void>('reset_inference_source');
  } catch (e: any) {
    throw new Error(e?.message ?? e ?? 'Failed to reset inference setup');
  }
}

// ---------------------------------------------------------------------------
// Desktop updates
// ---------------------------------------------------------------------------

/** A stable release newer than the running desktop app. */
export interface DesktopUpdate {
  version: string;
  currentVersion: string;
  notes: string | null;
}

export type DesktopUpdateProgress =
  | { event: 'started'; data: { contentLength: number | null } }
  | { event: 'progress'; data: { chunkLength: number } }
  | { event: 'finished' };

/**
 * Checks the desktop app's stable update channel. Resolves to `null` when the app is up to
 * date, and outside the desktop app. The shell decides what counts as an update: a stable
 * release newer than the running version, never an edge build or a downgrade.
 */
export async function checkForDesktopUpdate(): Promise<DesktopUpdate | null> {
  if (!isTauri()) return null;
  try {
    const { invoke } = await import('@tauri-apps/api/core');
    return await invoke<DesktopUpdate | null>('check_for_update');
  } catch (e: any) {
    throw new Error(e?.message ?? e ?? 'Could not check for updates');
  }
}

/** Downloads, verifies and installs the update the last check found. */
export async function installDesktopUpdate(
  onProgress?: (progress: DesktopUpdateProgress) => void,
): Promise<void> {
  if (!isTauri()) throw new Error('Updates are installed by the desktop app only.');
  try {
    const { Channel, invoke } = await import('@tauri-apps/api/core');
    const onEvent = new Channel<DesktopUpdateProgress>();
    if (onProgress) onEvent.onmessage = onProgress;
    await invoke<void>('install_update', { onEvent });
  } catch (e: any) {
    throw new Error(e?.message ?? e ?? 'Could not install the update');
  }
}

/** Restarts the desktop app, which finishes an installed update. */
export async function relaunchDesktopApp(): Promise<void> {
  if (!isTauri()) return;
  const { relaunch } = await import('@tauri-apps/plugin-process');
  await relaunch();
}

// ---------------------------------------------------------------------------
// API functions
// ---------------------------------------------------------------------------

export async function fetchModels(): Promise<ModelInfo[]> {
  if (isTauri()) {
    try {
      const result = await tauriInvoke<{ data?: ModelInfo[] }>('fetch_models');
      return result?.data || [];
    } catch {
      // Fall through to fetch
    }
  }
  const res = await apiFetch(`/v1/models`);
  if (!res.ok) throw new Error(`Failed to fetch models: ${res.status}`);
  const data = await res.json();
  return data.data || [];
}

/**
 * Each cloud provider's models: live from the provider when the server has
 * its key, the built-in list otherwise (`source` says which). `refresh` asks
 * the providers again.
 */
export async function fetchCloudModels(refresh = false): Promise<CloudCatalog[]> {
  const res = await apiFetch(`/v1/cloud/models${refresh ? '?refresh=true' : ''}`);
  if (!res.ok) throw new Error(`Failed to fetch cloud models: ${res.status}`);
  const data = await res.json();
  return Array.isArray(data?.providers) ? data.providers : [];
}

/**
 * Every model the server can run now: its own list, then the catalog of each
 * cloud provider it has a key for. A server without the cloud catalog still
 * yields its own list; a failed `/v1/models` is an error.
 */
export async function loadAvailableModels(refresh = false): Promise<ModelInfo[]> {
  const [server, catalogs] = await Promise.all([
    fetchModels(),
    fetchCloudModels(refresh).catch((): CloudCatalog[] => []),
  ]);
  return mergeAvailableModels(server, catalogs);
}

export async function fetchRecommendedModel(): Promise<{ model: string; reason: string }> {
  const res = await apiFetch(`/v1/recommended-model`);
  if (!res.ok) return { model: '', reason: 'Failed to fetch' };
  return res.json();
}

export async function pullModel(modelName: string): Promise<void> {
  // In Tauri, go through the Rust backend directly (avoids CORS / timeout
  // issues with long model downloads via fetch).
  if (isTauri()) {
    try {
      const { invoke } = await import('@tauri-apps/api/core');
      await invoke('pull_ollama_model', { modelName });
      return;
    } catch (e: any) {
      throw new Error(e?.message || e || 'Download failed');
    }
  }
  const res = await apiFetch(`/v1/models/pull`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ model: modelName }),
  });
  if (!res.ok) {
    const detail = await res.text().catch(() => res.statusText);
    throw new Error(`Failed to pull model: ${detail}`);
  }
}

export async function deleteModel(modelName: string): Promise<void> {
  if (isTauri()) {
    try {
      const { invoke } = await import('@tauri-apps/api/core');
      await invoke('delete_ollama_model', { modelName });
      return;
    } catch (e: any) {
      throw new Error(e?.message || e || 'Delete failed');
    }
  }
  const res = await apiFetch(`/v1/models/${encodeURIComponent(modelName)}`, {
    method: 'DELETE',
  });
  if (!res.ok) {
    const detail = await res.text().catch(() => res.statusText);
    throw new Error(`Failed to delete model: ${detail}`);
  }
}

/**
 * Ask the server to load a model ahead of the first message.
 *
 * The server decides whether there is anything to load: it warms models that
 * an Ollama engine serves and answers `skipped` for every other engine, such
 * as a cloud provider or NVIDIA NIM.
 */
export async function preloadModel(modelName: string): Promise<'loaded' | 'skipped'> {
  const res = await apiFetch(`/v1/models/load`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ model: modelName }),
  });
  if (!res.ok) {
    const detail = await res.text().catch(() => res.statusText);
    throw new Error(`Failed to load model: ${detail}`);
  }
  const data = (await res.json()) as { status?: string };
  return data.status === 'loaded' ? 'loaded' : 'skipped';
}

/** The session's local token usage, with the energy and FLOPs comparison. */
export async function fetchUsage(): Promise<UsageData> {
  const res = await apiFetch(`/v1/usage`);
  if (!res.ok) throw new Error(`Failed to fetch usage: ${res.status}`);
  return res.json();
}

export async function fetchServerInfo(): Promise<ServerInfo> {
  const res = await apiFetch(`/v1/info`);
  if (!res.ok) throw new Error(`Failed to fetch server info: ${res.status}`);
  return res.json();
}

export async function checkHealth(): Promise<boolean> {
  if (isTauri()) {
    try {
      await tauriInvoke('check_health', { apiUrl: getBase() });
      return true;
    } catch {
      return false;
    }
  }
  // In the browser, hit /health relative to the page origin so the request
  // flows through whatever path is already serving the SPA — the Vite
  // proxy in dev, FastAPI's static mount in prod. This avoids the
  // false-negative "Cannot reach backend" banner when getBase() points at
  // an absolute URL the browser can't reach directly.
  //
  // If /health itself fails for any reason (proxy quirk, stale service
  // worker, etc.) fall back to an arbitrary API endpoint we know the rest
  // of the app polls successfully. If THAT also fails we genuinely can't
  // reach the backend.
  const probe = async (url: string): Promise<boolean> => {
    try {
      const res = await fetch(url, { cache: 'no-store' });
      return res.ok;
    } catch {
      return false;
    }
  };
  // In browser mode Vite serves the SPA on a different port than the API.
  // Probe the configured API base first; the relative fallback supports
  // production deployments where both are served from one origin.
  const base = getBase().replace(/\/+$/, '');
  if (base && await probe(`${base}/health`)) return true;
  if (await probe('/health')) return true;
  if (base && await probe(`${base}/v1/connectors`)) return true;
  return probe('/v1/connectors');
}

export async function fetchEnergy(): Promise<unknown> {
  if (isTauri()) {
    try {
      return await tauriInvoke('fetch_energy', { apiUrl: getBase() });
    } catch {}
  }
  const res = await apiFetch(`/v1/telemetry/energy`);
  if (!res.ok) throw new Error(`Failed: ${res.status}`);
  return res.json();
}

export async function fetchTelemetry(): Promise<unknown> {
  if (isTauri()) {
    try {
      return await tauriInvoke('fetch_telemetry', { apiUrl: getBase() });
    } catch {}
  }
  const res = await apiFetch(`/v1/telemetry/stats`);
  if (!res.ok) throw new Error(`Failed: ${res.status}`);
  return res.json();
}

/** One step of a trace. The server flattens its input, output and metadata into `data`. */
export interface TraceStep {
  step_type: string;
  duration_ms?: number;
  data?: Record<string, unknown>;
}

export interface TraceSummary {
  id: string;
  query: string;
  steps: TraceStep[];
  /** ISO 8601 start time; null when the trace never recorded one. */
  created_at: string | null;
}

export async function fetchTraces(limit: number = 50): Promise<TraceSummary[]> {
  if (isTauri()) {
    try {
      const data = await tauriInvoke<{ traces?: TraceSummary[] }>('fetch_traces', { apiUrl: getBase(), limit });
      return data?.traces ?? [];
    } catch {}
  }
  const res = await apiFetch(`/v1/traces?limit=${limit}`);
  if (!res.ok) throw new Error(`Failed: ${res.status}`);
  const data = await res.json();
  return data.traces ?? [];
}

// ---------------------------------------------------------------------------
// Speech
// ---------------------------------------------------------------------------

export interface TranscriptionResult {
  text: string;
  language: string | null;
  confidence: number | null;
  duration_seconds: number;
}

export interface SpeechHealth {
  available: boolean;
  backend?: string;
  reason?: string;
}

export async function transcribeAudio(
  audioBlob: Blob,
  filename = 'recording.webm',
  opts: { hotwords?: string; language?: string } = {},
): Promise<TranscriptionResult> {
  if (isTauri()) {
    try {
      const buffer = await audioBlob.arrayBuffer();
      return await tauriInvoke<TranscriptionResult>('transcribe_audio', {
        audioData: Array.from(new Uint8Array(buffer)),
        filename,
        hotwords: opts.hotwords ?? null,
        language: opts.language ?? null,
        apiKey: getApiKey() || null,
      });
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      throw new Error(msg || 'Transcription failed');
    }
  }
  const formData = new FormData();
  formData.append('file', audioBlob, filename);
  if (opts.hotwords) formData.append('hotwords', opts.hotwords);
  if (opts.language) formData.append('language', opts.language);
  const res = await apiFetch(`/v1/speech/transcribe`, {
    method: 'POST',
    body: formData,
  });
  if (!res.ok) {
    let detail = "";
    try {
      const body = await res.json();
      detail = typeof body.detail === 'string' ? body.detail : "";
    } catch {
      // Keep the status-only message below when the body is not JSON.
    }
    throw new Error(detail || `Transcription failed: ${res.status}`);
  }
  return res.json();
}

export interface TtsHealth {
  available: boolean;
  backend?: string;
  voice_id?: string;
  speed?: number;
  reason?: string;
}

export async function synthesizeSpeech(
  text: string,
  opts: { voiceId?: string; speed?: number; signal?: AbortSignal } = {},
): Promise<Blob> {
  const res = await apiFetch(`/v1/speech/synthesize`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ text, voice_id: opts.voiceId, speed: opts.speed }),
    signal: opts.signal,
  });
  if (!res.ok) {
    let detail = '';
    try {
      const body = await res.json();
      detail = typeof body.detail === 'string' ? body.detail : '';
    } catch {
      // Keep the status-only message below when the body is not JSON.
    }
    throw new Error(detail || `Speech synthesis failed: ${res.status}`);
  }
  return res.blob();
}

export async function fetchTtsHealth(): Promise<TtsHealth> {
  const res = await apiFetch(`/v1/speech/tts/health`);
  if (!res.ok) return { available: false };
  return res.json();
}

export async function fetchSpeechHealth(): Promise<SpeechHealth> {
  if (isTauri()) {
    try {
      return await tauriInvoke<SpeechHealth>('speech_health');
    } catch {
      return { available: false };
    }
  }
  const res = await apiFetch(`/v1/speech/health`);
  if (!res.ok) return { available: false };
  return res.json();
}

// ---------------------------------------------------------------------------
// Server settings (`/v1/settings`): written to config.toml and applied live
// ---------------------------------------------------------------------------

/** The settings `PATCH /v1/settings` accepts, by their config.toml key. */
export interface ServerSettings {
  'tools.storage.embedding_model': string;
  'agent.context_from_memory': boolean;
  'tools.storage.context_top_k': number;
  'tools.storage.context_min_score': number;
  'tools.storage.context_max_tokens': number;
  'speech.backend': string;
  'speech.model': string;
  'speech.language': string;
  'speech.tts_backend': string;
  'speech.voice_id': string;
  'speech.voice_speed': number;
}

export interface ServerSettingsUpdate {
  values: ServerSettings;
  changed: (keyof ServerSettings)[];
  /** Keys the running server applies only after a restart. */
  restart_required: (keyof ServerSettings)[];
}

/** A rejected settings change. `fields` holds the server's reason for each key. */
export class SettingsError extends Error {
  fields: Partial<Record<keyof ServerSettings, string>>;

  constructor(message: string, fields: Partial<Record<keyof ServerSettings, string>> = {}) {
    super(message);
    this.name = 'SettingsError';
    this.fields = fields;
  }
}

/** The server's `detail` text, or `fallback` when the body has none. */
async function errorDetail(res: Response, fallback: string): Promise<string> {
  try {
    const body = await res.json();
    if (typeof body?.detail === 'string' && body.detail) return body.detail;
    if (typeof body?.detail?.message === 'string' && body.detail.message) return body.detail.message;
  } catch {
    // Not JSON: use the fallback below.
  }
  return `${fallback} (HTTP ${res.status})`;
}

async function settingsRequest(path: string, init?: RequestInit): Promise<Response> {
  try {
    return await apiFetch(path, init);
  } catch {
    throw new Error('Could not reach the ALP API. Check the server status and API URL, then retry.');
  }
}

export async function fetchServerSettings(): Promise<ServerSettings> {
  const res = await settingsRequest('/v1/settings');
  if (!res.ok) throw new Error(await errorDetail(res, 'Settings request failed'));
  const body = await res.json();
  return body.values;
}

export async function saveServerSettings(values: Partial<ServerSettings>): Promise<ServerSettingsUpdate> {
  const res = await settingsRequest('/v1/settings', {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ values }),
  });
  if (res.status === 422) {
    let fields: Record<string, string> = {};
    let message = '';
    try {
      const body = await res.json();
      if (typeof body?.detail === 'string') message = body.detail;
      else if (body?.detail?.errors && typeof body.detail.errors === 'object') fields = body.detail.errors;
    } catch {
      // Keep the generic message.
    }
    const reasons = Object.entries(fields).map(([key, reason]) => `${key} ${reason}`);
    throw new SettingsError(message || reasons.join('; ') || 'The server rejected this setting.', fields);
  }
  if (!res.ok) throw new Error(await errorDetail(res, 'Couldn’t save the setting'));
  return res.json();
}

export interface EmbeddingModelOption {
  name: string;
  installed: boolean;
  recommended: boolean;
  dimensions: number | null;
  multilingual: boolean | null;
  /** Download size in bytes, for downloaded models. */
  size: number | null;
}

export interface EmbeddingCoverage {
  /** Passages with text to embed. */
  total: number;
  /** Embedded by the current model: searched by meaning. */
  current: number;
  /** Embedded by another model: searched by keyword until re-embedded. */
  stale: number;
  /** Never embedded: searched by keyword. */
  missing: number;
}

export interface ReindexProgress {
  state: 'idle' | 'running' | 'complete' | 'failed' | 'cancelled';
  model_version: string;
  done: number;
  total: number;
  error: string;
  started_at: number | null;
  finished_at: number | null;
}

export interface EmbeddingStatus {
  model: string;
  model_version: string;
  /** The Ollama server that embeds. */
  host: string;
  ollama_running: boolean;
  /** Whether Ollama has the configured model downloaded. */
  installed: boolean;
  models: EmbeddingModelOption[];
  coverage: EmbeddingCoverage;
  reindex: ReindexProgress;
}

export async function fetchEmbeddingStatus(): Promise<EmbeddingStatus> {
  const res = await settingsRequest('/v1/settings/embeddings');
  if (!res.ok) throw new Error(await errorDetail(res, 'Embedding status request failed'));
  return res.json();
}

export async function startReindex(): Promise<ReindexProgress> {
  const res = await settingsRequest('/v1/settings/embeddings/reindex', { method: 'POST' });
  if (!res.ok) throw new Error(await errorDetail(res, 'Couldn’t start re-embedding'));
  return res.json();
}

export async function cancelReindex(): Promise<ReindexProgress> {
  const res = await settingsRequest('/v1/settings/embeddings/reindex', { method: 'DELETE' });
  if (!res.ok) throw new Error(await errorDetail(res, 'Couldn’t stop re-embedding'));
  return res.json();
}

export interface SpeechEngineInfo {
  id: string;
  name: string;
  local: boolean;
  /** What the engine lacks: its Python package, its API key, or nothing. */
  missing: '' | 'package' | 'key';
  /** The environment variable a cloud engine reads its key from. */
  key_name: string;
}

export interface WhisperModelInfo {
  name: string;
  size_mb: number;
}

export interface SpeechSettings {
  stt: {
    engine: string;
    model: string;
    language: string;
    /** The engine transcribing now, or null when none could start. */
    active: string | null;
    loading: boolean;
    error: string;
    engines: SpeechEngineInfo[];
    models: WhisperModelInfo[];
  };
  tts: {
    engine: string;
    voice_id: string;
    speed: number;
    /** The engine speaking now, or null before the first spoken reply. */
    active: string | null;
    engines: SpeechEngineInfo[];
  };
}

export interface VoiceOption {
  id: string;
  name: string;
  /** BCP 47 tag, empty when the provider doesn't say. */
  language: string;
  gender: '' | 'female' | 'male';
}

export interface VoiceList {
  engine: string;
  missing: SpeechEngineInfo['missing'];
  selected: string;
  voices: VoiceOption[];
}

export async function fetchSpeechSettings(): Promise<SpeechSettings> {
  const res = await settingsRequest('/v1/settings/speech');
  if (!res.ok) throw new Error(await errorDetail(res, 'Speech settings request failed'));
  return res.json();
}

/** Makes the server pick up changed speech keys: voice output and dictation restart. */
export async function reloadSpeech(): Promise<SpeechSettings> {
  const res = await settingsRequest('/v1/settings/speech/reload', { method: 'POST' });
  if (!res.ok) throw new Error(await errorDetail(res, 'Couldn’t reload speech'));
  return res.json();
}

export async function fetchVoices(engine: string): Promise<VoiceList> {
  const res = await settingsRequest(`/v1/settings/speech/voices?engine=${encodeURIComponent(engine)}`);
  if (!res.ok) throw new Error(await errorDetail(res, 'Voice list request failed'));
  return res.json();
}

// ---------------------------------------------------------------------------
// Agent Manager
// ---------------------------------------------------------------------------

export interface ManagedAgentConfig extends Record<string, unknown> {
  schedule_type?: string;
  schedule_value?: string | number;
  /** Lifetime token budget; 0 or absent means no budget. */
  max_total_tokens?: number;
}

export interface ManagedAgent {
  id: string;
  name: string;
  agent_type: string;
  config: ManagedAgentConfig;
  status: 'idle' | 'running' | 'paused' | 'error' | 'archived' | 'needs_attention' | 'budget_exceeded' | 'stalled';
  summary_memory: string;
  created_at: number;
  updated_at: number;
  // Runtime stats
  total_runs?: number;
  total_tokens?: number;
  input_tokens?: number;
  output_tokens?: number;
  last_run_at?: number | null;
  // Learning
  learning_enabled?: boolean;
  // Live progress
  current_activity?: string;
}

export interface AgentTask {
  id: string;
  agent_id: string;
  description: string;
  status: 'pending' | 'active' | 'completed' | 'failed';
  progress: Record<string, unknown>;
  findings: unknown[];
  created_at: number;
}

export interface ChannelBinding {
  id: string;
  agent_id: string;
  channel_type: string;
  config: Record<string, unknown>;
  session_id: string;
  routing_mode: string;
}

export interface AgentTemplate {
  id: string;
  name: string;
  description: string;
  source: 'built-in' | 'user';
  agent_type: string;
  [key: string]: unknown;
}

export interface PersistedToolCall {
  tool: string;
  arguments: string;
  result?: string;
  success?: boolean;
  latency?: number;
}

export interface AgentMessage {
  id: string;
  agent_id: string;
  direction: 'user_to_agent' | 'agent_to_user';
  content: string;
  mode: 'immediate' | 'queued';
  status: 'pending' | 'delivered' | 'responded';
  created_at: number;
  tool_calls?: PersistedToolCall[] | null;
}

export async function fetchManagedAgents(): Promise<ManagedAgent[]> {
  const res = await apiFetch(`/v1/managed-agents`);
  if (!res.ok) throw new Error(`Failed: ${res.status}`);
  const data = await res.json();
  return data.agents || [];
}

export async function fetchManagedAgent(agentId: string): Promise<ManagedAgent> {
  const res = await apiFetch(`/v1/managed-agents/${agentId}`);
  if (!res.ok) throw new Error(`Failed: ${res.status}`);
  return res.json();
}

export async function createManagedAgent(body: {
  name: string;
  agent_type?: string;
  template_id?: string;
  config?: Record<string, unknown>;
}): Promise<ManagedAgent> {
  const res = await apiFetch(`/v1/managed-agents`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (!res.ok) throw new Error(`Failed: ${res.status}`);
  return res.json();
}

export async function updateManagedAgent(
  agentId: string,
  body: Partial<{ name: string; agent_type: string; config: Record<string, unknown> }>,
): Promise<ManagedAgent> {
  const res = await apiFetch(`/v1/managed-agents/${agentId}`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (!res.ok) throw new Error(`Failed: ${res.status}`);
  return res.json();
}

export async function deleteManagedAgent(agentId: string): Promise<void> {
  const res = await apiFetch(`/v1/managed-agents/${agentId}`, { method: 'DELETE' });
  if (!res.ok) throw new Error(`Failed: ${res.status}`);
}

export async function pauseManagedAgent(agentId: string): Promise<void> {
  const res = await apiFetch(`/v1/managed-agents/${agentId}/pause`, { method: 'POST' });
  if (!res.ok) throw new Error(`Failed: ${res.status}`);
}

export async function resumeManagedAgent(agentId: string): Promise<void> {
  const res = await apiFetch(`/v1/managed-agents/${agentId}/resume`, { method: 'POST' });
  if (!res.ok) throw new Error(`Failed: ${res.status}`);
}

export async function fetchAgentTasks(agentId: string): Promise<AgentTask[]> {
  const res = await apiFetch(`/v1/managed-agents/${agentId}/tasks`);
  if (!res.ok) throw new Error(`Failed: ${res.status}`);
  const data = await res.json();
  return data.tasks || [];
}

export async function createAgentTask(agentId: string, description: string): Promise<AgentTask> {
  const res = await apiFetch(`/v1/managed-agents/${agentId}/tasks`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ description }),
  });
  if (!res.ok) throw new Error(`Failed: ${res.status}`);
  return res.json();
}

export async function fetchAgentChannels(agentId: string): Promise<ChannelBinding[]> {
  const res = await apiFetch(`/v1/managed-agents/${agentId}/channels`);
  if (!res.ok) throw new Error(`Failed: ${res.status}`);
  const data = await res.json();
  return data.bindings || [];
}

export async function bindAgentChannel(
  agentId: string,
  channelType: string,
  config?: Record<string, unknown>,
): Promise<ChannelBinding> {
  const res = await apiFetch(`/v1/managed-agents/${agentId}/channels`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      channel_type: channelType,
      config: config || {},
      routing_mode: 'dedicated',
    }),
  });
  if (!res.ok) throw new Error(`Failed: ${res.status}`);
  return res.json();
}

export async function unbindAgentChannel(
  agentId: string,
  bindingId: string,
): Promise<void> {
  const res = await apiFetch(`/v1/managed-agents/${agentId}/channels/${bindingId}`, {
    method: 'DELETE',
  });
  if (!res.ok) throw new Error(`Failed: ${res.status}`);
}

// -- SendBlue auto-setup helpers ------------------------------------------

export async function sendblueVerify(
  apiKeyId: string,
  apiSecretKey: string,
): Promise<{ valid: boolean; numbers: string[]; raw: unknown }> {
  const res = await apiFetch(`/v1/channels/sendblue/verify`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ api_key_id: apiKeyId, api_secret_key: apiSecretKey }),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({ detail: res.statusText }));
    throw new Error(err.detail || `Verification failed: ${res.status}`);
  }
  return res.json();
}

export async function sendblueRegisterWebhook(
  apiKeyId: string,
  apiSecretKey: string,
  webhookUrl: string,
): Promise<{ registered: boolean; status: number }> {
  const res = await apiFetch(`/v1/channels/sendblue/register-webhook`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      api_key_id: apiKeyId,
      api_secret_key: apiSecretKey,
      webhook_url: webhookUrl,
    }),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({ detail: res.statusText }));
    throw new Error(err.detail || `Webhook registration failed: ${res.status}`);
  }
  return res.json();
}

export async function sendblueTest(
  apiKeyId: string,
  apiSecretKey: string,
  fromNumber: string,
  toNumber: string,
): Promise<{ sent: boolean; status: number }> {
  const res = await apiFetch(`/v1/channels/sendblue/test`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      api_key_id: apiKeyId,
      api_secret_key: apiSecretKey,
      from_number: fromNumber,
      to_number: toNumber,
    }),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({ detail: res.statusText }));
    throw new Error(err.detail || `Test message failed: ${res.status}`);
  }
  return res.json();
}

export async function sendblueHealth(): Promise<{ channel_connected: boolean; bridge_wired: boolean; ready: boolean }> {
  const res = await apiFetch(`/v1/channels/sendblue/health`);
  if (!res.ok) return { channel_connected: false, bridge_wired: false, ready: false };
  return res.json();
}

export async function fetchTemplates(): Promise<AgentTemplate[]> {
  const res = await apiFetch(`/v1/templates`);
  if (!res.ok) throw new Error(`Failed: ${res.status}`);
  const data = await res.json();
  return data.templates || [];
}

export async function runManagedAgent(agentId: string): Promise<void> {
  const res = await apiFetch(`/v1/managed-agents/${agentId}/run`, {
    method: 'POST',
    headers: timeZoneHeaders(),
  });
  if (!res.ok) {
    const body = await res.json().catch(() => ({ detail: res.statusText }));
    throw new Error(body.detail || `Failed: ${res.status}`);
  }
}

export async function recoverManagedAgent(agentId: string): Promise<{ recovered: boolean; checkpoint: unknown }> {
  const res = await apiFetch(`/v1/managed-agents/${agentId}/recover`, { method: 'POST' });
  if (!res.ok) {
    const body = await res.json().catch(() => ({ detail: res.statusText }));
    throw new Error(body.detail || `Failed: ${res.status}`);
  }
  return res.json();
}

export async function fetchAgentState(agentId: string): Promise<{
  agent: ManagedAgent;
  tasks: AgentTask[];
  channels: ChannelBinding[];
  messages: AgentMessage[];
  checkpoint: unknown;
}> {
  const res = await apiFetch(`/v1/managed-agents/${agentId}/state`);
  if (!res.ok) throw new Error(`Failed: ${res.status}`);
  return res.json();
}

export interface AgentToolCallStart {
  tool: string;
  arguments: string;
}

export interface AgentToolCallEnd {
  tool: string;
  success: boolean;
  latency: number;
  result?: string;
}

export async function sendAgentMessage(
  agentId: string,
  content: string,
  mode: 'immediate' | 'queued' = 'queued',
  callbacks?: {
    onProgress?: (label: string) => void;
    onContentDelta?: (delta: string, fullContent: string) => void;
    onToolCallStart?: (info: AgentToolCallStart) => void;
    onToolCallEnd?: (info: AgentToolCallEnd) => void;
    onDone?: (fullContent: string, usage?: Record<string, number>, telemetry?: Record<string, unknown>) => void;
  },
): Promise<AgentMessage> {
  const res = await apiFetch(`/v1/managed-agents/${agentId}/messages`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', ...timeZoneHeaders() },
    body: JSON.stringify({ content, mode, stream: true }),
  });
  if (!res.ok) throw new Error(`Failed: ${res.status}`);

  // If streaming, consume the SSE response so the agent runs
  const contentType = res.headers.get('content-type') || '';
  if (contentType.includes('text/event-stream') && res.body) {
    let fullContent = '';
    let lastUsage: Record<string, number> | undefined;
    let lastTelemetry: Record<string, unknown> | undefined;
    try {
      for await (const { event: evName, data } of readSseStream(res.body)) {
        if (data === '[DONE]') continue;

        if (evName === 'tool_call_start') {
          try {
            const parsed = JSON.parse(data);
            callbacks?.onToolCallStart?.({
              tool: parsed.tool,
              arguments: serializeToolCallArguments(parsed.arguments),
            });
          } catch {
            /* skip */
          }
          continue;
        }
        if (evName === 'tool_call_end') {
          try {
            const parsed = JSON.parse(data);
            callbacks?.onToolCallEnd?.({
              tool: parsed.tool,
              success: !!parsed.success,
              latency: typeof parsed.latency === 'number' ? parsed.latency : 0,
              result: parsed.result,
            });
          } catch {
            /* skip */
          }
          continue;
        }

        try {
          const chunk = JSON.parse(data);
          // Deep-research branch still uses tool_progress in a data chunk
          const toolProgress = chunk.choices?.[0]?.tool_progress;
          if (toolProgress) {
            callbacks?.onProgress?.(toolProgress);
          }
          const delta = chunk.choices?.[0]?.delta?.content || '';
          if (delta) {
            fullContent += delta;
            callbacks?.onContentDelta?.(delta, fullContent);
          }
          if (chunk.usage) lastUsage = chunk.usage;
          if (chunk.telemetry) lastTelemetry = chunk.telemetry;
        } catch {
          /* skip malformed chunks */
        }
      }
    } catch { /* stream ended */ }

    callbacks?.onDone?.(fullContent, lastUsage, lastTelemetry);

    return {
      id: '',
      agent_id: agentId,
      direction: 'agent_to_user',
      content: fullContent,
      mode,
      status: 'delivered',
      created_at: Date.now() / 1000,
    };
  }

  return res.json();
}

/**
 * Ask the agent a question by triggering an ad-hoc run.
 *
 * Posts the question as an `immediate`, non-streamed message — the backend
 * stores it and spawns a real agent tick (`execute_tick`) that consumes it as
 * the run's input (tools, trace, and all), rather than a raw one-shot chat.
 * Returns immediately with the stored user message; progress is observed via
 * the `/v1/agents/events` WebSocket and the resulting trace.
 */
export async function askAgent(agentId: string, content: string): Promise<AgentMessage> {
  const res = await apiFetch(`/v1/managed-agents/${agentId}/messages`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', ...timeZoneHeaders() },
    body: JSON.stringify({ content, mode: 'immediate', stream: false }),
  });
  if (!res.ok) throw new Error(`Failed: ${res.status}`);
  return res.json();
}

export async function fetchAgentMessages(agentId: string): Promise<AgentMessage[]> {
  const res = await apiFetch(`/v1/managed-agents/${agentId}/messages`);
  if (!res.ok) throw new Error(`Failed: ${res.status}`);
  const data = await res.json();
  return data.messages || [];
}

export async function fetchErrorAgents(): Promise<ManagedAgent[]> {
  const res = await apiFetch(`/v1/agents/errors`);
  if (!res.ok) throw new Error(`Failed: ${res.status}`);
  const data = await res.json();
  return data.agents || [];
}

// ---------------------------------------------------------------------------
// Agent Learning + Traces
// ---------------------------------------------------------------------------

export interface LearningLogEntry {
  id: string;
  agent_id: string;
  event_type: string;
  description: string;
  data: Record<string, unknown>;
  created_at: number;
}

export interface AgentTrace {
  id: string;
  outcome: string;
  duration: number;
  started_at: number;
  steps: number;
  error_message?: string;
  metadata?: Record<string, unknown>;
}

export interface ToolInfo {
  name: string;
  description: string;
  category: string;
  source: 'tool' | 'channel';
  requires_credentials: boolean;
  credential_keys: string[];
  configured: boolean;
}

export async function fetchAvailableTools(): Promise<ToolInfo[]> {
  const res = await apiFetch(`/v1/tools`);
  if (!res.ok) throw new Error(`Failed: ${res.status}`);
  const data = await res.json();
  return data.tools || [];
}

export async function saveToolCredentials(
  toolName: string,
  credentials: Record<string, string>,
): Promise<void> {
  const res = await apiFetch(`/v1/tools/${toolName}/credentials`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(credentials),
  });
  if (!res.ok) throw new Error(`Failed: ${res.status}`);
}

export async function fetchToolCredentialStatus(
  toolName: string,
): Promise<Record<string, boolean>> {
  const res = await apiFetch(`/v1/tools/${toolName}/credentials/status`);
  if (!res.ok) throw new Error(`Failed: ${res.status}`);
  return await res.json();
}

export async function deleteToolCredential(
  toolName: string,
  keyName: string,
): Promise<void> {
  const res = await apiFetch(
    `/v1/tools/${encodeURIComponent(toolName)}/credentials/${encodeURIComponent(keyName)}`,
    { method: 'DELETE' },
  );
  if (!res.ok) throw new Error(`Failed: ${res.status}`);
}

export interface AgentTraceDetail {
  id: string;
  agent: string;
  outcome: string;
  duration: number;
  started_at: number;
  steps: Array<{
    step_type: string;
    input: unknown;
    output: string;
    duration: number;
    metadata: Record<string, unknown>;
  }>;
}

export async function fetchLearningLog(agentId: string): Promise<LearningLogEntry[]> {
  const res = await apiFetch(`/v1/managed-agents/${agentId}/learning`);
  if (!res.ok) throw new Error(`Failed: ${res.status}`);
  const data = await res.json();
  return data.learning_log || [];
}

export async function triggerLearning(agentId: string): Promise<void> {
  const res = await apiFetch(`/v1/managed-agents/${agentId}/learning/run`, { method: 'POST' });
  if (!res.ok) throw new Error(`Failed: ${res.status}`);
}

export async function fetchAgentTraces(agentId: string, limit = 20): Promise<AgentTrace[]> {
  const res = await apiFetch(`/v1/managed-agents/${agentId}/traces?limit=${limit}`);
  if (!res.ok) throw new Error(`Failed: ${res.status}`);
  const data = await res.json();
  return data.traces || [];
}

export async function fetchAgentTrace(agentId: string, traceId: string): Promise<AgentTraceDetail> {
  const res = await apiFetch(`/v1/managed-agents/${agentId}/traces/${traceId}`);
  if (!res.ok) throw new Error(`Failed: ${res.status}`);
  return res.json();
}

// ---------------------------------------------------------------------------
// Memory
// ---------------------------------------------------------------------------

export interface MemorySearchResult {
  content: string;
  score: number;
  metadata: Record<string, unknown>;
}

export interface MemoryStats {
  entries: number;
  backend: string;
  [key: string]: unknown;
}

/**
 * Extract the server's `detail` message from a failed JSON response so the UI
 * surfaces the real cause (e.g. "alp_rust extension is not installed")
 * instead of a blanket fallback string (#502).
 */
async function memoryErrorDetail(res: Response, fallback: string): Promise<string> {
  try {
    const data = await res.json();
    if (data && typeof data.detail === 'string' && data.detail) return data.detail;
  } catch {
    // Non-JSON body — fall through to the generic message below.
  }
  return fallback;
}

export async function getMemoryStats(): Promise<MemoryStats> {
  let res: Response;
  try {
    res = await apiFetch(`/v1/memory/stats`);
  } catch {
    throw new Error('Could not reach the ALP API. Check the server status and API URL, then retry.');
  }
  if (!res.ok) {
    const detail = await memoryErrorDetail(res, 'Memory status request failed');
    throw new Error(`${detail} (HTTP ${res.status})`);
  }
  return res.json();
}

export async function searchMemory(query: string, topK: number = 5): Promise<MemorySearchResult[]> {
  const res = await apiFetch(`/v1/memory/search`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ query, top_k: topK }),
  });
  if (!res.ok) throw new Error('Failed to search memory');
  const data = await res.json();
  return data.results;
}

export async function storeMemory(content: string, metadata?: Record<string, unknown>): Promise<void> {
  const res = await apiFetch(`/v1/memory/store`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ content, metadata }),
  });
  if (!res.ok) throw new Error(await memoryErrorDetail(res, 'Failed to store memory'));
}

export async function indexMemoryPath(path: string): Promise<{ chunks_indexed: number; note?: string }> {
  const res = await apiFetch(`/v1/memory/index`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ path }),
  });
  if (!res.ok) throw new Error(await memoryErrorDetail(res, 'Failed to index path'));
  return res.json();
}

// ---------------------------------------------------------------------------
// Knowledge base uploads
// ---------------------------------------------------------------------------

export interface IngestResult {
  chunks_added: number;
}

/** Adds pasted text to the knowledge base. Rejects with the server's reason. */
export async function ingestText(title: string, content: string): Promise<IngestResult> {
  const res = await apiFetch(`/v1/connectors/upload/ingest`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ title, content }),
  });
  if (!res.ok) {
    throw new Error(await memoryErrorDetail(
      res,
      `Couldn’t add the text (HTTP ${res.status}). Check that the ALP server is running, then try again.`,
    ));
  }
  return res.json();
}

/** Uploads files for the server to split and index. Rejects with the server's reason. */
export async function ingestFiles(files: File[], title?: string): Promise<IngestResult> {
  const formData = new FormData();
  for (const file of files) formData.append('files', file);
  if (title) formData.append('title', title);
  const res = await apiFetch(`/v1/connectors/upload/ingest/files`, {
    method: 'POST',
    body: formData,
  });
  if (!res.ok) {
    throw new Error(await memoryErrorDetail(
      res,
      `Couldn’t upload the files (HTTP ${res.status}). Check that they are .txt, .md, .pdf, .docx or .csv, then try again.`,
    ));
  }
  return res.json();
}

// ---------------------------------------------------------------------------
// Approvals
// ---------------------------------------------------------------------------

export interface PendingApproval {
  id: string;
  action_type: string;
  description: string;
  payload: Record<string, unknown>;
  permission_key: string;
  tier: 'trivial' | 'low' | 'medium' | 'high';
  status: string;
  created_at: string;
  expires_at: string;
}

export async function fetchPendingApprovals(): Promise<PendingApproval[]> {
  const res = await apiFetch(`/v1/approvals/pending`);
  if (!res.ok) throw new Error(`Failed: ${res.status}`);
  const data = await res.json();
  return data.actions || [];
}

export async function approveAction(actionId: string): Promise<void> {
  const res = await apiFetch(`/v1/approvals/${actionId}/approve`, { method: 'POST' });
  if (!res.ok) throw new Error(`Failed: ${res.status}`);
}

export async function denyAction(actionId: string): Promise<void> {
  const res = await apiFetch(`/v1/approvals/${actionId}/deny`, { method: 'POST' });
  if (!res.ok) throw new Error(`Failed: ${res.status}`);
}

// ---------------------------------------------------------------------------
// Inference source (desktop only)
// ---------------------------------------------------------------------------

export type InferenceSource = {
  kind: 'ollama' | 'custom' | 'cloud';
  model?: string;
  /** Server URL, custom only. */
  host?: string;
  /** OpenAI-compatible server type such as `lmstudio`, custom only. */
  engine?: string;
  /** Cloud provider id such as `anthropic`, cloud only. */
  provider?: string;
};

export async function getInferenceSource(): Promise<InferenceSource> {
  if (isTauri()) {
    try {
      const { invoke } = await import('@tauri-apps/api/core');
      return await invoke<InferenceSource>('get_inference_source');
    } catch (e: any) {
      throw new Error(e?.message ?? e ?? 'Failed to read inference source');
    }
  }
  return { kind: 'ollama' };
}

export async function setInferenceSource(
  src: InferenceSource & { apiKey?: string },
  options: { pending?: boolean } = {},
): Promise<void> {
  if (!isTauri()) throw new Error('Inference source is configurable in the desktop app only.');
  try {
    const { invoke } = await import('@tauri-apps/api/core');
    await invoke<void>('set_inference_source', {
      kind: src.kind,
      model: src.model ?? null,
      host: src.host ?? null,
      engine: src.engine ?? null,
      provider: src.provider ?? null,
      apiKey: src.apiKey ?? null,
      pending: options.pending ?? null,
    });
  } catch (e: any) {
    // Surface the backend's actionable error strings (e.g. "A server URL is
    // required…", "Could not store the API key…") as proper Error instances.
    throw new Error(e?.message ?? e ?? 'Failed to save inference source');
  }
}

/** Stage a first-run choice; Rust confirms it only after backend readiness. */
export const stageInferenceSource = (
  src: InferenceSource & { apiKey?: string },
): Promise<void> => setInferenceSource(src, { pending: true });

// ---------------------------------------------------------------------------
// Checks before an inference source is saved (desktop only)
// ---------------------------------------------------------------------------

/** Whether the desktop app can start Ollama, or finds it already running, and its models. */
export interface OllamaPresence {
  installed: boolean;
  running: boolean;
  /** Chat models this Ollama has downloaded; empty when it is not running. */
  models: string[];
  /** The Qwen model the desktop app downloads for this computer's memory. */
  recommended_model: string;
}

/** Looks for Ollama without starting it. Resolves to null outside the desktop app. */
export async function detectOllama(): Promise<OllamaPresence | null> {
  if (!isTauri()) return null;
  try {
    const { invoke } = await import('@tauri-apps/api/core');
    return await invoke<OllamaPresence>('detect_ollama');
  } catch {
    return null;
  }
}

/** What an OpenAI-compatible server answered to `GET /v1/models`. */
export type EndpointCheck =
  | { status: 'ready'; models: string[] }
  | { status: 'model_missing'; models: string[] }
  | { status: 'unauthorized' }
  | { status: 'unreachable' }
  | { status: 'incompatible'; http_status: number };

/**
 * Asks a custom server for its models. Without `model`, only lists them;
 * with it, also says whether the server has that model. Saves and starts nothing.
 */
export async function checkInferenceEndpoint(
  host: string,
  model: string | null,
  apiKey?: string,
): Promise<EndpointCheck> {
  if (!isTauri()) throw new Error('Inference source is configurable in the desktop app only.');
  try {
    const { invoke } = await import('@tauri-apps/api/core');
    return await invoke<EndpointCheck>('check_inference_endpoint', { host, model: model || null, apiKey: apiKey ?? null });
  } catch (e: any) {
    throw new Error(e?.message ?? e ?? 'Could not check the server');
  }
}

/** One OpenAI-compatible server type and its address in config.toml; null is its default address. */
export interface ServerHost {
  engine: string;
  host: string | null;
}

/** The address config.toml sets for each OpenAI-compatible server type. Desktop only. */
export async function getServerHosts(): Promise<ServerHost[]> {
  if (!isTauri()) return [];
  try {
    const { invoke } = await import('@tauri-apps/api/core');
    return await invoke<ServerHost[]>('get_server_hosts');
  } catch (e: any) {
    throw new Error(e?.message ?? e ?? 'Could not read the server addresses');
  }
}

/**
 * Saves the address of one OpenAI-compatible server type, or with an empty
 * `host` goes back to its default address. Resolves to the saved address.
 * Applies after ALP restarts. Desktop only.
 */
export async function setServerHost(engine: string, host: string): Promise<string | null> {
  if (!isTauri()) throw new Error('Server addresses are configurable in the desktop app only.');
  try {
    const { invoke } = await import('@tauri-apps/api/core');
    return await invoke<string | null>('set_server_host', { engine, host: host.trim() || null });
  } catch (e: any) {
    throw new Error(e?.message ?? e ?? 'Could not save the server address');
  }
}

/**
 * What a cloud provider said about an API key. A valid key carries the
 * provider's current chat models, or none when it could not list them.
 */
export type CloudKeyCheck =
  | { status: 'valid'; models: string[] }
  | { status: 'invalid' }
  | { status: 'unverified'; http_status: number }
  | { status: 'unreachable' };

/**
 * Checks an API key with its provider and lists its models. Without `apiKey`,
 * checks the key already saved for that provider. Saves nothing.
 */
export async function checkCloudKey(provider: string, apiKey?: string): Promise<CloudKeyCheck> {
  if (!isTauri()) throw new Error('Inference source is configurable in the desktop app only.');
  try {
    const { invoke } = await import('@tauri-apps/api/core');
    return await invoke<CloudKeyCheck>('check_cloud_key', { provider, apiKey: apiKey ?? null });
  } catch (e: any) {
    throw new Error(e?.message ?? e ?? 'Could not check the API key');
  }
}

// ---------------------------------------------------------------------------
// Structured API errors
// ---------------------------------------------------------------------------

/**
 * A failed request to the ALP server. `code` is the stable code from a
 * structured `detail` ({code, message, field}); `fields` maps each rejected
 * input to the server's reason, from that detail or from FastAPI's list of
 * validation errors. `message` is the server's English text.
 */
export class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly field: string | null;
  readonly fields: Readonly<Record<string, string>>;

  constructor(
    message: string,
    { status = 0, code = 'error', field = null, fields = {} }: {
      status?: number;
      code?: string;
      field?: string | null;
      fields?: Record<string, string>;
    } = {},
  ) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.code = code;
    this.field = field;
    this.fields = fields;
  }
}

/**
 * A FastAPI validation `loc` as an input path, without the request wrapper
 * and the transport tag: `['body', 'server', 'stdio', 'args', 0]` is `args[0]`,
 * `['body', 'stdio', 'env', 1, 'name']` is `env[1].name`.
 */
export function validationField(loc: unknown): string | null {
  if (!Array.isArray(loc)) return null;
  const parts: unknown[] = [...loc];
  if (parts[0] === 'body') parts.shift();
  if (parts[0] === 'server') parts.shift();
  if (parts[0] === 'stdio' || parts[0] === 'streamable_http') parts.shift();
  let path = '';
  for (const part of parts) {
    if (typeof part === 'number') path += `[${part}]`;
    else if (typeof part === 'string' && part) path += path ? `.${part}` : part;
    else return null;
  }
  return path || null;
}

/** Reads a failed response into an ApiError. Handles both 422 shapes. */
export async function readApiError(res: Response, fallback: string): Promise<ApiError> {
  let body: unknown = null;
  try {
    body = await res.json();
  } catch {
    // Not JSON: the status-only error below.
  }
  const detail = body && typeof body === 'object' ? (body as { detail?: unknown }).detail : undefined;
  const status = res.status;
  if (typeof detail === 'string' && detail) return new ApiError(detail, { status });
  if (Array.isArray(detail)) {
    const fields: Record<string, string> = {};
    const messages: string[] = [];
    for (const item of detail) {
      const entry = item && typeof item === 'object' ? (item as { loc?: unknown; msg?: unknown }) : {};
      const msg = typeof entry.msg === 'string' ? entry.msg : '';
      if (!msg) continue;
      const field = validationField(entry.loc);
      if (field && !Object.prototype.hasOwnProperty.call(fields, field)) fields[field] = msg;
      messages.push(field ? `${field}: ${msg}` : msg);
    }
    return new ApiError(messages.join('; ') || fallback, {
      status,
      code: 'invalid',
      field: Object.keys(fields)[0] ?? null,
      fields,
    });
  }
  if (detail && typeof detail === 'object') {
    const { code, message, field } = detail as { code?: unknown; message?: unknown; field?: unknown };
    const text = typeof message === 'string' && message ? message : fallback;
    const name = typeof field === 'string' && field ? field : null;
    return new ApiError(text, {
      status,
      code: typeof code === 'string' && code ? code : 'error',
      field: name,
      fields: name ? { [name]: text } : {},
    });
  }
  return new ApiError(`${fallback} (HTTP ${status})`, { status });
}

// ---------------------------------------------------------------------------
// External MCP servers (`/v1/mcp`) and their agent attachments
// ---------------------------------------------------------------------------

export type McpTransport = 'stdio' | 'streamable_http';
export type McpHealthState = 'unchecked' | 'connecting' | 'connected' | 'error' | 'inactive';
export type McpAuth = 'none' | 'bearer';

export interface McpTool {
  name: string;
  title: string;
  description: string;
}

export interface McpServerStatus {
  state: McpHealthState;
  /** Unix seconds. */
  checked_at: number | null;
  error_code: string | null;
  error: string | null;
  /** Null until the tools are discovered. */
  tool_count: number | null;
  tools: McpTool[] | null;
  skipped_tools: string[];
  protocol_version: string | null;
  server_info: { name?: string; version?: string };
  capabilities: Record<string, boolean>;
}

export interface McpPolicy {
  mode: 'local' | 'restricted' | 'off';
  management_enabled: boolean;
  stdio_allowed: boolean;
  allowed_hosts: string[];
  /** English, for display only. */
  reason: string;
  auth_methods: McpAuth[];
}

/** A tool-using agent and whether it gets a server's tools. */
export interface McpAgentRef {
  id: string;
  name: string;
  active: boolean;
  /** True when the agent has no own settings for the server and uses the
   *  default: on, with every permitted tool. */
  implicit: boolean;
}

export interface McpServer {
  id: string;
  name: string;
  source: 'managed' | 'config';
  read_only: boolean;
  transport: McpTransport;
  active: boolean;
  revision: number | null;
  include_tools: string[];
  exclude_tools: string[];
  status: McpServerStatus;
  policy_error: { code: string; message: string } | null;
  created_at?: string;
  updated_at?: string;
  // stdio
  command?: string;
  /** Null for config servers, whose arguments may hold credentials. */
  args?: string[] | null;
  arg_count?: number;
  cwd?: string | null;
  env?: { name: string; has_value: boolean }[];
  // streamable_http
  /** Display form: query values are masked. */
  url?: string;
  auth?: McpAuth;
  has_token?: boolean;
  /** Null for config servers. */
  agents: McpAgentRef[] | null;
}

/** A write-only secret: keep the saved value, replace it or clear it. */
export interface McpSecretInput {
  action: 'keep' | 'replace' | 'clear';
  value?: string | null;
}

interface McpServerInputBase {
  name: string;
  include_tools?: string[];
  exclude_tools?: string[];
  active?: boolean;
}

export type McpServerInput =
  | (McpServerInputBase & {
      transport: 'stdio';
      command: string;
      args?: string[];
      cwd?: string | null;
      /** `value` omitted keeps the saved value (edit only). */
      env?: { name: string; value?: string | null }[];
    })
  | (McpServerInputBase & {
      transport: 'streamable_http';
      url: string;
      auth?: McpAuth;
      token?: McpSecretInput;
    });

export interface McpTestReport {
  ok: boolean;
  error_code: string | null;
  error: string | null;
  protocol_version: string | null;
  server_info: { name?: string; version?: string };
  capabilities: Record<string, boolean>;
  tools: McpTool[];
  skipped_tools: string[];
  duration_ms: number;
}

export type McpEffectiveState =
  | 'active'
  | 'unchecked'
  | 'attachment_inactive'
  | 'server_inactive'
  | 'blocked'
  | 'unavailable'
  | 'no_tools'
  | 'unsupported'
  | 'opted_out'
  | 'management_off';

export interface McpAttachmentTool extends McpTool {
  permitted_by_server: boolean;
  granted: boolean;
  /** False for a selected tool the server no longer offers. */
  available: boolean;
}

export interface McpToolGrant {
  mode: 'all' | 'selected';
  names: string[];
}

/**
 * What one agent gets from one managed server. Every active managed server is
 * available to every tool-using agent, so the agent view lists them all: an
 * `implicit` entry is the default (on, every permitted tool) of an agent
 * without its own settings for the server.
 */
export interface McpAttachment {
  server_id: string;
  server_name: string;
  transport: McpTransport;
  server_active: boolean;
  server_status: McpServerStatus;
  /** On for this agent. */
  active: boolean;
  /** True when the agent has no own settings for the server. */
  implicit: boolean;
  tools_mode: 'all' | 'selected';
  selected_tools: string[] | null;
  /** Null until the server's tools are discovered. */
  tools: McpAttachmentTool[] | null;
  effective_state: McpEffectiveState;
  /** English, for display only. */
  effective_reason: string | null;
  /** The other agents that get this server's tools. */
  shared_with: McpAgentRef[];
  /** Null for an implicit entry. */
  created_at: string | null;
  updated_at: string | null;
}

export interface AgentMcpView {
  agent_id: string;
  archived: boolean;
  supports_tools: boolean;
  mcp_opt_out: boolean;
  policy: McpPolicy;
  /** Every managed server, with this agent's settings or the default. */
  attachments: McpAttachment[];
  config_servers: McpServer[];
}

const UNREACHABLE = 'Could not reach the ALP API. Check the server status and API URL, then retry.';

async function mcpRequest<T>(path: string, init: RequestInit | undefined, fallback: string): Promise<T> {
  let res: Response;
  try {
    res = await apiFetch(path, init);
  } catch {
    throw new ApiError(UNREACHABLE, { code: 'unreachable' });
  }
  if (!res.ok) throw await readApiError(res, fallback);
  return res.json() as Promise<T>;
}

function jsonBody(method: string, body: unknown): RequestInit {
  return { method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) };
}

const mcpServerPath = (serverId: string) => `/v1/mcp/servers/${encodeURIComponent(serverId)}`;
const agentMcpPath = (agentId: string) => `/v1/managed-agents/${encodeURIComponent(agentId)}/mcp-servers`;

export async function fetchMcpPolicy(): Promise<McpPolicy> {
  return mcpRequest('/v1/mcp/policy', undefined, 'Couldn’t load the MCP policy');
}

/** Managed servers first, then the read-only servers from config.toml. */
export async function fetchMcpServers(): Promise<{ servers: McpServer[]; policy: McpPolicy }> {
  return mcpRequest('/v1/mcp/servers', undefined, 'Couldn’t load the MCP servers');
}

export async function fetchMcpServer(serverId: string): Promise<McpServer> {
  return mcpRequest(mcpServerPath(serverId), undefined, 'Couldn’t load the MCP server');
}

export async function createMcpServer(server: McpServerInput): Promise<McpServer> {
  return mcpRequest('/v1/mcp/servers', jsonBody('POST', server), 'Couldn’t add the MCP server');
}

/** Replaces the whole definition. A stale `expectedRevision` fails with `revision_conflict`. */
export async function replaceMcpServer(
  serverId: string,
  server: McpServerInput,
  expectedRevision: number | null,
): Promise<McpServer> {
  const body: { server: McpServerInput; expected_revision?: number } = { server };
  if (expectedRevision !== null) body.expected_revision = expectedRevision;
  return mcpRequest(mcpServerPath(serverId), jsonBody('PUT', body), 'Couldn’t save the MCP server');
}

/** Renames, activates or deactivates a server without touching its connection. */
export async function patchMcpServer(
  serverId: string,
  patch: { name?: string; active?: boolean; expected_revision?: number },
): Promise<McpServer> {
  return mcpRequest(mcpServerPath(serverId), jsonBody('PATCH', patch), 'Couldn’t update the MCP server');
}

export async function deleteMcpServer(
  serverId: string,
): Promise<{ deleted: string; detached_agents: McpAgentRef[] }> {
  return mcpRequest(mcpServerPath(serverId), { method: 'DELETE' }, 'Couldn’t remove the MCP server');
}

/** Connects to a saved server and lists its tools. Also updates its health. */
export async function testMcpServer(serverId: string): Promise<McpTestReport> {
  return mcpRequest(`${mcpServerPath(serverId)}/test`, { method: 'POST' }, 'Couldn’t test the MCP server');
}

/** Tests unsaved form values; `serverId` lets an edit use the saved secrets. Saves nothing. */
export async function testMcpServerDraft(server: McpServerInput, serverId?: string): Promise<McpTestReport> {
  const body: { server: McpServerInput; server_id?: string } = { server };
  if (serverId) body.server_id = serverId;
  return mcpRequest('/v1/mcp/servers/test', jsonBody('POST', body), 'Couldn’t test the MCP server');
}

/** Reconnects and discovers the server's tools now. */
export async function refreshMcpServer(serverId: string): Promise<McpServer> {
  return mcpRequest(`${mcpServerPath(serverId)}/refresh`, { method: 'POST' }, 'Couldn’t refresh the MCP server');
}

export type McpPackageEcosystem = 'npm' | 'pypi';
export type McpPackageUpdateStatus = 'update_available' | 'major_update' | 'up_to_date' | 'unpinned' | 'error';

/** One server's npm or PyPI package, from an update check. */
export interface McpPackageUpdate {
  /** `config` servers come from config.toml or `alp add` and are read-only here. */
  source: 'managed' | 'config';
  /** The server id; for a config server, its key such as `config-1`. */
  id: string;
  name: string;
  ecosystem: McpPackageEcosystem;
  /** Such as `@modelcontextprotocol/server-filesystem`. */
  package: string;
  /** The pinned version, or null when the server isn't pinned to one. */
  current: string | null;
  /** The newest release old enough to install, or null when unknown. */
  latest: string | null;
  status: McpPackageUpdateStatus;
  /** Why the check failed; only with status `error`. English, for display only. */
  error?: string;
  /** Managed servers only: send it back as `expected_revision`. */
  revision?: number;
}

export interface McpUpdateCheck {
  checked_at: string;
  auto_update: boolean;
  min_age_days: number;
  /** Servers that run no npm or PyPI package aren't listed. */
  servers: McpPackageUpdate[];
}

/**
 * Looks up the newest npm and PyPI release of every server's package. It
 * reaches the public registries, so call it only when someone asks.
 */
export async function checkMcpUpdates(): Promise<McpUpdateCheck> {
  return mcpRequest('/v1/mcp/updates/check', { method: 'POST' }, 'Couldn’t check the MCP servers for updates');
}

/**
 * Pins a managed server's package to `version` and returns the server. A
 * stale `expectedRevision` fails with HTTP 409: check again before retrying.
 */
export async function updateMcpServerPackage(
  serverId: string,
  version: string,
  expectedRevision: number | null,
): Promise<McpServer> {
  const body: { version: string; expected_revision?: number } = { version };
  if (expectedRevision !== null) body.expected_revision = expectedRevision;
  return mcpRequest(`${mcpServerPath(serverId)}/update`, jsonBody('POST', body), 'Couldn’t update the MCP server');
}

export async function fetchAgentMcpServers(agentId: string): Promise<AgentMcpView> {
  return mcpRequest(agentMcpPath(agentId), undefined, 'Couldn’t load the agent’s MCP servers');
}

/** Creates a server, with this agent's own settings for it, in one step. */
export async function createAgentMcpServer(
  agentId: string,
  body: { server: McpServerInput; active?: boolean; tools?: McpToolGrant },
): Promise<McpAttachment> {
  return mcpRequest(agentMcpPath(agentId), jsonBody('POST', body), 'Couldn’t add the MCP server');
}

/** Saves this agent's own settings for a server: turns it on or off, or
 *  narrows its tools. Creates them when the agent used the default. */
export async function updateAgentMcpServer(
  agentId: string,
  serverId: string,
  body: { active?: boolean; tools?: McpToolGrant },
): Promise<McpAttachment> {
  return mcpRequest(
    `${agentMcpPath(agentId)}/${encodeURIComponent(serverId)}`,
    jsonBody('PUT', body),
    'Couldn’t update the MCP server for this agent',
  );
}

/** Deletes this agent's own settings for a server, so it uses the default
 *  again: on, with every permitted tool. Fails with 404 for an implicit entry. */
export async function resetAgentMcpServer(agentId: string, serverId: string): Promise<void> {
  await mcpRequest(
    `${agentMcpPath(agentId)}/${encodeURIComponent(serverId)}`,
    { method: 'DELETE' },
    'Couldn’t reset the MCP server for this agent',
  );
}

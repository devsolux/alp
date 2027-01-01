import type { ModelInfo, ServerInfo, UsageData } from '../types';
import { mergeAvailableModels, type CloudCatalog } from './active-models';
import { parseToolCallEnd, parseToolCallStart, type ToolCallEnd, type ToolCallStart } from './tool-call';
import { timeZoneHeaders } from './timezone';
import { readSseStream } from '@/lib/sse-parser';
import { parseTeamRunEvent, type TeamRunEvent } from '@/lib/team-run';
import {
  approvalDecisionError,
  ApprovalDecisionError,
  needsOperatorSession,
  parseApprovalDecision,
  parseApprovalRequired,
  type ApprovalDecision,
} from '@/lib/approvals';
import {
  dropOperatorSession,
  OPERATOR_HEADER,
  operatorSessionToken,
  parseOperatorSession,
  useOperatorSession,
  type OperatorSession,
} from '@/lib/operator-session';
import type { Locale } from '@/lib/locale';
import type { ToolApproval } from '@/types';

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

/**
 * The operating system's languages in order of preference. Empty outside the desktop
 * app, and on Windows, where the webview's own list is used.
 */
export async function fetchSystemLanguages(): Promise<string[]> {
  if (!isTauri()) return [];
  try {
    const { invoke } = await import('@tauri-apps/api/core');
    return await invoke<string[]>('system_languages');
  } catch {
    return [];
  }
}

/** Puts the desktop app's own menus and its quick chat panel into the interface language. */
export async function setShellLanguage(locale: Locale): Promise<void> {
  if (!isTauri()) return;
  try {
    const { invoke } = await import('@tauri-apps/api/core');
    await invoke<void>('set_interface_language', { language: locale });
  } catch (error) {
    console.error('The desktop menus keep their language:', error);
  }
}

/** The running desktop app: its name, its version and what changed in that version. */
export interface AboutInfo {
  name: string;
  version: string;
  /** The day of the release, as `YYYY-MM-DD`. */
  date: string | null;
  /** Markdown, or null when the changelog has nothing about this version. */
  notes: string | null;
}

/** Everything comes out of the installed app: this makes no request. */
export async function fetchAboutInfo(): Promise<AboutInfo> {
  if (!isTauri()) throw new Error('About needs the desktop app.');
  const { invoke } = await import('@tauri-apps/api/core');
  return invoke<AboutInfo>('about_info');
}

/**
 * Calls `open` when the person chooses About in the app menu or the tray menu. Returns a
 * function that stops listening.
 */
export function onAboutRequest(open: () => void): () => void {
  if (!isTauri()) return () => {};
  const listening = import('@tauri-apps/api/event').then(({ listen }) => listen('open-about', () => open()));
  listening.catch((error: unknown) => console.error('The About menu item does nothing:', error));
  return () => { listening.then((stop) => stop(), () => {}); };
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

/**
 * The server the desktop app started, from its `get_api_base` command; null
 * outside the desktop app or when the shell can't say. Unlike getBase(), a
 * Settings API URL never changes it.
 */
async function desktopApiBase(): Promise<string | null> {
  if (!isTauri()) return null;
  if (_tauriApiBase) return _tauriApiBase;
  try {
    const { invoke } = await import('@tauri-apps/api/core');
    const base = await invoke<string>('get_api_base');
    if (typeof base === 'string' && base) {
      _tauriApiBase = base;
      return base;
    }
  } catch {
    // No answer: treat the server as unknown.
  }
  return null;
}

/**
 * Whether `base` is the desktop app's own server: the same scheme, host and
 * port as `desktopBase`. Another port on this computer is another listener,
 * so it does not count.
 */
export function isDesktopOwnServer(base: string, desktopBase: string | null): boolean {
  if (!base || !desktopBase) return false;
  try {
    const target = new URL(base);
    const own = new URL(desktopBase);
    return ['http:', 'https:'].includes(target.protocol) && target.origin === own.origin;
  } catch {
    return false;
  }
}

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

/** The server an operator session belongs to: the API base, without a trailing slash. */
const operatorServer = (): string => getBase().replace(/\/+$/, '');

// Build request headers with the Bearer Authorization token when a local key
// is configured, and the operator session header when this tab is signed in
// as the operator, merging any caller-supplied headers. Adds neither header
// when there is no key or session, so keyless local dev is byte-for-byte
// unchanged.
export const authHeaders = (
  extra: Record<string, string> = {},
): Record<string, string> => {
  const headers = { ...extra };
  const key = getApiKey();
  if (key) headers.Authorization = `Bearer ${key}`;
  const operator = operatorSessionToken(operatorServer());
  if (operator) headers[OPERATOR_HEADER] = operator;
  return headers;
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

/** Restarts the desktop app, which applies a changed inference source or cloud key. */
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
  /** Paused during a run: the agent still runs, and pauses when the run ends. */
  pause_pending?: boolean;
  summary_memory: string;
  created_at: number;
  updated_at: number;
  /** Counts changes to the agent's settings and grants. Send it back as
   *  `expected_revision`: an edit prepared against an older one is refused. */
  revision: number;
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

/**
 * The public config fields an edit may name (`CONFIG_FIELDS` in
 * `alp/agents/service.py`). The server refuses any other key.
 */
export const AGENT_CONFIG_FIELDS = [
  'instruction',
  'system_prompt',
  'model',
  'temperature',
  'top_p',
  'top_k',
  'min_p',
  'repetition_penalty',
  'frequency_penalty',
  'presence_penalty',
  'stop',
  'max_tokens',
  'max_turns',
  'timeout_seconds',
  'schedule_type',
  'schedule_value',
  'timezone',
  'max_total_tokens',
  'max_stall_retries',
  'tools',
  'mcp_tools',
  'connector_tools',
  'learning_enabled',
  'learning_schedule',
  'router_policy',
  'memory_extraction',
  'observation_compression',
  'retrieval_strategy',
  'task_decomposition',
  'icon',
] as const;

export type AgentConfigField = (typeof AGENT_CONFIG_FIELDS)[number];

/** A config PATCH: named fields change, `null` clears a field, the rest stay. */
export type AgentConfigPatch = Partial<Record<AgentConfigField, unknown>>;

export type AgentGrantKind = 'skills' | 'mcp' | 'config_mcp' | 'connectors';

/**
 * One grant change. `tools` omitted keeps the selection, `null` grants every
 * tool the service permits, `[]` grants none.
 */
export interface AgentToolGrantChange {
  id: string;
  remove?: boolean;
  active?: boolean;
  tools?: string[] | null;
}

export interface AgentConnectorGrantChange extends AgentToolGrantChange {
  /** The connector's synced data is part of the agent's `connectors_search`. */
  search?: boolean;
}

export interface AgentSkillGrantChange {
  id: string;
  remove?: boolean;
  active?: boolean;
  /** Slot → server ID (a managed ID or `config:<name>`); null unbinds the slot. */
  slots?: Record<string, string | null>;
}

/** Grants to change in one transaction. */
export interface AgentGrantChanges {
  skills?: AgentSkillGrantChange[];
  mcp?: AgentToolGrantChange[];
  config_mcp?: AgentToolGrantChange[];
  connectors?: AgentConnectorGrantChange[];
}

/** One grant in a plan: what changes, before and after. */
export interface AgentPlanGrant {
  kind: AgentGrantKind;
  id: string;
  op: 'add' | 'update' | 'remove';
  before: Record<string, unknown> | null;
  after: {
    active?: boolean;
    tools?: string[] | null;
    search?: boolean;
    slots?: Record<string, string | null>;
  };
}

/** How a skill's unbound MCP slot could be bound. */
export interface AgentPlanSlotHint {
  suggested?: string;
  needs_selection?: boolean;
  candidates?: string[];
}

/**
 * A validated change the server has not applied (`AgentPlan.to_json`). Apply
 * it with `expected_revision` so it only lands on the state it was made for.
 */
export interface AgentPlan {
  action: 'create' | 'update' | 'archive';
  agent_id: string | null;
  /** The revision the plan was prepared against; null for a new agent. */
  expected_revision: number | null;
  name: string;
  agent_type: string;
  /**
   * Update: `{name?, agent_type?: {before, after}, config?: {field: {before, after}}}`.
   * Create: `{name, agent_type, config: {before: null, after: {...}}}`.
   * Archive: `{status: {before, after}}`.
   */
  diff: Record<string, unknown>;
  grants: AgentPlanGrant[];
  /** English, from the server. */
  warnings: string[];
  affected: {
    schedule?: { type: string; value: unknown };
    grants?: Partial<Record<AgentGrantKind, number>>;
  };
  /** Skill ID → slot → how to bind it. */
  suggestions: Record<string, Record<string, AgentPlanSlotHint>>;
  digest: string;
  /** An update that changes nothing. */
  empty: boolean;
}

/** What creating an agent accepts. `config` holds public fields only. */
export interface CreateAgentInput {
  name: string;
  agent_type?: string;
  template_id?: string;
  config?: AgentConfigPatch;
  grants?: AgentGrantChanges;
}

/** An edit of an agent: a config PATCH and grants, applied together. */
export interface AgentEdit {
  name?: string;
  agent_type?: string;
  config?: AgentConfigPatch;
  grants?: AgentGrantChanges;
}

const agentPath = (agentId: string) => `/v1/managed-agents/${encodeURIComponent(agentId)}`;

/**
 * A managed-agent request that fails with an ApiError carrying the server's
 * code. Creating, editing, granting and archiving need the operator session:
 * without it they fail with `operator_required` (see `operatorError`).
 * Previews (`dry_run`) need only the API key.
 */
async function agentRequest<T>(path: string, init: RequestInit | undefined, fallback: string): Promise<T> {
  const sent = operatorSessionToken(operatorServer());
  let res: Response;
  try {
    res = await apiFetch(path, init);
  } catch {
    throw new ApiError(UNREACHABLE, { code: 'unreachable' });
  }
  if (!res.ok) throw operatorError(await readApiError(res, fallback), sent);
  return res.json() as Promise<T>;
}

export async function createManagedAgent(input: CreateAgentInput): Promise<ManagedAgent & { plan: AgentPlan }> {
  return agentRequest('/v1/managed-agents', jsonBody('POST', input), 'Couldn’t create the agent');
}

/** What creating the agent would do. Creates nothing. */
export async function previewCreateManagedAgent(input: CreateAgentInput): Promise<AgentPlan> {
  const { plan } = await agentRequest<{ plan: AgentPlan }>(
    '/v1/managed-agents',
    jsonBody('POST', { ...input, dry_run: true }),
    'Couldn’t check the new agent',
  );
  return plan;
}

function editBody(edit: AgentEdit, expectedRevision: number | null, dryRun: boolean): Record<string, unknown> {
  const body: Record<string, unknown> = { ...edit };
  if (expectedRevision !== null) body.expected_revision = expectedRevision;
  if (dryRun) body.dry_run = true;
  return body;
}

/**
 * Applies an edit. `config` is a PATCH of public fields. A stale
 * `expectedRevision` fails with HTTP 409 `revision_conflict`; reload the
 * agent and review the change again.
 */
export async function updateManagedAgent(
  agentId: string,
  edit: AgentEdit,
  expectedRevision: number | null,
): Promise<ManagedAgent & { plan: AgentPlan }> {
  return agentRequest(
    agentPath(agentId),
    jsonBody('PATCH', editBody(edit, expectedRevision, false)),
    'Couldn’t save the agent',
  );
}

/** The plan for an edit, without applying it. */
export async function previewManagedAgentUpdate(
  agentId: string,
  edit: AgentEdit,
  expectedRevision: number | null,
): Promise<AgentPlan> {
  const { plan } = await agentRequest<{ plan: AgentPlan }>(
    agentPath(agentId),
    jsonBody('PATCH', editBody(edit, expectedRevision, true)),
    'Couldn’t check the change',
  );
  return plan;
}

function archiveQuery(expectedRevision: number | null, dryRun: boolean): string {
  const params = new URLSearchParams();
  if (expectedRevision !== null) params.set('expected_revision', String(expectedRevision));
  if (dryRun) params.set('dry_run', 'true');
  const query = params.toString();
  return query ? `?${query}` : '';
}

/** Archives the agent: it stops, and its grants stop giving access. */
export async function archiveManagedAgent(
  agentId: string,
  expectedRevision: number | null,
): Promise<{ status: 'archived'; plan: AgentPlan }> {
  return agentRequest(
    `${agentPath(agentId)}${archiveQuery(expectedRevision, false)}`,
    { method: 'DELETE' },
    'Couldn’t archive the agent',
  );
}

/** What archiving the agent would stop. Changes nothing. */
export async function previewArchiveManagedAgent(agentId: string, expectedRevision: number | null): Promise<AgentPlan> {
  const { plan } = await agentRequest<{ plan: AgentPlan }>(
    `${agentPath(agentId)}${archiveQuery(expectedRevision, true)}`,
    { method: 'DELETE' },
    'Couldn’t check the agent',
  );
  return plan;
}

/** A grant row as stored. `tool_selection` null: every permitted tool. */
interface AgentToolGrantRow {
  active: boolean;
  tool_selection: string[] | null;
  created_at: number;
  updated_at: number;
}

export interface AgentMcpGrant extends AgentToolGrantRow {
  server_id: string;
}

/** A `[tools.mcp] servers` entry, granted by its lower-case name. */
export interface AgentConfigMcpGrant extends AgentToolGrantRow {
  server_name: string;
}

export interface AgentConnectorGrant extends AgentToolGrantRow {
  connector_id: string;
  search: boolean;
}

export interface AgentSkillAssignment {
  agent_id: string;
  agent_name: string;
  skill_id: string;
  active: boolean;
  /** Slot → server ID. */
  slots: Record<string, string>;
  created_at: number;
  updated_at: number;
}

export interface AgentGrants {
  mcp: AgentMcpGrant[];
  config_mcp: AgentConfigMcpGrant[];
  connectors: AgentConnectorGrant[];
  skills: AgentSkillAssignment[];
}

export interface AgentRevision {
  revision: number;
  /** `operator:<id>`, `api` or `chat:<id>`. */
  actor: string;
  summary: Record<string, unknown>;
  /** Epoch seconds. */
  created_at: number;
}

export interface SkillRequirementProblem {
  kind: 'mcp' | 'connector' | 'tool';
  name: string;
  required: boolean;
  /** English, from the server. */
  reason: string;
  /** False: not known to be missing, only not checked yet. */
  verified: boolean;
}

/** Whether an assigned skill can run with what the agent is granted. */
export interface AgentSkillStatus {
  skill_id: string;
  active: boolean;
  slots: Record<string, string>;
  package_problems: string[];
  state: 'ready' | 'degraded' | 'unverified' | 'unavailable';
  problems: SkillRequirementProblem[];
  exposed_mcp_tools?: string[];
  /** English, why the skill can't run, when it can't. */
  reason?: string;
}

/** `GET /v1/managed-agents/{id}/access`. */
export interface AgentAccess {
  agent: ManagedAgent;
  grants: AgentGrants;
  /** Newest first. */
  revisions: AgentRevision[];
  skills: AgentSkillStatus[];
}

export async function fetchAgentAccess(agentId: string): Promise<AgentAccess> {
  return agentRequest(`${agentPath(agentId)}/access`, undefined, 'Couldn’t load the agent’s access');
}

function grantsBody(grants: AgentGrantChanges, expectedRevision: number | null, dryRun: boolean) {
  const body: Record<string, unknown> = { grants };
  if (expectedRevision !== null) body.expected_revision = expectedRevision;
  if (dryRun) body.dry_run = true;
  return body;
}

/** Grants, changes and revokes skills, MCP servers and connectors in one transaction. */
export async function changeAgentGrants(
  agentId: string,
  grants: AgentGrantChanges,
  expectedRevision: number | null,
): Promise<{ agent: ManagedAgent; grants: AgentGrants; plan: AgentPlan }> {
  return agentRequest(
    `${agentPath(agentId)}/grants`,
    jsonBody('POST', grantsBody(grants, expectedRevision, false)),
    'Couldn’t change the agent’s access',
  );
}

/** The plan for a grant change, without applying it. */
export async function previewAgentGrants(
  agentId: string,
  grants: AgentGrantChanges,
  expectedRevision: number | null,
): Promise<AgentPlan> {
  const { plan } = await agentRequest<{ plan: AgentPlan }>(
    `${agentPath(agentId)}/grants`,
    jsonBody('POST', grantsBody(grants, expectedRevision, true)),
    'Couldn’t check the change',
  );
  return plan;
}

export interface UngrantedAgent {
  id: string;
  name: string;
  agent_type: string;
}

/** Live agents with no skill, MCP server or connector grant at all. */
export async function fetchUngrantedAgents(): Promise<UngrantedAgent[]> {
  const { agents } = await agentRequest<{ agents: UngrantedAgent[] }>(
    '/v1/managed-agents/access/ungranted',
    undefined,
    'Couldn’t list the agents without access',
  );
  return agents;
}

/** Pauses the agent. With `pause_pending` in the answer, it pauses when its current run ends. */
export async function pauseManagedAgent(
  agentId: string,
): Promise<Pick<ManagedAgent, 'status' | 'pause_pending'>> {
  const res = await apiFetch(`/v1/managed-agents/${agentId}/pause`, { method: 'POST' });
  if (!res.ok) throw await changeError(res, null);
  return res.json();
}

export async function resumeManagedAgent(agentId: string): Promise<void> {
  const res = await apiFetch(`/v1/managed-agents/${agentId}/resume`, { method: 'POST' });
  if (!res.ok) throw await changeError(res, null);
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

/**
 * The error for a failed operator change outside the typed request helpers:
 * the server's message, with the operator refusals coded as `operatorError`
 * does. Without a message it stays the bare `Failed: <status>`, which the
 * pages replace with their own advice.
 */
async function changeError(res: Response, sent: string | null): Promise<ApiError> {
  const bare = `Failed: ${res.status}`;
  const error = operatorError(await readApiError(res, bare), sent);
  return error.message === `${bare} (HTTP ${res.status})` ? new ApiError(bare, { status: res.status }) : error;
}

/**
 * Connects a messaging channel to the agent. Binding and unbinding change
 * where the agent can be reached, so both need the operator session and fail
 * with `operator_required` without it.
 */
export async function bindAgentChannel(
  agentId: string,
  channelType: string,
  config?: Record<string, unknown>,
): Promise<ChannelBinding> {
  const sent = operatorSessionToken(operatorServer());
  const res = await apiFetch(`/v1/managed-agents/${agentId}/channels`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      channel_type: channelType,
      config: config || {},
      routing_mode: 'dedicated',
    }),
  });
  if (!res.ok) throw await changeError(res, sent);
  return res.json();
}

export async function unbindAgentChannel(
  agentId: string,
  bindingId: string,
): Promise<void> {
  const sent = operatorSessionToken(operatorServer());
  const res = await apiFetch(`/v1/managed-agents/${agentId}/channels/${bindingId}`, {
    method: 'DELETE',
  });
  if (!res.ok) throw await changeError(res, sent);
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

/** The address SendBlue posts inbound texts to: the server's `/webhooks/sendblue` route. */
export function sendblueWebhookUrl(publicBaseUrl: string): string {
  return publicBaseUrl.trim().replace(/\/+$/, '') + '/webhooks/sendblue';
}

/** Needs the operator session, like connecting the channel. */
export async function sendblueRegisterWebhook(
  apiKeyId: string,
  apiSecretKey: string,
  webhookUrl: string,
): Promise<{ registered: boolean; status: number }> {
  const sent = operatorSessionToken(operatorServer());
  const res = await apiFetch(`/v1/channels/sendblue/register-webhook`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      api_key_id: apiKeyId,
      api_secret_key: apiSecretKey,
      webhook_url: webhookUrl,
    }),
  });
  if (!res.ok) throw operatorError(await readApiError(res, 'Webhook registration failed'), sent);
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
  if (!res.ok) throw await changeError(res, null);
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

/**
 * The callbacks of a streamed agent run. Tool events carry the server's
 * redacted preview of the arguments; a guarded call that needs the operator
 * sends `onApprovalRequired`, then `onApprovalDecision` once it is decided.
 * Aborting `signal` closes the stream, which cancels the run and any request
 * still waiting for approval on the server.
 */
export interface AgentStreamOptions {
  signal?: AbortSignal;
  /** The run started: the server accepted the message and the stream is open. */
  onOpen?: () => void;
  onProgress?: (label: string) => void;
  onContentDelta?: (delta: string, fullContent: string) => void;
  onToolCallStart?: (call: ToolCallStart) => void;
  onToolCallEnd?: (call: ToolCallEnd) => void;
  onApprovalRequired?: (approval: ToolApproval) => void;
  onApprovalDecision?: (decision: ApprovalDecision) => void;
  onDone?: (fullContent: string, usage?: Record<string, number>, telemetry?: Record<string, unknown>) => void;
}

/**
 * Send the agent a message and stream its run. Rejects with an ApiError when
 * the run can't start (409 while the agent is already running) and with the
 * AbortError when `signal` stops it; a stream that breaks off resolves with
 * what arrived.
 */
export async function sendAgentMessage(
  agentId: string,
  content: string,
  mode: 'immediate' | 'queued' = 'queued',
  options: AgentStreamOptions = {},
): Promise<AgentMessage> {
  const res = await apiFetch(`/v1/managed-agents/${encodeURIComponent(agentId)}/messages`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', ...timeZoneHeaders() },
    body: JSON.stringify({ content, mode, stream: true }),
    signal: options.signal,
  });
  if (!res.ok) throw await readApiError(res, 'Could not start the run');

  const contentType = res.headers.get('content-type') || '';
  if (!contentType.includes('text/event-stream') || !res.body) return res.json();
  options.onOpen?.();

  let fullContent = '';
  let lastUsage: Record<string, number> | undefined;
  let lastTelemetry: Record<string, unknown> | undefined;
  try {
    for await (const { event, data } of readSseStream(res.body)) {
      if (data === '[DONE]') continue;
      let parsed: unknown;
      try {
        parsed = JSON.parse(data);
      } catch {
        continue; // skip malformed chunks
      }
      if (event === 'tool_call_start') {
        const call = parseToolCallStart(parsed);
        if (call) options.onToolCallStart?.(call);
      } else if (event === 'tool_call_end') {
        const call = parseToolCallEnd(parsed);
        if (call) options.onToolCallEnd?.(call);
      } else if (event === 'approval_required') {
        const approval = parseApprovalRequired(parsed);
        if (approval) options.onApprovalRequired?.(approval);
      } else if (event === 'approval_decision') {
        const decision = parseApprovalDecision(parsed);
        if (decision) options.onApprovalDecision?.(decision);
      } else if (!event && parsed && typeof parsed === 'object') {
        const chunk = parsed as {
          choices?: Array<{ delta?: { content?: unknown }; tool_progress?: unknown }>;
          usage?: Record<string, number>;
          telemetry?: Record<string, unknown>;
        };
        // The deep-research branch reports progress in a data chunk.
        const progress = chunk.choices?.[0]?.tool_progress;
        if (typeof progress === 'string' && progress) options.onProgress?.(progress);
        const delta = chunk.choices?.[0]?.delta?.content;
        if (typeof delta === 'string' && delta) {
          fullContent += delta;
          options.onContentDelta?.(delta, fullContent);
        }
        if (chunk.usage) lastUsage = chunk.usage;
        if (chunk.telemetry) lastTelemetry = chunk.telemetry;
      }
    }
  } catch (err) {
    // Stop: the caller decides what to show. Otherwise the stream broke off,
    // and the run keeps what arrived.
    if (options.signal?.aborted) throw err;
  }

  options.onDone?.(fullContent, lastUsage, lastTelemetry);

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

/**
 * Saves a tool's keys on the local server. Saving and removing keys change
 * what the agents' tools can reach, so both need the operator session.
 */
export async function saveToolCredentials(
  toolName: string,
  credentials: Record<string, string>,
): Promise<void> {
  const sent = operatorSessionToken(operatorServer());
  const res = await apiFetch(`/v1/tools/${toolName}/credentials`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(credentials),
  });
  if (!res.ok) throw await changeError(res, sent);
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
  const sent = operatorSessionToken(operatorServer());
  const res = await apiFetch(
    `/v1/tools/${encodeURIComponent(toolName)}/credentials/${encodeURIComponent(keyName)}`,
    { method: 'DELETE' },
  );
  if (!res.ok) throw await changeError(res, sent);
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
  if (!res.ok) throw new Error(await memoryErrorDetail(res, 'Failed to search memory'));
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

/**
 * An action waiting in `GET /v1/approvals/pending`. `proactive` actions come
 * from the proactive agent's queue and carry their `payload`; `interactive`
 * ones are guarded tool calls of a live chat or agent run, listed only for
 * the operator session that started the run, with a redacted `preview`.
 */
export interface PendingApproval {
  id: string;
  kind: 'proactive' | 'interactive';
  action_type: string;
  description: string;
  permission_key: string;
  tier: 'trivial' | 'low' | 'medium' | 'high';
  status: string;
  /** ISO 8601 on the server's clock. */
  created_at: string;
  expires_at: string;
  decision_at: string | null;
  target: string;
  effect: 'read' | 'write' | 'send' | 'admin' | 'privileged' | '';
  run_id: string;
  /** Interactive: `{tool, arguments, effect, reason}`, with the arguments redacted. */
  preview: Record<string, unknown>;
  payload?: Record<string, unknown>;
  outcome_detail?: string;
}

export async function fetchPendingApprovals(): Promise<PendingApproval[]> {
  const res = await apiFetch(`/v1/approvals/pending`);
  if (!res.ok) throw new Error(`Failed: ${res.status}`);
  const data = await res.json();
  return data.actions || [];
}

/**
 * Approve or deny an action. Rejects with an ApprovalDecisionError that says
 * why it failed: already decided (409), the operator session is missing
 * (401; the stale session is dropped) or belongs to someone else (403), or the
 * action is gone (404).
 */
export async function decideApproval(
  actionId: string,
  approve: boolean,
): Promise<{ status: string; id: string }> {
  const sent = operatorSessionToken(operatorServer());
  let res: Response;
  try {
    res = await apiFetch(
      `/v1/approvals/${encodeURIComponent(actionId)}/${approve ? 'approve' : 'deny'}`,
      { method: 'POST' },
    );
  } catch (err) {
    throw new ApprovalDecisionError('network', err instanceof Error ? err.message : String(err));
  }
  if (!res.ok) {
    let detail = '';
    try {
      const body = await res.json();
      if (typeof body?.detail === 'string') detail = body.detail;
    } catch {
      // Not JSON: the status decides.
    }
    if (needsOperatorSession(res.status, detail)) dropOperatorSession(sent);
    throw approvalDecisionError(res.status, detail);
  }
  return res.json();
}

// ---------------------------------------------------------------------------
// Operator session
// ---------------------------------------------------------------------------

/** `GET /v1/operator/session`: what this server offers and whether this tab is signed in. */
export interface OperatorSessionStatus {
  /** The server offers operator sessions. */
  available: boolean;
  /** The server runs in local mode (bound to this computer only). */
  local: boolean;
  /** Chat may use the model control tools when the operator is signed in. */
  controlTools: boolean;
  /** This request carried a valid session. */
  active: boolean;
  operatorId: string | null;
  /** Epoch seconds. */
  createdAt: number | null;
  expiresAt: number | null;
}

const epochSeconds = (value: unknown): number | null =>
  typeof value === 'number' && Number.isFinite(value) ? value : null;

/**
 * The session token this tab sends to the current API server, or null when
 * it is signed out, the session expired or it belongs to another server.
 * Read `useOperatorSession` in a component so it re-renders on sign-in.
 */
export function currentOperatorToken(): string | null {
  return operatorSessionToken(operatorServer());
}

/**
 * The session status. A session this tab still holds but the server no
 * longer knows (it expired or the server restarted) is dropped.
 */
export async function fetchOperatorSessionStatus(): Promise<OperatorSessionStatus> {
  const sent = operatorSessionToken(operatorServer());
  const res = await apiFetch('/v1/operator/session');
  if (!res.ok) throw await readApiError(res, 'Could not check the operator session');
  const body = (await res.json()) as Record<string, unknown>;
  const status: OperatorSessionStatus = {
    available: body.available === true,
    local: body.local === true,
    controlTools: body.control_tools === true,
    active: body.active === true,
    operatorId: typeof body.operator_id === 'string' ? body.operator_id : null,
    createdAt: epochSeconds(body.created_at),
    expiresAt: epochSeconds(body.expires_at),
  };
  if (!status.active) {
    dropOperatorSession(sent);
  } else {
    // Keep the stored expiry and control-tools flag in step with the server.
    const { session, setSession } = useOperatorSession.getState();
    if (session && session.token === sent) {
      const next = {
        ...session,
        expiresAt: status.expiresAt ?? session.expiresAt,
        controlTools: status.controlTools,
      };
      if (next.expiresAt !== session.expiresAt || next.controlTools !== session.controlTools) setSession(next);
    }
  }
  return status;
}

/**
 * Why signing in failed: `invalid` for a wrong credential (401; repeated
 * failures are refused for a while), `unavailable` when the server offers no
 * operator sessions (403), `network` when the server didn't answer, and
 * `error` for anything else, with the server's message.
 */
export class OperatorSignInError extends Error {
  readonly reason: 'invalid' | 'unavailable' | 'network' | 'error';

  constructor(reason: OperatorSignInError['reason'], message: string) {
    super(message);
    this.name = 'OperatorSignInError';
    this.reason = reason;
  }
}

/**
 * Exchange the bootstrap credential for an operator session and keep it for
 * this tab. The credential goes in the request body only, never a URL, and
 * neither it nor the session token is logged.
 */
export async function signInOperator(credential: string): Promise<OperatorSession> {
  const token = credential.trim();
  if (!token) throw new OperatorSignInError('invalid', 'Paste the operator token first.');
  let res: Response;
  try {
    res = await apiFetch('/v1/operator/session', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ token }),
    });
  } catch (err) {
    throw new OperatorSignInError('network', err instanceof Error ? err.message : String(err));
  }
  if (res.status === 401) throw new OperatorSignInError('invalid', 'Invalid operator token.');
  if (res.status === 403) throw new OperatorSignInError('unavailable', 'Operator sessions are not available on this server.');
  if (!res.ok) throw new OperatorSignInError('error', (await readApiError(res, 'Could not sign in')).message);
  const body = (await res.json()) as Record<string, unknown>;
  const session = parseOperatorSession({
    token: body.session,
    server: operatorServer(),
    operatorId: body.operator_id,
    createdAt: body.created_at,
    expiresAt: body.expires_at,
    controlTools: body.control_tools,
  });
  if (!session) throw new OperatorSignInError('error', 'The server did not return a session.');
  useOperatorSession.getState().setSession(session);
  return session;
}

/** End the operator session on the server and forget it here, even when the server can't be reached. */
export async function signOutOperator(): Promise<void> {
  const token = useOperatorSession.getState().session?.token ?? null;
  try {
    if (token) await apiFetch('/v1/operator/session', { method: 'DELETE' });
  } finally {
    const { session, clearSession } = useOperatorSession.getState();
    if (session?.token === token) clearSession();
  }
}

/**
 * The operator credential the desktop app's launcher issued, from the
 * `operator_bootstrap` command; null outside the desktop app, when the app
 * has none, or when the command fails. A secret: never log it.
 */
export async function getDesktopOperatorBootstrap(): Promise<string | null> {
  if (!isTauri()) return null;
  try {
    const { invoke } = await import('@tauri-apps/api/core');
    const credential = await invoke<string | null>('operator_bootstrap');
    return typeof credential === 'string' && credential.trim() ? credential : null;
  } catch {
    return null;
  }
}

/**
 * Bring this tab's operator session in line with the server: drop one the
 * server no longer knows and, in the desktop app, sign in with the
 * launcher's credential when no session is active. Resolves to the status,
 * or null when the server can't be reached.
 *
 * The launcher's credential belongs to the server the desktop app started.
 * A Settings API URL can name any server, including another listener on this
 * computer, so the credential is only sent when the API base is the desktop
 * app's own server. Elsewhere the operator signs in by pasting a token.
 */
export async function syncOperatorSession(): Promise<OperatorSessionStatus | null> {
  let status: OperatorSessionStatus;
  try {
    status = await fetchOperatorSessionStatus();
  } catch {
    return null;
  }
  if (status.active || !status.available || !isTauri()) return status;
  const credential = await getDesktopOperatorBootstrap();
  if (!credential) return status;
  const ownServer = await desktopApiBase();
  // No await between this check and the request: signInOperator resolves
  // the URL from getBase() synchronously.
  if (!isDesktopOwnServer(getBase(), ownServer)) return status;
  try {
    const session = await signInOperator(credential);
    return {
      ...status,
      active: true,
      operatorId: session.operatorId,
      createdAt: session.createdAt,
      expiresAt: session.expiresAt,
      controlTools: session.controlTools,
    };
  } catch {
    return status;
  }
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
  /** The structured `details` of a `{code, message, details}` error, such as
   *  `current_revision` or the agents a skill is assigned to. */
  readonly details: Readonly<Record<string, unknown>>;

  constructor(
    message: string,
    { status = 0, code = 'error', field = null, fields = {}, details = {} }: {
      status?: number;
      code?: string;
      field?: string | null;
      fields?: Record<string, string>;
      details?: Record<string, unknown>;
    } = {},
  ) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.code = code;
    this.field = field;
    this.fields = fields;
    this.details = details;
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

/**
 * The error for a change the server refused for want of the operator
 * session. A 401 that asks for the session drops the one this tab `sent`
 * and becomes `operator_required`; a server without operator sessions
 * (403) becomes `operator_unavailable`. Any other error is returned as is.
 */
export function operatorError(error: ApiError, sent: string | null): ApiError {
  if (needsOperatorSession(error.status, error.message)) {
    dropOperatorSession(sent);
    return new ApiError(error.message, { status: error.status, code: 'operator_required' });
  }
  if (error.status === 403 && /operator sessions are not available/i.test(error.message)) {
    return new ApiError(error.message, { status: error.status, code: 'operator_unavailable' });
  }
  return error;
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
    const { code, message, field, details } = detail as {
      code?: unknown;
      message?: unknown;
      field?: unknown;
      details?: unknown;
    };
    const text = typeof message === 'string' && message ? message : fallback;
    const name = typeof field === 'string' && field ? field : null;
    return new ApiError(text, {
      status,
      code: typeof code === 'string' && code ? code : 'error',
      field: name,
      fields: name ? { [name]: text } : {},
      details: details && typeof details === 'object' && !Array.isArray(details)
        ? (details as Record<string, unknown>)
        : {},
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

/** A tool-using agent granted a server, and whether the grant is on. */
export interface McpAgentRef {
  id: string;
  name: string;
  active: boolean;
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
 * A managed server granted to one agent, and what the agent gets from it.
 * Access is explicit: an agent uses only the servers it is granted.
 */
export interface McpAttachment {
  server_id: string;
  server_name: string;
  transport: McpTransport;
  server_active: boolean;
  server_status: McpServerStatus;
  /** The grant is on. */
  active: boolean;
  tools_mode: 'all' | 'selected';
  selected_tools: string[] | null;
  /** Null until the server's tools are discovered. */
  tools: McpAttachmentTool[] | null;
  effective_state: McpEffectiveState;
  /** English, for display only. */
  effective_reason: string | null;
  /** The other agents granted this server, with the grant on. */
  shared_with: McpAgentRef[];
  created_at: number | string | null;
  updated_at: number | string | null;
}

/** A managed server the agent is not granted. */
export interface McpAvailableServer {
  server_id: string;
  server_name: string;
  transport: McpTransport;
  server_active: boolean;
}

/** This agent's grant of a `[tools.mcp]` server, or null when it has none. */
export interface McpConfigGrant {
  active: boolean;
  tools_mode: 'all' | 'selected';
  selected_tools: string[] | null;
}

export interface AgentMcpView {
  agent_id: string;
  /** The agent's revision; send it back as `expected_revision`. */
  revision: number;
  archived: boolean;
  supports_tools: boolean;
  mcp_opt_out: boolean;
  policy: McpPolicy;
  /** The managed servers the agent is granted. */
  attachments: McpAttachment[];
  /** The managed servers it is not granted. */
  available_servers: McpAvailableServer[];
  /** The `[tools.mcp]` servers, each with this agent's grant. */
  config_servers: (McpServer & { grant: McpConfigGrant | null })[];
}

const UNREACHABLE = 'Could not reach the ALP API. Check the server status and API URL, then retry.';

/** An MCP request. Granting a server to an agent needs the operator session (`operatorError`). */
async function mcpRequest<T>(path: string, init: RequestInit | undefined, fallback: string): Promise<T> {
  const sent = operatorSessionToken(operatorServer());
  let res: Response;
  try {
    res = await apiFetch(path, init);
  } catch {
    throw new ApiError(UNREACHABLE, { code: 'unreachable' });
  }
  if (!res.ok) throw operatorError(await readApiError(res, fallback), sent);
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

/** Creates a server and grants it to this agent in one step. */
export async function createAgentMcpServer(
  agentId: string,
  body: { server: McpServerInput; active?: boolean; tools?: McpToolGrant },
): Promise<McpAttachment> {
  return mcpRequest(agentMcpPath(agentId), jsonBody('POST', body), 'Couldn’t add the MCP server');
}

// ---------------------------------------------------------------------------
// Skill packages (`/v1/skills`)
// ---------------------------------------------------------------------------
//
// Reads, previews and validation need only the API key. Refresh, install,
// local create, edit and remove need the operator session, which apiFetch
// sends: without it the server answers 401 and the session this tab held is
// dropped. Instructions come back as plain Markdown text.

export interface SkillRequirementSet {
  mcp: { slot: string; tools: string[] }[];
  connectors: string[];
  tools: string[];
}

export interface SkillRequirements {
  requires: SkillRequirementSet;
  optional: SkillRequirementSet;
}

export type SkillKind = 'builtin' | 'workspace' | 'local' | 'imported';

/** One installed package. `problems` non-empty: not eligible to run. */
export interface SkillPackage {
  /** Stable ID such as `local:notes` or `imported:hermes/arxiv`. */
  id: string;
  kind: SkillKind;
  name: string;
  source: string;
  path: string;
  description: string;
  version: string;
  author: string;
  tags: string[];
  allowed_tools: string[];
  required_capabilities: string[];
  has_steps: boolean;
  model_invocable: boolean;
  requirements: SkillRequirements;
  /** English, from the server. */
  problems: string[];
  eligible: boolean;
  provenance: Record<string, unknown>;
  /** The digest an edit sends back as `expected_digest`. */
  digest: string;
  has_scripts: boolean;
  editable: boolean;
  removable: boolean;
}

export interface SkillList {
  skills: SkillPackage[];
  /** The packages `[skills] active` gives chat, before toolkit checks. */
  active: string[];
  skipped: { package_id: string; reason: string }[];
  active_setting: string;
  enabled: boolean;
}

export interface SkillAgentRef {
  id: string;
  name: string;
}

export interface SkillFile {
  path: string;
  size: number;
}

export interface SkillInfo {
  package: SkillPackage;
  /** Markdown as plain text. Render it as untrusted content. */
  instructions: string;
  files: SkillFile[];
  /** The agents the package is assigned to. */
  agents: SkillAgentRef[];
}

export interface SkillErrorInfo {
  code: string;
  message: string;
  details: Record<string, unknown>;
}

export interface SkillCatalogEntry {
  source: string;
  name: string;
  category: string;
  description: string;
  commit: string;
  package_id: string;
  installable: boolean;
  installed: boolean;
}

export interface SkillSourceStatus {
  source: string;
  kind: string;
  skills: number;
  commit: string;
  needs_refresh: boolean;
  error: SkillErrorInfo | null;
}

export interface SkillCatalogSearch {
  query: string;
  entries: SkillCatalogEntry[];
  sources: SkillSourceStatus[];
  /** A source has no cached catalog yet: only a refresh downloads it. */
  needs_refresh: boolean;
  truncated: boolean;
}

export interface SkillSource {
  id: string;
  kind: string;
  url: string;
  filter: Record<string, unknown>;
}

export interface SkillRefreshOutcome {
  source: string;
  /** `stale`: the download failed but the cached catalog still works. */
  status: 'refreshed' | 'stale' | 'failed';
  cache_usable: boolean;
  skills: number;
  commit: string;
  message: string;
  error: SkillErrorInfo | null;
}

export interface SkillInstallTarget {
  source: string;
  name: string;
  category?: string | null;
}

/** What installing a catalog skill would do. Reads the cached catalog only. */
export interface SkillInstallPreview {
  source: string;
  name: string;
  package_id: string;
  category: string;
  description: string;
  commit: string;
  /** Send it back as `expected_digest`: the install refuses changed files. */
  source_digest: string;
  action: 'install' | 'update' | 'unchanged';
  installed_digest: string;
  requirements: SkillRequirements;
  required_capabilities: string[];
  /** Installing needs `confirm_dangerous` when this is not empty. */
  dangerous_capabilities: string[];
  /** The web never imports scripts; they stay behind. */
  has_scripts: boolean;
  files: SkillFile[];
  total_bytes: number;
  problems: string[];
}

export interface SkillInstallResult {
  action: string;
  package_id: string;
  package: SkillPackage | null;
  scripts_imported: boolean;
  translated_tools: string[];
  untranslated_tools: string[];
  warnings: string[];
}

/** The fields of a local package. */
export interface SkillDraft {
  name: string;
  description: string;
  /** Markdown instructions. */
  body?: string;
  requirements?: SkillRequirements | null;
  allowed_tools?: string[];
  required_capabilities?: string[];
}

export interface SkillValidation {
  valid: boolean;
  package_id: string;
  name: string;
  problems: string[];
  warnings: string[];
  requirements: SkillRequirements;
  dangerous_capabilities: string[];
  digest: string;
}

export interface SkillMutation {
  action: string;
  package_id: string;
  package: SkillPackage | null;
  warnings: string[];
}

/** What an edit of a local package changes; omitted fields keep their value. */
export interface SkillEdit {
  expected_digest: string;
  description?: string;
  body?: string;
  requirements?: SkillRequirements | null;
  allowed_tools?: string[];
  required_capabilities?: string[];
  confirm_dangerous?: boolean;
}

/** An imported package's ID has slashes (`imported:hermes/arxiv`); the route takes them as a path. */
const skillPath = (skillId: string) => `/v1/skills/${skillId.split('/').map(encodeURIComponent).join('/')}`;

/**
 * A skills request. A 401 that asks for the operator session drops the
 * session this tab sent and fails with code `operator_required`; a server
 * without operator sessions fails with `operator_unavailable`.
 */
async function skillsRequest<T>(path: string, init: RequestInit | undefined, fallback: string): Promise<T> {
  const sent = operatorSessionToken(operatorServer());
  let res: Response;
  try {
    res = await apiFetch(path, init);
  } catch {
    throw new ApiError(UNREACHABLE, { code: 'unreachable' });
  }
  if (res.ok) return res.json() as Promise<T>;
  throw operatorError(await readApiError(res, fallback), sent);
}

export async function fetchSkills(): Promise<SkillList> {
  return skillsRequest('/v1/skills', undefined, 'Couldn’t load the skills');
}

export async function fetchSkill(skillId: string): Promise<SkillInfo> {
  return skillsRequest(skillPath(skillId), undefined, 'Couldn’t load the skill');
}

export async function fetchSkillSources(): Promise<{ sources: SkillSource[]; problems: string[] }> {
  return skillsRequest('/v1/skills/sources', undefined, 'Couldn’t load the skill sources');
}

/** Searches the cached catalogs. Never downloads: see `needs_refresh`. */
export async function searchSkillCatalog(query: string, source?: string | null): Promise<SkillCatalogSearch> {
  const params = new URLSearchParams({ query });
  if (source) params.set('source', source);
  return skillsRequest(`/v1/skills/catalog?${params}`, undefined, 'Couldn’t search the skill catalog');
}

/**
 * Downloads the catalog of one source, or of every source. The only skills
 * call that reaches the network. Needs the operator session.
 */
export async function refreshSkillCatalog(source?: string | null): Promise<{ ok: boolean; outcomes: SkillRefreshOutcome[] }> {
  return skillsRequest(
    '/v1/skills/catalog/refresh',
    jsonBody('POST', source ? { source } : {}),
    'Couldn’t refresh the skill catalog',
  );
}

export async function previewSkillInstall(target: SkillInstallTarget): Promise<SkillInstallPreview> {
  return skillsRequest('/v1/skills/install/preview', jsonBody('POST', target), 'Couldn’t preview the install');
}

/**
 * Installs exactly what the preview showed: `expected_digest` is the
 * preview's `source_digest`, and a changed catalog fails with 409 `changed`.
 * Needs the operator session.
 */
export async function installSkill(
  target: SkillInstallTarget & { expected_digest: string; confirm_dangerous?: boolean; replace?: boolean },
): Promise<SkillInstallResult> {
  return skillsRequest('/v1/skills/install', jsonBody('POST', target), 'Couldn’t install the skill');
}

/** Checks a draft without writing anything. */
export async function validateSkillDraft(draft: SkillDraft): Promise<SkillValidation> {
  return skillsRequest('/v1/skills/validate', jsonBody('POST', { draft }), 'Couldn’t check the skill');
}

/** Writes a new `local:<name>` package. Needs the operator session. */
export async function createLocalSkill(draft: SkillDraft & { confirm_dangerous?: boolean }): Promise<SkillMutation> {
  return skillsRequest('/v1/skills/local', jsonBody('POST', draft), 'Couldn’t create the skill');
}

/**
 * Edits a local package. A package changed since `expected_digest` fails
 * with 409 `digest_mismatch`: reload it and edit again. Needs the operator session.
 */
export async function updateLocalSkill(skillId: string, edit: SkillEdit): Promise<SkillMutation> {
  return skillsRequest(skillPath(skillId), jsonBody('PUT', edit), 'Couldn’t save the skill');
}

/**
 * Removes a local or imported package. A package assigned to agents fails
 * with 409 `assigned`; `details.agents` names them. Needs the operator session.
 */
export async function removeSkill(skillId: string): Promise<SkillMutation> {
  return skillsRequest(skillPath(skillId), { method: 'DELETE' }, 'Couldn’t remove the skill');
}

// ---------------------------------------------------------------------------
// Teams (`/v1/teams`)
// ---------------------------------------------------------------------------
//
// A team is a lead managed agent and the member agents it hands tasks to.
// Every change is planned first (`dry_run`), then applied with the revision
// the plan was made for. Request bodies name only the fields the server's
// models list: it refuses any other key.

export type TeamStatus = 'active' | 'paused' | 'archived';
export type TeamScheduleType = 'manual' | 'cron' | 'interval';

/** The run limits a team's settings may lower (`TEAM_OVERRIDABLE`). */
export const TEAM_RUN_LIMITS = [
  'max_depth',
  'max_delegations',
  'max_active_delegations',
  'run_timeout_seconds',
  'run_token_budget',
  'delegation_token_reservation',
] as const;
export type TeamRunLimit = (typeof TEAM_RUN_LIMITS)[number];

export interface TeamSettings extends Partial<Record<TeamRunLimit, number>> {
  /** Members whose model runs at a cloud provider may take tasks. */
  allow_remote_models?: boolean;
  /** Extra instructions for the lead. */
  instructions?: string;
}

export interface TeamSchedule {
  type: TeamScheduleType;
  /** Seconds for `interval`, a five-field expression for `cron`, empty for `manual`. */
  value: string;
  task: string;
}

export interface TeamMember {
  agent_id: string;
  role: 'lead' | 'member';
  /** What the member does, as the lead sees it. */
  description: string;
  /** The tools a delegated task may use. */
  tool_scope: string[];
  /** The member also receives the lead's background context. */
  share_context: boolean;
  /** The team this member leads and may delegate on to. */
  leads_team_id: string | null;
  /** False for a member a change removed (only in `history`). */
  active: boolean;
}

export interface Team {
  id: string;
  name: string;
  description: string;
  lead_agent_id: string;
  status: TeamStatus;
  /** Send it back as `expected_revision`: a change made against an older one is refused. */
  revision: number;
  settings: TeamSettings;
  schedule: TeamSchedule;
  members: TeamMember[];
  /** Epoch seconds. */
  created_at: number;
  updated_at: number;
}

/** The instance limits (`[teams]`), or a team's effective ones. */
export interface TeamLimits extends Record<TeamRunLimit, number> {
  max_members: number;
  max_root_runs: number;
}

/** One agent of a run's scope: its model, where it runs, its tools and the data it receives. */
export interface TeamScopeAgent {
  agent_id: string;
  name: string;
  role: 'lead' | 'member';
  tools: string[];
  /** `task`, and `lead context` when the member receives it. */
  data: string[];
  leads_team_id: string | null;
  model: string;
  /** `local`, or the cloud provider the model runs at. */
  provider: string;
  remote: boolean;
  /** It can take a task now; `reason` says why not. */
  available: boolean;
  /** English, from the server. */
  reason: string;
  /** Members only: tools the lead does not hold itself. */
  expansion?: string[];
}

/** What a run of the team may reach, and what stops it from running. */
export interface TeamRunScope {
  agents: TeamScopeAgent[];
  remote_providers: string[];
  allow_remote_models: boolean;
  expansion: string[];
  /** English, from the server. */
  problems: string[];
}

/** A team as a plan writes it. */
export interface TeamSpec {
  name: string;
  description: string;
  lead_agent_id: string;
  settings: TeamSettings;
  schedule: TeamSchedule;
  members: Omit<TeamMember, 'active'>[];
}

/**
 * A validated change the server has not applied (`TeamPlan.to_json`). Apply
 * it with `expected_revision` so it only lands on the team it was made for.
 */
export interface TeamPlan {
  action: 'create' | 'update' | 'pause' | 'resume' | 'archive';
  team_id: string;
  /** The revision the plan was prepared against; null for a new team. */
  expected_revision: number | null;
  /** English, from the server. */
  summary: string;
  spec: TeamSpec | null;
  status: TeamStatus | null;
  /** English, from the server. */
  changes: string[];
  /** English, from the server. */
  warnings: string[];
  /** The run scope; empty for a status change. */
  scope: Partial<TeamRunScope>;
  digest: string;
  /** The change changes nothing. */
  empty: boolean;
}

export interface TeamRevision {
  revision: number;
  /** `api`, or `operator:<id>`. */
  actor: string;
  /** English, from the server. */
  changes: string[];
  /** Epoch seconds. */
  created_at: number;
}

/** A team in the list, with its agents' names by ID. */
export interface TeamListEntry extends Team {
  agents: Record<string, string>;
}

export interface TeamList {
  teams: TeamListEntry[];
  /** The instance limits. */
  limits: TeamLimits;
}

export interface TeamDetail {
  team: Team;
  agents: Record<string, string>;
  scope: TeamRunScope;
  /** The team's effective limits: the instance limits, lowered by its settings. */
  limits: TeamLimits;
  /** Every membership, removed ones too (`active: false`). */
  history: TeamMember[];
  /** Newest first. */
  revisions: TeamRevision[];
}

/** A member as a request names it: agent and linked team by ID or name. */
export interface TeamMemberInput {
  agent: string;
  description?: string;
  tools?: string[];
  share_context?: boolean;
  /** The team the member leads, to delegate on to; null removes the link. */
  leads_team?: string | null;
}

export interface CreateTeamInput {
  name: string;
  lead: string;
  members?: TeamMemberInput[];
  description?: string;
  settings?: TeamSettings;
  schedule?: TeamSchedule | null;
}

/**
 * A change to a team. `members`, when sent, is the whole list (the lead
 * included). `settings` merges into the current ones: `null` removes one.
 */
export interface TeamUpdate {
  name?: string;
  lead?: string;
  members?: TeamMemberInput[];
  description?: string;
  settings?: { [K in keyof TeamSettings]?: TeamSettings[K] | null };
  schedule?: TeamSchedule;
}

export type TeamRunStatus = 'running' | 'completed' | 'failed' | 'cancelled' | 'timeout' | 'review_needed' | 'interrupted';
export type DelegationStatus =
  | 'running'
  | 'ok'
  | 'review_needed'
  | 'busy'
  | 'refused'
  | 'unavailable'
  | 'failed'
  | 'cancelled'
  | 'timeout';

export interface TeamRun {
  id: string;
  team_id: string;
  team_revision: number;
  lead_agent_id: string;
  actor: string;
  /** `api`, `cli`, `chat` or `schedule`. */
  trigger: string;
  idempotency_key: string | null;
  request_digest: string;
  task: string;
  status: TeamRunStatus;
  /** English, from the server. */
  reason: string;
  /** The lead's answer. */
  result: string;
  tokens_used: number;
  delegations: number;
  trace_id: string;
  /** Epoch seconds. */
  started_at: number;
  ended_at: number | null;
  /** This server is running it now (list and detail only). */
  active?: boolean;
}

export interface TeamDelegation {
  id: string;
  run_id: string;
  parent_id: string | null;
  team_id: string;
  from_agent_id: string;
  agent_id: string;
  depth: number;
  task: string;
  context: string;
  status: DelegationStatus;
  /** English, from the server. */
  reason: string;
  result: string;
  tokens_reserved: number;
  tokens_used: number;
  trace_id: string;
  started_at: number;
  ended_at: number | null;
  children: TeamDelegation[];
}

export interface TeamRunBudget {
  total: number;
  used: number;
  reserved: number;
  /** A member's usage could not be measured, so nothing more is dispatched. */
  unknown: boolean;
}

/** A run with its delegation tree and, while it runs, its token budget. */
export interface TeamRunDetail {
  run: TeamRun;
  delegations: TeamDelegation[];
  budget: TeamRunBudget | null;
}

export interface TeamTemplateMember {
  key: string;
  name: string;
  description: string;
  tools: string[];
  skills: string[];
  services: string[];
}

export interface TeamTemplate {
  /** Pass it as `template` to import. */
  id: string;
  name: string;
  description: string;
  members: TeamTemplateMember[];
  /** The TOML. */
  text: string;
}

/** What to import: pasted TOML (`text`) or a built-in `template`, never both. */
export interface TeamImportSource {
  text?: string;
  template?: string;
  /** Member key → agent ID or name. */
  mapping?: Record<string, string>;
  /** Renames the team. */
  name?: string;
}

export interface TeamImportPreview {
  name: string;
  /** Member key → agent ID, for each key an agent was found for. */
  mapping: Record<string, string>;
  missing_agents: { key: string; name: string; agent_type: string; message: string }[];
  missing_skills: { key: string; agent_id: string; skill: string; installed: boolean }[];
  missing_services: { key: string; agent_id: string; service: string }[];
  plan: TeamPlan | null;
  /** Why the server could not plan the team, such as a taken name. */
  error: { code: string; message: string; details?: Record<string, unknown> } | null;
  /** Every member is mapped and the plan is valid. */
  ready: boolean;
}

export interface TeamToolOption {
  name: string;
  description: string;
  /** Admin and control tools are never offered to a member. */
  admin: boolean;
}

/** How a run started: streamed, in the background, or a run the idempotency key already started. */
export interface TeamRunStart {
  run: TeamRun | null;
  existing: boolean;
}

/** The largest template the server reads. */
export const MAX_TEAM_TEMPLATE_BYTES = 256 * 1024;

const teamPath = (teamId: string) => `/v1/teams/${encodeURIComponent(teamId)}`;
const teamRunPath = (runId: string) => `/v1/teams/runs/${encodeURIComponent(runId)}`;

/**
 * A failed teams response as an ApiError. Teams turned off (`[teams]
 * enabled = false`) answer 404 with `teams_disabled`.
 */
async function teamsError(res: Response, fallback: string): Promise<ApiError> {
  const error = await readApiError(res, fallback);
  if (error.status === 404 && error.code === 'error' && /turned off/i.test(error.message)) {
    return new ApiError(error.message, { status: 404, code: 'teams_disabled' });
  }
  if (error.status === 503 && error.code === 'error') {
    return new ApiError(error.message, { status: 503, code: 'agents_unavailable' });
  }
  return error;
}

async function teamsFetch(path: string, init: RequestInit | undefined): Promise<Response> {
  try {
    return await apiFetch(path, init);
  } catch (err) {
    if (init?.signal?.aborted) throw err;
    throw new ApiError(UNREACHABLE, { code: 'unreachable' });
  }
}

/**
 * A teams request that fails with an ApiError carrying the server's code.
 * Creating, importing, editing, pausing and archiving need the operator
 * session (`operatorError`); previews and runs need only the API key.
 */
async function teamsRequest<T>(path: string, init: RequestInit | undefined, fallback: string): Promise<T> {
  const sent = operatorSessionToken(operatorServer());
  const res = await teamsFetch(path, init);
  if (!res.ok) throw operatorError(await teamsError(res, fallback), sent);
  return res.json() as Promise<T>;
}

export async function fetchTeams(includeArchived = false): Promise<TeamList> {
  return teamsRequest(
    includeArchived ? '/v1/teams?include_archived=true' : '/v1/teams',
    undefined,
    'Couldn’t load the teams',
  );
}

export async function fetchTeam(teamId: string): Promise<TeamDetail> {
  return teamsRequest(teamPath(teamId), undefined, 'Couldn’t load the team');
}

/** What creating the team would do. Creates nothing. */
export async function previewCreateTeam(input: CreateTeamInput): Promise<TeamPlan> {
  const { plan } = await teamsRequest<{ plan: TeamPlan }>(
    '/v1/teams',
    jsonBody('POST', { ...input, dry_run: true }),
    'Couldn’t check the new team',
  );
  return plan;
}

export async function createTeam(input: CreateTeamInput): Promise<{ team: Team; plan: TeamPlan }> {
  return teamsRequest('/v1/teams', jsonBody('POST', input), 'Couldn’t create the team');
}

function revisionBody(body: object, expectedRevision: number | null, dryRun: boolean): Record<string, unknown> {
  const out: Record<string, unknown> = { ...body };
  if (expectedRevision !== null) out.expected_revision = expectedRevision;
  if (dryRun) out.dry_run = true;
  return out;
}

/** The plan for a change, without applying it. */
export async function previewTeamUpdate(
  teamId: string,
  update: TeamUpdate,
  expectedRevision: number | null,
): Promise<TeamPlan> {
  const { plan } = await teamsRequest<{ plan: TeamPlan }>(
    teamPath(teamId),
    jsonBody('PATCH', revisionBody(update, expectedRevision, true)),
    'Couldn’t check the change',
  );
  return plan;
}

/**
 * Applies a change. A stale `expectedRevision` fails with HTTP 409
 * `revision_conflict`; reload the team and review the change again.
 */
export async function updateTeam(
  teamId: string,
  update: TeamUpdate,
  expectedRevision: number | null,
): Promise<{ team: Team; plan: TeamPlan }> {
  return teamsRequest(
    teamPath(teamId),
    jsonBody('PATCH', revisionBody(update, expectedRevision, false)),
    'Couldn’t save the team',
  );
}

/** The plan for pausing, resuming or archiving the team. Changes nothing. */
export async function previewTeamStatus(
  teamId: string,
  status: TeamStatus,
  expectedRevision: number | null,
): Promise<TeamPlan> {
  const { plan } = await teamsRequest<{ plan: TeamPlan }>(
    `${teamPath(teamId)}/status`,
    jsonBody('POST', revisionBody({ status }, expectedRevision, true)),
    'Couldn’t check the change',
  );
  return plan;
}

/** Pauses, resumes or archives the team. Archiving is permanent. */
export async function setTeamStatus(
  teamId: string,
  status: TeamStatus,
  expectedRevision: number | null,
): Promise<{ team: Team; plan: TeamPlan }> {
  return teamsRequest(
    `${teamPath(teamId)}/status`,
    jsonBody('POST', revisionBody({ status }, expectedRevision, false)),
    'Couldn’t change the team',
  );
}

/** The tools an agent holds now, to choose a member's tools from. */
export async function fetchTeamToolOptions(agentId: string): Promise<TeamToolOption[]> {
  const { tools } = await teamsRequest<{ agent_id: string; tools: TeamToolOption[] }>(
    `/v1/teams/tool-options/${encodeURIComponent(agentId)}`,
    undefined,
    'Couldn’t load the agent’s tools',
  );
  return tools;
}

export async function fetchTeamTemplates(): Promise<TeamTemplate[]> {
  const { templates } = await teamsRequest<{ templates: TeamTemplate[] }>(
    '/v1/teams/templates',
    undefined,
    'Couldn’t load the templates',
  );
  return templates;
}

/** What importing the template would do, and what this install lacks. Writes nothing. */
export async function previewTeamImport(source: TeamImportSource): Promise<TeamImportPreview> {
  const { preview } = await teamsRequest<{ preview: TeamImportPreview; team: null }>(
    '/v1/teams/import',
    jsonBody('POST', { ...source, dry_run: true }),
    'Couldn’t read the template',
  );
  return preview;
}

/**
 * Imports the template. `team` is null when the preview is not ready (an
 * agent is missing or the plan is invalid): nothing was written.
 */
export async function importTeam(source: TeamImportSource): Promise<{ preview: TeamImportPreview; team: Team | null }> {
  return teamsRequest('/v1/teams/import', jsonBody('POST', { ...source, dry_run: false }), 'Couldn’t import the team');
}

/** The team as a template (TOML text). */
export async function exportTeam(teamId: string): Promise<string> {
  const res = await teamsFetch(`${teamPath(teamId)}/export`, undefined);
  if (!res.ok) throw await teamsError(res, 'Couldn’t export the team');
  return res.text();
}

export async function fetchTeamRuns(teamId: string, limit = 20): Promise<TeamRun[]> {
  const { runs } = await teamsRequest<{ runs: TeamRun[] }>(
    `${teamPath(teamId)}/runs?limit=${encodeURIComponent(String(limit))}`,
    undefined,
    'Couldn’t load the runs',
  );
  return runs;
}

export async function fetchTeamRun(runId: string, signal?: AbortSignal): Promise<TeamRunDetail> {
  return teamsRequest(teamRunPath(runId), signal ? { signal } : undefined, 'Couldn’t load the run');
}

/** Cancels a run this server is running; any other answer is 409 `not_running`. */
export async function cancelTeamRun(runId: string): Promise<void> {
  await teamsRequest(`${teamRunPath(runId)}/cancel`, { method: 'POST' }, 'Couldn’t stop the run');
}

function runInit(task: string, stream: boolean, idempotencyKey: string | undefined, signal?: AbortSignal): RequestInit {
  const headers: Record<string, string> = { 'Content-Type': 'application/json' };
  if (idempotencyKey) headers['Idempotency-Key'] = idempotencyKey;
  return { method: 'POST', headers, body: JSON.stringify({ task, stream }), ...(signal ? { signal } : {}) };
}

/**
 * Starts a run in the background (202). Nobody can approve in a background
 * run, so a guarded action ends it `review_needed`. A repeated
 * `idempotencyKey` returns the run it already started (`existing: true`).
 */
export async function startTeamRun(teamId: string, task: string, idempotencyKey?: string): Promise<TeamRunStart> {
  const body = await teamsRequest<{ run: TeamRun; existing?: boolean }>(
    `${teamPath(teamId)}/runs`,
    runInit(task, false, idempotencyKey),
    'Couldn’t start the run',
  );
  return { run: body.run, existing: body.existing === true };
}

export interface TeamRunStreamOptions {
  signal?: AbortSignal;
  idempotencyKey?: string;
  /** Each event as it arrives, parsed. */
  onEvent: (event: TeamRunEvent) => void;
}

/**
 * Starts a run and streams its events: `team_run`, delegations, tool calls,
 * approval requests and decisions, `team_run_end`, then `done` or `error`.
 * Aborting `signal` closes the stream, which cancels the run. A repeated
 * `idempotencyKey` gets the run it already started, unstreamed
 * (`existing: true`). A stream that breaks off resolves with what arrived.
 */
export async function streamTeamRun(
  teamId: string,
  task: string,
  { signal, idempotencyKey, onEvent }: TeamRunStreamOptions,
): Promise<TeamRunStart> {
  const res = await teamsFetch(`${teamPath(teamId)}/runs`, runInit(task, true, idempotencyKey, signal));
  if (!res.ok) throw await teamsError(res, 'Couldn’t start the run');
  const contentType = res.headers.get('content-type') || '';
  if (!contentType.includes('text/event-stream') || !res.body) {
    const body = (await res.json()) as { run: TeamRun; existing?: boolean };
    return { run: body.run ?? null, existing: body.existing === true };
  }
  let run: TeamRun | null = null;
  try {
    for await (const { event, data } of readSseStream(res.body)) {
      let parsed: unknown;
      try {
        parsed = JSON.parse(data);
      } catch {
        continue; // skip malformed chunks
      }
      const item = parseTeamRunEvent(event, parsed);
      if (!item) continue;
      if (item.type === 'team_run') run = item.run;
      onEvent(item);
    }
  } catch (err) {
    // Stop: the caller decides what to show. Otherwise the stream broke off.
    if (signal?.aborted) throw err;
  }
  return { run, existing: false };
}

// ---------------------------------------------------------------------------
// Saving a file the person asked for
// ---------------------------------------------------------------------------

/**
 * Desktop app: asks where to save `fileName` in the system's Save dialog and
 * writes `contents` there. Resolves true when saved, false when the person
 * cancelled. The webview never names a path: the dialog does.
 */
export async function saveTextFileOnDesktop(fileName: string, contents: string): Promise<boolean> {
  if (!isTauri()) throw new Error('Saving through the Save dialog needs the desktop app.');
  const { invoke } = await import('@tauri-apps/api/core');
  try {
    return (await invoke<boolean>('save_text_file', { fileName, contents })) === true;
  } catch (err) {
    throw new Error(typeof err === 'string' ? err : err instanceof Error ? err.message : 'Couldn’t save the file.');
  }
}
